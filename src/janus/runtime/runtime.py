import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Set

from dotenv import load_dotenv

from janus import paths

from agentify import AsyncMemoryService, BaseAgent, MemoryService
from agentify.memory.interfaces import MemoryAddress
from agentify.memory.policies import MemoryPolicy
from agentify.memory.stores import SQLiteStore

from .agent_factory import AgentFactory
from .agent_settings import AgentSettingsStore
from .audit import AuditStore
from .automations import HEARTBEAT_SILENCE_TOKEN, AutomationStore
from .mcp_registry import MCPRegistry
from .model_defaults import (
    ALLOWED_MODEL_NAMES,
    DEFAULT_AGENT_MODEL,
    DEFAULT_AGENT_PROVIDER,
    get_model_preset,
    is_allowed_model,
)
from .models import ChatRequest
from .permission_runtime import (
    PermissionDeniedSignal,
    PermissionRequiredSignal,
    bind_permission_context,
)
from .permissions import PermissionStore, load_default_policies
from .prompts import build_automation_internal_message, build_heartbeat_internal_message
from .soul import (
    build_skills_index_block,
    build_skills_prompt_block,
    list_skill_files,
    load_soul_markdown,
)
from .system_prompt import DEFAULT_SYSTEM_PROMPT
from .task_plans import TaskPlanStore
from .tools import NotesStore

logger = logging.getLogger(__name__)

# Silence noisy third-party loggers to keep the console clean.
for noisy in ["apscheduler", "httpx", "uvicorn.access"]:
    logging.getLogger(noisy).setLevel(logging.WARNING)
    for sub in logging.root.manager.loggerDict:
        if sub.startswith(noisy + "."):
            logging.getLogger(sub).setLevel(logging.WARNING)


class PermissionRequiredDuringExecution(Exception):
    def __init__(
        self,
        scope: str,
        reason: str,
        *,
        command: str | None = None,
        risk: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.scope = scope
        self.reason = reason
        self.command = command
        self.risk = risk


class PermissionDeniedDuringExecution(Exception):
    def __init__(
        self,
        scope: str,
        reason: str,
        *,
        command: str | None = None,
        risk: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.scope = scope
        self.reason = reason
        self.command = command
        self.risk = risk


class AgentRunCancelled(Exception):
    pass


@dataclass
class PendingInterrupt:
    mode: str
    message: str
    run_id: str | None = None


@dataclass
class AgentRun:
    run_id: str
    user_id: str
    session_id: str
    status: str = "running"
    current_phase: str = "starting"
    cancel_requested: bool = False


@dataclass
class AgentSession:
    user_id: str
    session_id: str
    active_run: AgentRun | None = None
    pending_interrupt: PendingInterrupt | None = None
    mid_turn_inputs: list[str] = field(default_factory=list)
    queued_inputs: list[str] = field(default_factory=list)


class BaseCallbackHandler:
    def on_agent_start(self, name: str, input: str) -> None:
        pass

    def on_agent_finish(self, name: str, response: str) -> None:
        pass

    def on_tool_start(self, name: str, args: Dict) -> None:
        pass

    def on_tool_finish(self, name: str, output: str) -> None:
        pass

    def on_llm_start(self, name: str, msgs: List) -> None:
        pass

    def on_llm_new_token(self, token: str) -> None:
        pass

    def on_llm_end(self, response: Any) -> None:
        pass

    def on_reasoning_step(self, content: str) -> None:
        pass

    def on_assistant_tool_intent(self, name: str, content: str, tools: List[str]) -> None:
        pass

    def on_error(self, error: Exception, context: str) -> None:
        pass


class _ReasoningQueueCallback(BaseCallbackHandler):
    def __init__(self, queue: "asyncio.Queue[Dict[str, Any]]") -> None:
        self._queue = queue

    def on_reasoning_step(self, content: str) -> None:
        if content:
            self._queue.put_nowait({"type": "reasoning", "text": content})


def _required_key_for_provider(provider: str) -> str:
    mapping = {
        "openai": "OPENAI_API_KEY",
        "azure": "AZURE_OPENAI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "llama": "LLAMA_API_KEY",
        "codex": "CODEX_AUTH",
        "local": "",
    }
    return mapping.get(provider.lower(), "OPENAI_API_KEY")


JANUS_OPS_REFERENCE = """## Janus Ops Reference
When the user asks how to operate Janus itself (start/stop, profiles, MCPs,
Telegram), answer from this reference; these are terminal commands the user
runs themselves (you cannot run them):
- Runtime: `janus serve` (foreground), `janus serve --background` (detached,
  ideal on a VPS; logs in <data>/logs/runtime.log), `janus stop`,
  `janus restart`, `janus status`. Permanent service:
  `services/agent-runtime/scripts/install_user_service.sh` then
  `systemctl --user enable --now janus-runtime`.
- Profiles (isolated homes; keys/data/memory never mix):
  `janus profile list|show`, `janus profile create <name> [--use]`,
  `janus profile use <name|none>`, `janus profile remove <name>
  [--delete-data]`. One-off: `JANUS_PROFILE=<name> janus ...` or
  `JANUS_HOME=<dir> janus ...`. Each profile can pin its own port via
  AGENT_RUNTIME_PORT in its .env. Quick views: `/profile` in the CLI REPL
  and `/profile` in Telegram; the actual switch is done in the terminal
  (`janus profile use <name>` + `janus restart`) because it restarts you.
- MCP connectors: `janus mcp status|info <id>|setup <id>|test <id>|doctor|
  uninstall <id>`. Credentials live in the profile's .env; OAuth connectors
  (Gmail, Outlook, Google Calendar/Drive) have guided flows in `janus
  onboard` and `janus mcp setup <id>`. When the user asks YOU to set up or
  remove an MCP: start with `mcp_catalog_tool` (recipe + state), then follow
  its workflow with your mcp_* tools; only interactive OAuth steps go back
  to the user's terminal.
- Models/provider: switch live with `/model <provider> [model]`, `/model <name>`,
  `/pro`, `/flash` in the CLI REPL or Telegram (applies next request, no restart);
  permanent via AGENT_PROVIDER/AGENT_MODEL in the profile .env. Codex uses the
  ChatGPT subscription via OAuth (`codex login`, no API key) and native Codex
  thread memory; switch to it with `/model codex` and sign in with `codex login`.
- Setup/diagnosis: `janus onboard` (guided, resumable), `janus doctor`,
  `janus telegram doctor`."""


class AgentRuntime:
    """Runtime facade for chat execution, either stub or Agentify-backed."""

    SUMMARY_PREFIX = "RESUMEN DE CONVERSACIÓN ANTERIOR:"
    RECENT_MESSAGES_TO_KEEP = 4

    def __init__(self) -> None:
        # Load .env only from JANUS_HOME so an unrelated cwd cannot leak
        # another install's credentials into this runtime.
        home_env = paths.env_file()
        if home_env.exists():
            load_dotenv(dotenv_path=str(home_env), override=False)

        self.mode = (
            "stub"
            if os.getenv("AGENT_RUNTIME_MODE", "agentify").strip().lower() == "stub"
            else "agentify"
        )
        self.provider = os.getenv("AGENT_PROVIDER", DEFAULT_AGENT_PROVIDER)
        self.model_name = os.getenv("AGENT_MODEL", DEFAULT_AGENT_MODEL)
        self.agent_name = os.getenv("AGENT_NAME", "SoulAgent")

        self._agent_settings = AgentSettingsStore(paths.agent_settings_path())

        self.provider = str(self._resolve_setting("AGENT_PROVIDER", self.provider))
        self.model_name = str(self._resolve_setting("AGENT_MODEL", self.model_name))

        def resolve_p(key: str, default: Path) -> Path:
            return Path(self._resolve_setting(key, str(default))).expanduser().resolve()

        self._system_prompt_path = resolve_p(
            "AGENT_SYSTEM_PROMPT_PATH", paths.prompt_layer_path("system")
        )
        self._identity_path = resolve_p(
            "AGENT_IDENTITY_PATH", paths.prompt_layer_path("identity")
        )
        self._soul_path = resolve_p("AGENT_SOUL_PATH", paths.prompt_layer_path("soul"))
        self._user_prompt_path = resolve_p(
            "AGENT_USER_PROMPT_PATH", paths.prompt_layer_path("user")
        )
        self._tools_prompt_path = resolve_p(
            "AGENT_TOOLS_PROMPT_PATH", paths.prompt_layer_path("tools")
        )
        self._memory_prompt_path = resolve_p(
            "AGENT_MEMORY_PROMPT_PATH", paths.prompt_layer_path("memory")
        )
        self._heartbeat_path = resolve_p(
            "AGENT_HEARTBEAT_PATH", paths.prompt_layer_path("heartbeat")
        )
        self._skills_dir = resolve_p("AGENT_SKILLS_DIR", paths.skills_dir())

        self._skills_prompt_enabled = self._resolve_setting(
            "AGENT_SKILLS_PROMPT_ENABLED", "true"
        ).lower() in {"1", "true", "yes", "on"}
        self._skills_prompt_mode = self._resolve_setting("AGENT_SKILLS_PROMPT_MODE", "index") or "index"
        self._subagent_enabled = self._resolve_setting(
            "AGENT_SUBAGENT_ENABLED", "true"
        ).lower() in {"1", "true", "yes", "on"}
        self._subagent_max_calls_per_request = int(
            self._resolve_setting("AGENT_SUBAGENT_MAX_CALLS_PER_REQUEST", "5")
        )
        self._subagent_max_instruction_chars = int(
            self._resolve_setting("AGENT_SUBAGENT_MAX_INSTRUCTION_CHARS", "3500")
        )
        self._summarize_threshold = int(self._resolve_setting("AGENT_SUMMARIZE_THRESHOLD", "25"))

        if self.mode == "agentify":
            required_key = _required_key_for_provider(self.provider)
            if required_key and self.provider.strip().lower() != "codex" and not os.getenv(required_key):
                logger.warning("Missing provider key '%s'. Falling back to stub mode.", required_key)
                self.mode = "stub"

        self._memory = self._build_memory_service()
        self._async_memory = AsyncMemoryService.from_sync(self._memory)

        default_policy_path = paths.permission_policy_path()
        self._default_permission_policies = load_default_policies(default_policy_path)
        self._mcp_registry = MCPRegistry(store_path=self._mcp_store_path)
        self.system_prompt = self._load_system_prompt()

        self._permission_store = PermissionStore(
            self._db_path,
            default_policies=self._default_permission_policies,
        )
        self._audit_store = AuditStore(self._db_path)
        self._notes_store = NotesStore(self._db_path)
        self._automation_store = AutomationStore(self._db_path)
        self._task_plan_store = TaskPlanStore(self._db_path)

        self._sandbox_dir = paths.sandbox_dir()
        self._sandbox_dir.mkdir(parents=True, exist_ok=True)

        self._workspace_dir = paths.workspace_dir()
        self._workspace_dir.mkdir(parents=True, exist_ok=True)

        self._session_locks: Dict[str, asyncio.Lock] = {}
        self._sessions: Dict[str, AgentSession] = {}
        self._last_active_session: Dict[str, str] = {}

        # Codex thread memory: persist the session→thread map per profile so
        # sessions survive runtime restarts (data_dir is profile-isolated).
        self._codex_memory_mode = str(
            self._resolve_setting("AGENT_CODEX_MEMORY_MODE", "codex_thread")
        ).strip().lower()
        self._codex_thread_map_path = paths.data_dir() / "codex_threads.json"
        # "developer" (default) or "base"; see AgentFactory._apply_codex_overrides.
        self._codex_instructions_mode = str(
            self._resolve_setting("AGENT_CODEX_INSTRUCTIONS_MODE", "developer")
        ).strip().lower()

        self._factory = AgentFactory(
            mode=self.mode,
            provider=self.provider,
            model_name=self.model_name,
            agent_name=self.agent_name,
            system_prompt=self.system_prompt,
            memory=self._memory,
            notes_store=self._notes_store,
            automation_store=self._automation_store,
            task_plan_store=self._task_plan_store,
            mcp_registry=self._mcp_registry,
            permission_store=self._permission_store,
            audit_store=self._audit_store,
            agent_settings=self._agent_settings,
            sandbox_dir=self._sandbox_dir,
            workspace_dir=self._workspace_dir,
            skills_dir=self._skills_dir,
            subagent_enabled=self._subagent_enabled,
            subagent_max_calls_per_request=self._subagent_max_calls_per_request,
            subagent_max_instruction_chars=self._subagent_max_instruction_chars,
            prompt_reloader=self._load_system_prompt,
            codex_thread_map_path=self._codex_thread_map_path,
            codex_memory_mode=self._codex_memory_mode,
            codex_instructions_mode=self._codex_instructions_mode,
        )

    def _load_system_prompt(self) -> str:
        prompt_override = os.getenv("AGENT_SYSTEM_PROMPT")
        if prompt_override and prompt_override.strip():
            return prompt_override.strip()

        def read_prompt_file(path: Path, *, label: str, required: bool = False) -> str:
            if not path.exists() or not path.is_file():
                if required:
                    logger.warning("Prompt layer '%s' not found at '%s'.", label, path)
                return ""
            try:
                return path.read_text(encoding="utf-8", errors="replace").strip()
            except Exception as exc:
                logger.warning("Unable to read prompt layer '%s' from '%s': %s", label, path, exc)
                return ""

        def build_layered_prompt() -> str:
            layers: List[str] = []

            def append_layer(name: str, content: str) -> None:
                cleaned = content.strip()
                if not cleaned:
                    return
                layers.append(f"## Project Context: {name}\n\n{cleaned}")

            system_content = read_prompt_file(self._system_prompt_path, label="system", required=True)
            append_layer("SYSTEM_PROMPT.md", system_content or DEFAULT_SYSTEM_PROMPT)

            identity_content = read_prompt_file(self._identity_path, label="identity")
            append_layer("IDENTITY.md", identity_content)

            if self._soul_path.exists() and self._soul_path.is_file():
                try:
                    soul_content, missing_sections = load_soul_markdown(self._soul_path)
                    if missing_sections:
                        logger.warning(
                            "SOUL file '%s' is missing recommended sections: %s",
                            self._soul_path,
                            ", ".join(missing_sections),
                        )
                    append_layer("SOUL.md", soul_content)
                except Exception as exc:
                    logger.warning("Unable to read AGENT_SOUL_PATH '%s': %s", self._soul_path, exc)

            user_content = read_prompt_file(self._user_prompt_path, label="user")
            append_layer("USER.md", user_content)

            tools_content = read_prompt_file(self._tools_prompt_path, label="tools")
            append_layer("TOOLS.md", tools_content)

            memory_content = read_prompt_file(self._memory_prompt_path, label="memory")
            append_layer("MEMORY.md", memory_content)

            return "\n\n".join(part.strip() for part in layers if part and part.strip()).strip()

        def append_runtime_indexes(base_prompt: str) -> str:
            blocks: List[str] = []
            if self._skills_prompt_enabled:
                try:
                    skill_files = list_skill_files(self._skills_dir)
                    if self._skills_prompt_mode == "full":
                        skills_block = build_skills_prompt_block(skill_files)
                    else:
                        skills_block = build_skills_index_block(skill_files)
                    if skills_block:
                        blocks.append(skills_block)
                except Exception as exc:
                    logger.warning("Unable to load skills prompt block from '%s': %s", self._skills_dir, exc)

            try:
                connectors = self._mcp_registry.list_connectors()
                if connectors:
                    lines = [
                        "## MCP Connectors Index",
                        "Use mcp tools to test/enable/connectors before calling them.",
                    ]
                    for item in connectors[:32]:
                        connector_id = str(item.get("connector_id", "")).strip()
                        kind = str(item.get("kind", "")).strip()
                        enabled = bool(item.get("enabled", False))
                        description = str(item.get("description", "")).strip()
                        status = "enabled" if enabled else "disabled"
                        lines.append(f"- {connector_id} [{kind}, {status}]: {description}")
                    blocks.append("\n".join(lines).strip())
            except Exception as exc:
                logger.warning("Unable to build MCP connectors index block: %s", exc)

            blocks.append(JANUS_OPS_REFERENCE)

            if not blocks:
                return base_prompt.strip()
            return f"{base_prompt.strip()}\n\n" + "\n\n".join(blocks)

        return append_runtime_indexes(build_layered_prompt())

    def prompt_health(self) -> Dict[str, Any]:
        layers = [
            ("SYSTEM_PROMPT.md", self._system_prompt_path, True),
            ("IDENTITY.md", self._identity_path, False),
            ("SOUL.md", self._soul_path, False),
            ("USER.md", self._user_prompt_path, False),
            ("TOOLS.md", self._tools_prompt_path, False),
            ("MEMORY.md", self._memory_prompt_path, False),
        ]
        items: List[Dict[str, Any]] = []
        for name, path, required in layers:
            exists = path.exists() and path.is_file()
            chars = 0
            if exists:
                try:
                    chars = len(path.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    chars = -1
            items.append(
                {
                    "name": name,
                    "path": str(path),
                    "exists": exists,
                    "required": required,
                    "chars": chars,
                }
            )

        skill_count = len(list_skill_files(self._skills_dir))
        prompt = self._load_system_prompt()
        duplicate_terms = {}
        for term in ["Code Modification Ops", "HEARTBEAT_OK", "restart the runtime", "reiniciar el runtime"]:
            count = prompt.lower().count(term.lower())
            if count > 1:
                duplicate_terms[term] = count

        return {
            "total_chars": len(prompt),
            "layers": items,
            "skills_enabled": self._skills_prompt_enabled,
            "skills_mode": self._skills_prompt_mode,
            "skills_count": skill_count,
            "duplicate_terms": duplicate_terms,
        }

    def _build_memory_service(self) -> MemoryService:
        self._memory_store_type = self._resolve_setting("AGENT_MEMORY_STORE", "sqlite").lower()
        self._db_path = paths.runtime_db_path()
        self._mcp_store_path = paths.mcp_store_path()

        self._memory_db_path = paths.memory_db_path()
        self._memory_db_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            if self._memory_store_type == "redis":
                from agentify.memory.stores import RedisStore

                url = self._resolve_setting("REDIS_URL", "redis://localhost:6379/0")
                store = RedisStore(url=url)
                logger.info("Memory backend initialized: Redis at %s", url)
            elif self._memory_store_type == "elasticsearch":
                from agentify.memory.stores import ElasticsearchStore

                url = self._resolve_setting("ELASTICSEARCH_URL", "http://localhost:9200")
                store = ElasticsearchStore(url=url)
                logger.info("Memory backend initialized: Elasticsearch at %s", url)
            else:
                store = SQLiteStore(db_path=str(self._memory_db_path))
                logger.info("Memory backend initialized: SQLite at %s", self._memory_db_path)

            # Higher thresholds to prevent library-level pruning before our compacting logic.
            policy = MemoryPolicy(store=store, max_user_msgs=200, max_assistant_msgs=200)
            return MemoryService(store=store, policy=policy)

        except Exception as exc:
            logger.warning(
                "Failed to initialize %s store: %s. Falling back to SQLite.",
                self._memory_store_type,
                exc,
            )
            self._memory_store_type = "sqlite"
            fallback_store = SQLiteStore(db_path=str(self._memory_db_path))
            fallback_policy = MemoryPolicy(store=fallback_store, max_user_msgs=200, max_assistant_msgs=200)
            return MemoryService(store=fallback_store, policy=fallback_policy)

    def _resolve_setting(self, key: str, default: Any) -> Any:
        env_value = os.getenv(key)
        if env_value is not None:
            return env_value
        return self._agent_settings.get(key, default)

    @property
    def automation_store(self) -> AutomationStore:
        return self._automation_store

    @property
    def memory_backend(self) -> str:
        return self._memory_store_type

    def list_memory_conversations(
        self,
        *,
        user_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[MemoryAddress]:
        items = self._memory.list_conversations(limit=limit, offset=offset)
        if not user_id:
            return items
        return [item for item in items if item.user_id == user_id]

    def get_memory_history(self, *, user_id: str, session_id: str) -> List[Dict[str, Any]]:
        addr = self._memory_address(user_id=user_id, session_id=session_id)
        return self._memory.get_history(addr)

    def clear_memory_history(self, *, user_id: str, session_id: str) -> None:
        addr = self._memory_address(user_id=user_id, session_id=session_id)
        self._memory.delete_history(addr)
        # With Codex thread memory, wiping Agentify history is not enough: the
        # model reads the native Codex thread. Forget the session→thread mapping
        # so the next turn starts a fresh thread instead of resuming the old one.
        if self._factory.codex_thread_memory_active:
            self._drop_codex_thread(addr)
        self._factory.clear_session_cache(user_id=user_id, session_id=session_id)

    def _drop_codex_thread(self, addr: MemoryAddress) -> None:
        """Remove a session's entry from the persisted Codex thread map."""
        path = self._codex_thread_map_path
        if path is None or not path.exists():
            return
        key = addr.key_str() if hasattr(addr, "key_str") else str(addr)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read Codex thread map %s: %s", path, exc)
            return
        if not isinstance(data, dict) or key not in data:
            return
        data.pop(key, None)
        try:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
            logger.info("Dropped Codex thread mapping for session key %s", key)
        except Exception as exc:
            logger.warning("Could not persist Codex thread map %s: %s", path, exc)

    def _memory_address(self, *, user_id: str, session_id: str) -> MemoryAddress:
        return MemoryAddress(
            user_id=user_id,
            conversation_id=session_id,
            agent_id=self.agent_name,
        )

    def _stub_reply(self, message: str) -> str:
        return (
            "[stub] Received: "
            f"{message.strip()}\n"
            "Agentify execution is unavailable in this environment."
        )

    def _get_session_lock(self, user_id: str, session_id: str) -> asyncio.Lock:
        lock_key = f"{self.agent_name}:{user_id}:{session_id}"
        if lock_key not in self._session_locks:
            self._session_locks[lock_key] = asyncio.Lock()
        return self._session_locks[lock_key]

    def _session_key(self, user_id: str, session_id: str) -> str:
        return f"{self.agent_name}:{user_id}:{session_id}"

    def _get_session_state(self, user_id: str, session_id: str) -> AgentSession:
        key = self._session_key(user_id, session_id)
        if key not in self._sessions:
            self._sessions[key] = AgentSession(user_id=user_id, session_id=session_id)
        return self._sessions[key]

    def interrupt_session(
        self,
        *,
        user_id: str,
        session_id: str,
        mode: str,
        message: str,
        run_id: str | None = None,
    ) -> Dict[str, Any]:
        mode = mode.strip().lower()
        message = message.strip()
        if mode not in {"queue", "redirect", "cancel", "inject"}:
            raise ValueError("mode must be one of: queue, redirect, cancel, inject")

        session = self._get_session_state(user_id, session_id)
        active_run = session.active_run
        if run_id and active_run is not None and active_run.run_id != run_id:
            raise ValueError("run_id does not match the active run")

        if mode == "queue":
            session.queued_inputs.append(message)
            status = "queued"
        elif mode == "inject":
            session.mid_turn_inputs.append(message)
            status = "queued_for_mid_turn_injection" if active_run is not None else "stored"
        else:
            session.pending_interrupt = PendingInterrupt(mode=mode, message=message, run_id=run_id)
            if mode == "cancel" and active_run is not None:
                active_run.cancel_requested = True
            status = "pending" if active_run is not None else "stored"

        self._audit_store.record(
            event_type="session_interrupt",
            correlation_id=None,
            user_id=user_id,
            payload={"session_id": session_id, "mode": mode, "run_id": run_id},
            result={"status": status, "active_run_id": active_run.run_id if active_run else None},
        )
        return {
            "status": status,
            "user_id": user_id,
            "session_id": session_id,
            "mode": mode,
            "run_id": active_run.run_id if active_run else None,
            "queued_count": len(session.queued_inputs) + len(session.mid_turn_inputs),
        }

    def _build_mid_turn_injection_message(self, messages: list[str]) -> str:
        if len(messages) == 1:
            body = messages[0]
        else:
            body = "\n".join(f"{idx}. {item}" for idx, item in enumerate(messages, start=1))
        return (
            "[mid_turn_injection]\n"
            "Nueva instrucción recibida durante la tarea en curso. "
            "Reevalúa el plan en este punto seguro, conserva los resultados útiles ya obtenidos "
            "y no reinicies trabajo innecesariamente.\n"
            f"{body}"
        )

    def _tool_post_interrupt_hook(
        self,
        *,
        user_id: str,
        session_id: str,
        agent: BaseAgent,
        **_: Any,
    ) -> None:
        """Hybrid interrupt bridge using agentify tool_post_hooks.

        This runs after each tool execution and applies queued user interrupts
        and mid-turn injections directly into memory so the next model step can
        react without waiting for runtime-only safe-boundary callbacks.
        """
        session = self._get_session_state(user_id, session_id)
        run = session.active_run
        if run is not None:
            run.current_phase = "tool_post_hook"

        addr = self._memory_address(user_id=user_id, session_id=session_id)

        pending = session.pending_interrupt
        if pending is not None:
            if pending.run_id and run is not None and pending.run_id != run.run_id:
                pending = None
            else:
                session.pending_interrupt = None
                if pending.mode == "cancel":
                    self._memory.append_history(
                        addr,
                        {
                            "role": "user",
                            "content": (
                                "[User interruption received while the previous task was running]\n"
                                "Cancel immediately. Do not execute more tools. "
                                "Return only a brief cancellation acknowledgment."
                            ),
                        },
                    )
                    if run is not None:
                        run.current_phase = "cancel_requested"
                elif pending.mode == "redirect":
                    self._memory.append_history(
                        addr,
                        {
                            "role": "user",
                            "content": (
                                "[User interruption received while the previous task was running]\n"
                                f"{pending.message}\n"
                                "Re-evaluate the plan before continuing."
                            ),
                        },
                    )
                    if run is not None:
                        run.current_phase = "redirected"

        if session.mid_turn_inputs:
            messages = list(session.mid_turn_inputs)
            session.mid_turn_inputs.clear()
            self._memory.append_history(
                addr,
                {
                    "role": "user",
                    "content": self._build_mid_turn_injection_message(messages),
                },
            )
            if run is not None:
                run.current_phase = "mid_turn_injection_applied"
            self._audit_store.record(
                event_type="mid_turn_injection_applied",
                correlation_id=None,
                user_id=user_id,
                payload={"session_id": session_id, "count": len(messages)},
                result={"run_id": run.run_id if run else None, "source": "tool_post_hook"},
            )

    async def _safe_boundary_interrupt_hook(
        self,
        *,
        user_id: str,
        session_id: str,
        agent: BaseAgent,
        addr: MemoryAddress,
    ) -> None:
        session = self._get_session_state(user_id, session_id)
        run = session.active_run
        if run is not None:
            run.current_phase = "safe_boundary"

        pending = session.pending_interrupt
        if pending is not None:
            if pending.run_id and run is not None and pending.run_id != run.run_id:
                pending = None
            else:
                session.pending_interrupt = None
                if pending.mode == "cancel":
                    if run is not None:
                        run.status = "cancelled"
                    raise AgentRunCancelled("Cancelado en punto seguro.")

        if pending is not None and pending.mode == "redirect":
            message = (
                "[User interruption received while the previous task was running]\n"
                f"{pending.message}\n"
                "Re-evaluate the plan before continuing."
            )
            await agent._aadd(role="user", content=message, addr=addr)
            if run is not None:
                run.current_phase = "redirected"

        if session.mid_turn_inputs:
            messages = list(session.mid_turn_inputs)
            session.mid_turn_inputs.clear()
            await agent._aadd(
                role="user",
                content=self._build_mid_turn_injection_message(messages),
                addr=addr,
            )
            if run is not None:
                run.current_phase = "mid_turn_injection_applied"
            self._audit_store.record(
                event_type="mid_turn_injection_applied",
                correlation_id=None,
                user_id=user_id,
                payload={"session_id": session_id, "count": len(messages)},
                result={"run_id": run.run_id if run else None},
            )

    @staticmethod
    def _payload_bool(payload: ChatRequest, key: str) -> bool:
        metadata = payload.metadata or {}
        value = metadata.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return False

    async def _remove_partial_turn_for_permission_resume(
        self,
        *,
        addr: MemoryAddress,
        user_id: str,
        session_id: str,
        message: str,
    ) -> None:
        """
        Permission resume currently replays the original user message.

        If the previous attempt already persisted that user message, remove the partial
        turn from that message onwards before replaying it. This avoids duplicate user
        messages and stale assistant/tool fragments in memory.
        """
        message_text = message.strip()
        if not message_text:
            return

        history = await self._async_memory.get_history(addr)
        if not history:
            return

        cut_idx: int | None = None
        for idx in range(len(history) - 1, -1, -1):
            raw_msg = history[idx]
            if not isinstance(raw_msg, dict):
                continue
            role = str(raw_msg.get("role", "")).lower().strip()
            content = str(raw_msg.get("content") or "").strip()
            if role == "user" and content == message_text:
                cut_idx = idx
                break

        if cut_idx is None:
            return

        trimmed_history = history[:cut_idx]
        await self._async_memory.replace_history(addr, trimmed_history)
        self._factory.clear_session_cache(user_id=user_id, session_id=session_id)

        logger.info(
            "Removed partial permission turn before resume for user_id=%s session_id=%s",
            user_id,
            session_id,
        )

    async def _sanitize_incomplete_tool_turns(
        self,
        *,
        addr: MemoryAddress,
        user_id: str,
        session_id: str,
    ) -> bool:
        """Repair malformed tool-call turns in application memory.

        If a previous run crashed after storing assistant.tool_calls but before all
        corresponding tool messages were written, providers can reject the next
        request with invalid_request_error. This trims only malformed segments,
        preserving the rest of the conversation.
        """
        history = await self._async_memory.get_history(addr)
        if not history:
            return False

        cleaned: list[dict[str, Any]] = []
        i = 0
        removed = 0

        while i < len(history):
            msg = history[i]
            if not isinstance(msg, dict):
                cleaned.append(msg)
                i += 1
                continue

            role = str(msg.get("role", "")).strip().lower()

            if role == "tool":
                removed += 1
                i += 1
                continue

            tool_calls = msg.get("tool_calls") if role == "assistant" else None
            if not isinstance(tool_calls, list) or not tool_calls:
                cleaned.append(msg)
                i += 1
                continue

            required_ids = {
                str(tc.get("id", "")).strip()
                for tc in tool_calls
                if isinstance(tc, dict) and str(tc.get("id", "")).strip()
            }

            j = i + 1
            tool_msgs: list[dict[str, Any]] = []
            while j < len(history):
                next_msg = history[j]
                if not isinstance(next_msg, dict):
                    break
                next_role = str(next_msg.get("role", "")).strip().lower()
                if next_role != "tool":
                    break
                tool_msgs.append(next_msg)
                j += 1

            seen_ids = {
                str(tmsg.get("tool_call_id", "")).strip()
                for tmsg in tool_msgs
                if str(tmsg.get("tool_call_id", "")).strip()
            }

            if required_ids and required_ids.issubset(seen_ids):
                cleaned.append(msg)
                cleaned.extend(tool_msgs)
            else:
                removed += 1 + len(tool_msgs)

            i = j

        if removed <= 0 or cleaned == history:
            return False

        await self._async_memory.replace_history(addr, cleaned)
        self._factory.clear_session_cache(user_id=user_id, session_id=session_id)
        logger.warning(
            "Repaired malformed tool-call memory for user_id=%s session_id=%s removed=%s",
            user_id,
            session_id,
            removed,
        )
        return True

    async def ask(self, payload: ChatRequest) -> str:
        if self.mode == "stub":
            return self._stub_reply(payload.message)

        runtime_command_response = await self._handle_runtime_command(payload)
        if runtime_command_response is not None:
            return runtime_command_response

        addr = self._memory_address(user_id=payload.user_id, session_id=payload.session_id)
        grants = self._extract_grants(payload)

        self._last_active_session[payload.user_id] = payload.session_id
        self._automation_store.set_state(f"last_active_session:{payload.user_id}", payload.session_id)

        lock = self._get_session_lock(payload.user_id, payload.session_id)
        async with lock:
            await self._sanitize_incomplete_tool_turns(
                addr=addr,
                user_id=payload.user_id,
                session_id=payload.session_id,
            )

            if self._payload_bool(payload, "resumed_after_permission"):
                await self._remove_partial_turn_for_permission_resume(
                    addr=addr,
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                    message=payload.message,
                )

            agent = self._factory.get_agent(
                user_id=payload.user_id,
                session_id=payload.session_id,
                stream=False,
            )
            self._factory.register_session_scoped_tools(
                agent=agent,
                user_id=payload.user_id,
                session_id=payload.session_id,
                get_memory_address_fn=self._memory_address,
            )
            agent.tool_post_hooks = [
                lambda agent, **kwargs: self._tool_post_interrupt_hook(
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                    agent=agent,
                    **kwargs,
                )
            ]
            agent.safe_boundary_hooks = [
                lambda agent, addr, **_: self._safe_boundary_interrupt_hook(
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                    agent=agent,
                    addr=addr,
                )
            ]

            try:
                with bind_permission_context(
                    user_id=payload.user_id,
                    grants=grants,
                    session_id=payload.session_id,
                ):
                    session = self._get_session_state(payload.user_id, payload.session_id)
                    session.active_run = AgentRun(
                        run_id=uuid.uuid4().hex,
                        user_id=payload.user_id,
                        session_id=payload.session_id,
                        current_phase="llm",
                    )
                    response = await agent.arun(payload.message, addr=addr)
                    if not isinstance(response, str):
                        response = "".join([chunk async for chunk in response])
                    if session.active_run is not None and session.active_run.status == "running":
                        session.active_run.status = "completed"

                    while session.queued_inputs:
                        queued_message = session.queued_inputs.pop(0)
                        session.active_run = AgentRun(
                            run_id=uuid.uuid4().hex,
                            user_id=payload.user_id,
                            session_id=payload.session_id,
                            current_phase="llm",
                        )
                        queued_response = await agent.arun(queued_message, addr=addr)
                        if not isinstance(queued_response, str):
                            queued_response = "".join([chunk async for chunk in queued_response])
                        response = f"{response}\n\n[Queued input]\n{queued_response}".strip()
                        if session.active_run is not None and session.active_run.status == "running":
                            session.active_run.status = "completed"
                    session.active_run = None
            except AgentRunCancelled:
                self._get_session_state(payload.user_id, payload.session_id).active_run = None
                response = "Cancelado en punto seguro."
            except PermissionRequiredSignal as exc:
                self._get_session_state(payload.user_id, payload.session_id).active_run = None
                raise PermissionRequiredDuringExecution(
                    exc.scope,
                    exc.reason,
                    command=getattr(exc, "command", None),
                    risk=getattr(exc, "risk", None),
                ) from None
            except PermissionDeniedSignal as exc:
                self._get_session_state(payload.user_id, payload.session_id).active_run = None
                raise PermissionDeniedDuringExecution(
                    exc.scope,
                    exc.reason,
                    command=getattr(exc, "command", None),
                    risk=getattr(exc, "risk", None),
                ) from None

            await self._summarize_history_if_needed(payload.user_id, payload.session_id, agent)

        return response

    async def _handle_runtime_command(self, payload: ChatRequest) -> str | None:
        command = payload.message.strip().lower()
        if command == "/reset":
            addr = self._memory_address(user_id=payload.user_id, session_id=payload.session_id)
            await self._async_memory.replace_history(addr, [])
            self._factory.clear_session_cache(user_id=payload.user_id, session_id=payload.session_id)
            return "✅ Sesión reiniciada."
        if command in {"/pro", "/flash"}:
            preset = get_model_preset(command.lstrip("/"))
            model = preset["model"]
            provider = preset["provider"]
            label = preset["label"]
            result = self.set_model(model_name=model, provider=provider, user_id=payload.user_id)
            previous = result.get("previous", {}) if isinstance(result, dict) else {}
            previous_model = str(previous.get("model", "desconocido"))
            return f"Modelo cambiado a {label}: `{provider}/{model}`\nAnterior: `{previous_model}`\nAplicado desde la próxima respuesta."
        return None

    async def run_internal_event(self, event: Dict[str, Any]) -> str:
        event_type = str(event.get("type", "internal_event"))
        user_id = str(event.get("user_id", "default_user"))
        session_id = str(event.get("session_id", "default_session"))
        payload_raw = event.get("payload")
        payload = payload_raw if isinstance(payload_raw, dict) else {}
        grants = {str(x).strip().lower() for x in payload.get("approved_scopes", []) if str(x).strip()}

        # Crons are self-contained: run in an isolated execution session.
        # Heartbeats inject into the ongoing conversation, so they use the last active session.
        if event_type == "heartbeat":
            target_session_id = (
                self._last_active_session.get(user_id)
                or self._automation_store.get_state(f"last_active_session:{user_id}")
                or session_id
            )
            message = build_heartbeat_internal_message(event, self._heartbeat_path)
        else:
            target_session_id = str(
                payload.get("execution_session_id") or f"auto-run-{event.get('id', 'unknown')}"
            )
            message = build_automation_internal_message(event)

        addr = self._memory_address(user_id=user_id, session_id=target_session_id)
        agent = self._factory.get_agent(user_id=user_id, session_id=target_session_id, stream=False)
        self._factory.register_session_scoped_tools(
            agent=agent,
            user_id=user_id,
            session_id=target_session_id,
            get_memory_address_fn=self._memory_address,
        )

        lock = self._get_session_lock(user_id, target_session_id)
        async with lock:
            await self._sanitize_incomplete_tool_turns(
                addr=addr,
                user_id=user_id,
                session_id=target_session_id,
            )

            original_history = self._memory.get_history(addr)
            try:
                with bind_permission_context(
                    user_id=user_id,
                    grants=grants,
                    session_id=target_session_id,
                ):
                    response = await agent.arun(message, addr=addr, input_role="system")
            except PermissionRequiredSignal as exc:
                self._memory.replace_history(addr, original_history)
                raise PermissionRequiredDuringExecution(
                    exc.scope,
                    exc.reason,
                    command=getattr(exc, "command", None),
                    risk=getattr(exc, "risk", None),
                ) from None
            except PermissionDeniedSignal as exc:
                self._memory.replace_history(addr, original_history)
                raise PermissionDeniedDuringExecution(
                    exc.scope,
                    exc.reason,
                    command=getattr(exc, "command", None),
                    risk=getattr(exc, "risk", None),
                ) from None
            except Exception:
                self._memory.replace_history(addr, original_history)
                raise

            response_text = response if isinstance(response, str) else "".join([chunk async for chunk in response])

            # Restore history: erase internal system event and tool calls.
            # Re-append only the assistant response text when it is not silent.
            self._memory.replace_history(addr, original_history)
            if not self.is_silent_internal_response(response_text):
                self._memory.append_history(addr, {"role": "assistant", "content": response_text})

            await self._summarize_history_if_needed(user_id, target_session_id, agent)
            return response_text

    def is_silent_internal_response(self, text: str) -> bool:
        return text.strip().upper() == HEARTBEAT_SILENCE_TOKEN

    async def ask_stream(self, payload: ChatRequest) -> AsyncGenerator[str, None]:
        async for event in self.ask_stream_events(payload):
            if event.get("type") == "chunk":
                yield event.get("token", "")

    async def ask_stream_events(self, payload: ChatRequest) -> AsyncGenerator[Dict[str, str], None]:
        if self.mode == "stub":
            for part in self._stub_reply(payload.message).split(" "):
                yield {"type": "chunk", "token": part + " "}
            return

        runtime_command_response = await self._handle_runtime_command(payload)
        if runtime_command_response is not None:
            yield {"type": "chunk", "token": runtime_command_response}
            return

        addr = self._memory_address(user_id=payload.user_id, session_id=payload.session_id)
        grants = self._extract_grants(payload)

        self._last_active_session[payload.user_id] = payload.session_id
        self._automation_store.set_state(f"last_active_session:{payload.user_id}", payload.session_id)

        reasoning_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        reasoning_callback = _ReasoningQueueCallback(reasoning_queue)

        def emit_reasoning() -> List[Dict[str, str]]:
            items: List[Dict[str, str]] = []
            while not reasoning_queue.empty():
                try:
                    item = reasoning_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

                if not isinstance(item, dict):
                    continue

                event_type = str(item.get("type", "")).strip()
                if event_type in {"reasoning", "reasoning_full"}:
                    content = str(item.get("text", ""))
                    if content:
                        items.append({"type": event_type, "text": content})
                elif event_type == "assistant_with_tools":
                    items.append(
                        {
                            "type": event_type,
                            "content": str(item.get("content", "")),
                            "tools": str(item.get("tools", "")).strip(),
                            "reasoning": str(item.get("reasoning", "")),
                        }
                    )
            return items

        lock = self._get_session_lock(payload.user_id, payload.session_id)
        agent: BaseAgent | None = None

        try:
            async with lock:
                await self._sanitize_incomplete_tool_turns(
                    addr=addr,
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                )

                if self._payload_bool(payload, "resumed_after_permission"):
                    await self._remove_partial_turn_for_permission_resume(
                        addr=addr,
                        user_id=payload.user_id,
                        session_id=payload.session_id,
                        message=payload.message,
                    )

                agent = self._factory.get_agent(
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                    stream=True,
                )
                self._factory.register_session_scoped_tools(
                    agent=agent,
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                    get_memory_address_fn=self._memory_address,
                )
                agent.tool_post_hooks = [
                    lambda agent, **kwargs: self._tool_post_interrupt_hook(
                        user_id=payload.user_id,
                        session_id=payload.session_id,
                        agent=agent,
                        **kwargs,
                    )
                ]
                agent.safe_boundary_hooks = [
                    lambda agent, addr, **_: self._safe_boundary_interrupt_hook(
                        user_id=payload.user_id,
                        session_id=payload.session_id,
                        agent=agent,
                        addr=addr,
                    )
                ]
                agent.callbacks.append(reasoning_callback)

                with bind_permission_context(
                    user_id=payload.user_id,
                    grants=grants,
                    session_id=payload.session_id,
                ):
                    session = self._get_session_state(payload.user_id, payload.session_id)
                    session.active_run = AgentRun(
                        run_id=uuid.uuid4().hex,
                        user_id=payload.user_id,
                        session_id=payload.session_id,
                        current_phase="llm",
                    )
                    response = await agent.arun(payload.message, addr=addr)

                    if isinstance(response, str):
                        for item in emit_reasoning():
                            yield item
                        yield {"type": "chunk", "token": response}
                    else:
                        async for chunk in response:
                            for item in emit_reasoning():
                                yield item

                            if (
                                isinstance(chunk, str)
                                and chunk.startswith("\x1eagentify_event:")
                                and chunk.endswith("\x1e")
                            ):
                                try:
                                    event = json.loads(chunk[len("\x1eagentify_event:") : -1])
                                    if isinstance(event, dict):
                                        yield {str(k): str(v) for k, v in event.items()}
                                        continue
                                except Exception:
                                    pass

                            yield {"type": "chunk", "token": chunk}

                    for item in emit_reasoning():
                        yield item

                    if await self._summarize_history_if_needed(payload.user_id, payload.session_id, agent):
                        yield {
                            "type": "history_summarized",
                            "message": "Memoria comprimida para ahorrar tokens.",
                        }

                    if session.active_run is not None and session.active_run.status == "running":
                        session.active_run.status = "completed"

                    while session.queued_inputs:
                        queued_message = session.queued_inputs.pop(0)
                        yield {"type": "queued_input_started", "message": queued_message}
                        session.active_run = AgentRun(
                            run_id=uuid.uuid4().hex,
                            user_id=payload.user_id,
                            session_id=payload.session_id,
                            current_phase="llm",
                        )
                        queued_response = await agent.arun(queued_message, addr=addr)
                        if isinstance(queued_response, str):
                            yield {"type": "chunk", "token": "\n\n[Queued input]\n" + queued_response}
                        else:
                            yield {"type": "chunk", "token": "\n\n[Queued input]\n"}
                            async for chunk in queued_response:
                                for item in emit_reasoning():
                                    yield item
                                yield {"type": "chunk", "token": chunk}
                        if session.active_run is not None and session.active_run.status == "running":
                            session.active_run.status = "completed"
                    session.active_run = None

        except AgentRunCancelled as exc:
            self._get_session_state(payload.user_id, payload.session_id).active_run = None
            yield {"type": "chunk", "token": str(exc)}
            return
        except PermissionRequiredSignal as exc:
            self._get_session_state(payload.user_id, payload.session_id).active_run = None
            for item in emit_reasoning():
                yield item

            event: Dict[str, str] = {
                "type": "permission_required",
                "tool_name": exc.scope,
                "reason": exc.reason,
            }
            command = getattr(exc, "command", None)
            if command is not None:
                event["command"] = command
            risk = getattr(exc, "risk", None)
            if risk is not None:
                event["risk"] = risk
            yield event
            return

        except PermissionDeniedSignal as exc:
            self._get_session_state(payload.user_id, payload.session_id).active_run = None
            for item in emit_reasoning():
                yield item

            event = {
                "type": "blocked",
                "tool_name": exc.scope,
                "reason": exc.reason,
            }
            command = getattr(exc, "command", None)
            if command is not None:
                event["command"] = command
            risk = getattr(exc, "risk", None)
            if risk is not None:
                event["risk"] = risk
            yield event
            return

        finally:
            self._get_session_state(payload.user_id, payload.session_id).active_run = None
            if agent is not None and reasoning_callback in agent.callbacks:
                agent.callbacks.remove(reasoning_callback)

    async def _summarize_history_if_needed(
        self,
        user_id: str,
        session_id: str,
        agent: BaseAgent,
    ) -> bool:
        # With Codex thread memory the model reads its own native thread, not
        # Agentify memory, and Codex auto-compacts long threads itself. Our
        # summarizer would spend an extra LLM call rewriting memory the model
        # never sees, so skip it entirely in that mode.
        if self._factory.codex_thread_memory_active:
            return False

        addr = self._memory_address(user_id=user_id, session_id=session_id)
        history = await self._async_memory.get_history(addr)

        def as_text(value: Any) -> str:
            if value is None:
                return ""
            if isinstance(value, str):
                return value.strip()
            try:
                return json.dumps(value, ensure_ascii=False)
            except Exception:
                return str(value).strip()

        def tool_call_summary(message: Dict[str, Any]) -> str:
            tool_calls = message.get("tool_calls")
            if not tool_calls:
                return ""

            names: list[str] = []
            for call in tool_calls:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                name = function.get("name")
                if name:
                    names.append(str(name))

            if not names:
                return "[El asistente realizó llamadas a herramientas.]"

            return f"[El asistente realizó llamadas a herramientas: {', '.join(names)}.]"

        previous_summary_parts: list[str] = []
        compactable_messages: list[tuple[int, str, str]] = []
        recent_candidates: list[tuple[int, Dict[str, str]]] = []

        for idx, raw_msg in enumerate(history):
            if not isinstance(raw_msg, dict):
                continue

            role = str(raw_msg.get("role", "")).lower().strip()
            content = as_text(raw_msg.get("content"))

            if role == "system":
                if content.startswith(self.SUMMARY_PREFIX):
                    previous = content[len(self.SUMMARY_PREFIX) :].strip()
                    if previous:
                        previous_summary_parts.append(previous)
                continue

            if role == "user":
                if content:
                    msg = {"role": "user", "content": content}
                    compactable_messages.append((idx, "user", content))
                    recent_candidates.append((idx, msg))
                continue

            if role == "assistant":
                if content:
                    msg = {"role": "assistant", "content": content}
                    compactable_messages.append((idx, "assistant", content))
                    recent_candidates.append((idx, msg))
                else:
                    call_summary = tool_call_summary(raw_msg)
                    if call_summary:
                        compactable_messages.append((idx, "assistant", call_summary))
                continue

            if role == "tool":
                # Tool outputs can be huge. Keep enough signal for the summary, not a full dump.
                if content:
                    compactable_messages.append((idx, "tool", content[:4000]))
                continue

        user_messages_count = sum(1 for _, role, _ in compactable_messages if role == "user")
        if user_messages_count < self._summarize_threshold:
            return False

        to_keep_indexed = recent_candidates[-self.RECENT_MESSAGES_TO_KEEP :]
        to_keep = [msg for _, msg in to_keep_indexed]

        if to_keep_indexed:
            keep_boundary_idx = min(idx for idx, _ in to_keep_indexed)
            to_summarize = [
                (role, content)
                for idx, role, content in compactable_messages
                if idx < keep_boundary_idx
            ]
        else:
            to_summarize = [(role, content) for _, role, content in compactable_messages]

        if not to_summarize:
            return False

        previous_summary = "\n\n".join(previous_summary_parts).strip()

        logger.info(
            "Threshold reached (%d user messages). Summarizing old history for session %s...",
            user_messages_count,
            session_id,
        )

        role_labels = {
            "user": "Usuario",
            "assistant": "Asistente",
            "tool": "Herramienta",
        }

        old_messages_block = "\n\n---\n\n".join(
            f"[{role_labels.get(role, role)} #{idx + 1}]\n{content}"
            for idx, (role, content) in enumerate(to_summarize)
            if content.strip()
        )

        summary_user_prompt = (
            "RESUMEN ANTERIOR:\n"
            f"{previous_summary or '(vacío)'}\n\n"
            "MENSAJES ANTIGUOS A COMPACTAR (en orden cronológico):\n"
            f"{old_messages_block}"
        )

        summary_system_prompt = """
Eres un compactador interno de memoria conversacional.

Tu salida será usada como contexto interno para que un asistente continúe la conversación.

Objetivo: producir una síntesis útil, densa y fiel. Debe permitir continuar la sesión sin perder decisiones, detalles técnicos, preferencias, errores, archivos tocados, comandos, IDs, automatizaciones, cambios hechos y tareas pendientes.

Reglas estrictas:
- No respondas al usuario.
- No escribas una transcripción mensaje a mensaje.
- No copies frases literales salvo que sean requisitos exactos, comandos, errores, rutas, nombres de archivos, IDs, variables, prompts o decisiones importantes.
- No uses etiquetas como "Usuario:", "User:", "Assistant:", "Asistente:" o similares.
- No digas "el asistente dijo" salvo que sea estrictamente necesario.
- Convierte la conversación en memoria factual y narrativa compacta.
- Conserva detalles concretos, no solo conclusiones generales.
- Incluye contexto suficiente para entender por qué se tomó cada decisión importante.
- Mantén literalmente nombres propios, rutas, comandos, identificadores, errores técnicos, modelos, variables de entorno, políticas, requisitos y frases del usuario que sean restricciones estables.
- Elimina saludos, disculpas, relleno, explicaciones repetidas y estilo conversacional.
- Fusiona el resumen anterior con los mensajes antiguos. No sobrescribas detalles anteriores si siguen siendo relevantes.
- Da más peso a requisitos del usuario, cambios de código/configuración, estado técnico actual, pruebas ejecutadas, fallos encontrados, fixes aplicados y pendientes.
- Si hubo tool outputs importantes, resume su resultado real. Si un output fue ruido o demasiado largo, extrae solo señal útil.
- Si algo fue descartado o corregido después, deja claro el estado final.
- No incluyas los mensajes recientes que no aparecen en el bloque a compactar.
- No inventes. Si no hay evidencia de algo, no lo incluyas.

Formato obligatorio:
- Resumen narrativo compacto:
- Detalles técnicos relevantes:
- Decisiones y requisitos confirmados:
- Cambios realizados y verificados:
- Estado actual / resultado final:
- Preferencias y restricciones del usuario:
- Pendientes y próximos pasos:

Guía de densidad:
- Cada sección debe tener bullets concretos.
- No seas ultrabreve si hay detalles importantes.
- No superes lo necesario: prioriza información que cambiaría cómo continuar la conversación.
- Mejor 15 bullets útiles que 5 bullets genéricos.
""".strip()

        try:
            async_client: Any = agent._get_async_client()
            response = await async_client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": summary_system_prompt},
                    {"role": "user", "content": summary_user_prompt},
                ],
                temperature=0.0,
                stream=False,
            )

            if not response.choices:
                return False

            summary = as_text(response.choices[0].message.content)
            if not summary:
                return False

            bad_markers = [
                "Usuario:",
                "User:",
                "Assistant:",
                "Asistente:",
            ]
            if any(marker in summary for marker in bad_markers):
                logger.warning(
                    "Generated summary for session %s looks transcript-like. Keeping it, but prompt should be reviewed.",
                    session_id,
                )

            new_history: list[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": self.system_prompt or "You are a helpful assistant.",
                },
                {
                    "role": "system",
                    "content": f"{self.SUMMARY_PREFIX}\n{summary}",
                },
            ]
            new_history.extend(to_keep)

            await self._async_memory.replace_history(addr, new_history)
            self._factory.clear_session_cache(user_id=user_id, session_id=session_id)

            logger.info(
                "History compacted for session %s. New structure: system prompt + summary + %d recent messages.",
                session_id,
                len(to_keep),
            )
            return True

        except Exception:
            logger.exception("Failed to summarize history for session %s", session_id)
            return False

    def _extract_grants(self, payload: ChatRequest) -> Set[str]:
        metadata = payload.metadata or {}
        raw_grants = metadata.get("permission_grants")
        if not isinstance(raw_grants, list):
            return set()
        return {str(x).strip().lower() for x in raw_grants if str(x).strip()}

    def set_model(self, *, model_name: str, provider: str = DEFAULT_AGENT_PROVIDER, user_id: str = "system") -> Dict[str, Any]:
        model = model_name.strip()
        provider_name = provider.strip().lower() or DEFAULT_AGENT_PROVIDER
        if not is_allowed_model(provider_name, model):
            raise ValueError(f"Unsupported model '{model_name}'. Allowed: {sorted(ALLOWED_MODEL_NAMES)}")
        previous = {"provider": self.provider, "model": self.model_name}
        self.provider = provider_name
        self.model_name = model
        os.environ["AGENT_PROVIDER"] = provider_name
        os.environ["AGENT_MODEL"] = model
        self._agent_settings.set("AGENT_PROVIDER", provider_name)
        self._agent_settings.set("AGENT_MODEL", model)
        self._factory.set_model(model_name=model, provider=provider_name)
        self.audit_store.record(
            event_type="model_switched",
            correlation_id=None,
            user_id=user_id,
            payload={"previous": previous},
            result={"provider": provider_name, "model": model},
        )
        return {"ok": True, "previous": previous, "provider": provider_name, "model": model}

    @property
    def permission_store(self) -> PermissionStore:
        return self._permission_store

    @property
    def mcp_registry(self) -> MCPRegistry:
        return self._mcp_registry

    @property
    def sandbox_dir(self) -> Path:
        return self._sandbox_dir

    @property
    def audit_store(self) -> AuditStore:
        return self._audit_store
