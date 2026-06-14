import asyncio
import hashlib
import importlib
import inspect
import logging
import os
import py_compile
from pathlib import Path
from typing import Any, Dict, Iterable, Tuple

from agentify import AgentConfig, BaseAgent, MemoryService
from agentify.multi_agent.tool_wrapper import SpawnAgentTool

from .agent_settings import AgentSettingsStore
from .audit import AuditStore
from .automations import AutomationStore
from .mcp_registry import MCPRegistry
from .permissions import PermissionStore
from .subagent_policy import wrap_subagent_with_policy
from .task_plans import TaskPlanStore
from . import tool_catalog as tool_catalog_module
from . import tools as tools_module
from .tools import NotesStore, build_tools

logger = logging.getLogger(__name__)

class AgentFactory:
    def __init__(
        self,
        mode: str,
        provider: str,
        model_name: str,
        agent_name: str,
        system_prompt: str,
        memory: MemoryService,
        notes_store: NotesStore,
        automation_store: AutomationStore,
        task_plan_store: TaskPlanStore,
        mcp_registry: MCPRegistry,
        permission_store: PermissionStore,
        audit_store: AuditStore,
        agent_settings: AgentSettingsStore,
        sandbox_dir: Path,
        workspace_dir: Path,
        skills_dir: Path,
        subagent_enabled: bool,
        subagent_max_calls_per_request: int,
        subagent_max_instruction_chars: int,
        prompt_reloader: Any,
        codex_thread_map_path: Path | None = None,
        codex_memory_mode: str = "codex_thread",
        codex_instructions_mode: str = "developer",
    ):
        self.mode = mode
        self.provider = provider
        self._codex_thread_map_path = codex_thread_map_path
        self._codex_memory_mode = codex_memory_mode
        self._codex_instructions_mode = codex_instructions_mode
        self.model_name = model_name
        self.agent_name = agent_name
        self.system_prompt = system_prompt
        self._memory = memory
        self._notes_store = notes_store
        self._automation_store = automation_store
        self._task_plan_store = task_plan_store
        self._mcp_registry = mcp_registry
        self._permission_store = permission_store
        self._audit_store = audit_store
        self._agent_settings = agent_settings
        self._sandbox_dir = sandbox_dir
        self._workspace_dir = workspace_dir
        self._skills_dir = skills_dir
        self._subagent_enabled = subagent_enabled
        self._subagent_max_calls_per_request = subagent_max_calls_per_request
        self._subagent_max_instruction_chars = subagent_max_instruction_chars
        self._prompt_reloader = prompt_reloader

        self._agent_cache: Dict[Tuple[str, str, bool], BaseAgent] = {}
        self._base_kwargs: Dict[str, object] = {}
        self._tool_source_signature = self._current_tool_source_signature()

        if self.mode == "agentify":
            self._init_agent_config()

    def _tool_source_paths(self) -> Tuple[Path, Path]:
        return (
            Path(tools_module.__file__).resolve(),
            Path(tool_catalog_module.__file__).resolve(),
        )

    def _current_tool_source_signature(self) -> str:
        digest = hashlib.sha256()
        for path in self._tool_source_paths():
            try:
                stat = path.stat()
            except OSError as exc:
                digest.update(f"{path}:missing:{exc}".encode("utf-8"))
                continue
            digest.update(str(path).encode("utf-8"))
            digest.update(str(stat.st_mtime_ns).encode("ascii"))
            digest.update(str(stat.st_size).encode("ascii"))
        return digest.hexdigest()

    def _reload_tool_sources_if_needed(self, *, force: bool = False) -> None:
        latest = self._current_tool_source_signature()
        if not force and latest == self._tool_source_signature:
            return

        paths = self._tool_source_paths()
        try:
            for path in paths:
                py_compile.compile(str(path), doraise=True)
        except Exception as exc:
            logger.warning("Tool source reload skipped because compilation failed: %s", exc)
            return

        try:
            importlib.invalidate_caches()
            importlib.reload(tool_catalog_module)
            reloaded_tools_module = importlib.reload(tools_module)
            globals()["build_tools"] = reloaded_tools_module.build_tools
            globals()["NotesStore"] = reloaded_tools_module.NotesStore
        except Exception as exc:
            logger.warning("Tool source reload failed; keeping previous runtime tools: %s", exc, exc_info=True)
            return

        self._tool_source_signature = latest
        self._evict_all_agents()
        logger.info("Reloaded runtime tool sources and cleared agent cache.")

    def _post_response_hook(self, **_: Any) -> None:
        self._reload_tool_sources_if_needed()

    def _close_agent(self, agent: BaseAgent) -> None:
        """Release provider resources for an evicted agent, loop-safely.

        Codex agents own a runtime MCP bridge that must be torn down or it
        leaks. ``agent.close()`` bridges to async and would raise inside a
        running event loop, so when one is running we fire-and-forget
        ``aclose()`` on it; otherwise we close synchronously. Best-effort: a
        failure here must never break a model switch or memory reset.
        """
        aclose = getattr(agent, "aclose", None)
        if aclose is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        try:
            if loop is not None:
                loop.create_task(aclose())
            else:
                agent.close()
        except Exception as exc:
            logger.debug("Ignoring error while closing evicted agent: %s", exc)

    def _evict_agents(self, agents: Iterable[BaseAgent]) -> None:
        for agent in agents:
            self._close_agent(agent)

    def _evict_all_agents(self) -> None:
        agents = list(self._agent_cache.values())
        self._agent_cache.clear()
        self._evict_agents(agents)

    def _init_agent_config(self) -> None:
        base_kwargs = {
            "name": self.agent_name,
            "system_prompt": self.system_prompt,
            "provider": self.provider,
            "model_name": self.model_name,
            "temperature": float(os.getenv("AGENT_TEMPERATURE", "0.5")),
            "timeout": int(os.getenv("AGENT_TIMEOUT", "300")),
            "tool_timeout": int(os.getenv("AGENT_TOOL_TIMEOUT", "300")),
            "max_retries": int(os.getenv("AGENT_MAX_RETRIES", "3")),
            "verbose": os.getenv("AGENT_VERBOSE", "false").lower() == "true",
        }

        supported = set(inspect.signature(AgentConfig).parameters.keys())
        self._base_kwargs = {k: v for k, v in base_kwargs.items() if k in supported}
        self._apply_provider_overrides()

    def _apply_provider_overrides(self) -> None:
        """Set or clear provider-specific client config.

        Codex runs best with native thread memory (``memory_mode="codex_thread"``):
        only the latest message is sent per turn and the MCP tool bridge stays
        warm, so latency stays flat. The session→thread map is persisted per
        profile so sessions survive runtime restarts. Local providers use the
        Chat Completions API SDK base URL configured in ``LOCAL_API_BASE``.
        """
        provider = self.provider.strip().lower()
        if "client_config_override" not in self._base_kwargs and provider not in {"codex", "local"}:
            return
        if provider == "codex":
            override: Dict[str, Any] = {"memory_mode": self._codex_memory_mode}
            if self._codex_memory_mode == "codex_thread" and self._codex_thread_map_path is not None:
                override["thread_map_path"] = str(self._codex_thread_map_path)
                # "developer" layers the system prompt over Codex's harness, "base"
                # replaces it. agentify >=0.6.3 reapplies it each turn so it survives
                # Codex compaction.
                override["instructions_mode"] = self._codex_instructions_mode
            self._base_kwargs["client_config_override"] = override
        elif provider == "local":
            override = {
                "base_url": os.getenv("LOCAL_API_BASE", "http://localhost:1234/v1"),
            }
            api_key = os.getenv("LOCAL_API_KEY")
            if api_key:
                override["api_key"] = api_key
            self._base_kwargs["client_config_override"] = override
        else:
            self._base_kwargs.pop("client_config_override", None)

    @property
    def codex_thread_memory_active(self) -> bool:
        """True when the active provider is Codex using native thread memory."""
        return self.provider.strip().lower() == "codex" and self._codex_memory_mode == "codex_thread"

    def set_model(self, model_name: str, provider: str | None = None) -> None:
        if provider:
            self.provider = provider
            if "provider" in self._base_kwargs:
                self._base_kwargs["provider"] = provider
        self.model_name = model_name
        if "model_name" in self._base_kwargs:
            self._base_kwargs["model_name"] = model_name
        self._apply_provider_overrides()
        self._evict_all_agents()

    def _refresh_system_prompt_if_needed(self) -> None:
        if not self._prompt_reloader:
            return
        try:
            latest_prompt = self._prompt_reloader()
        except Exception as exc:
            logger.warning("Unable to refresh system prompt dynamically: %s", exc)
            return
        if latest_prompt == self.system_prompt:
            return
        self.system_prompt = latest_prompt
        if "system_prompt" in self._base_kwargs:
            self._base_kwargs["system_prompt"] = latest_prompt
        self._evict_all_agents()

    def get_agent(self, user_id: str, session_id: str, stream: bool) -> BaseAgent:
        self._reload_tool_sources_if_needed()
        self._refresh_system_prompt_if_needed()
        cache_key = (user_id, session_id, stream)
        if cache_key in self._agent_cache:
            return self._agent_cache[cache_key]

        cfg = AgentConfig(**self._base_kwargs, stream=stream)
        tools = build_tools(
            notes_store=self._notes_store,
            automation_store=self._automation_store,
            task_plan_store=self._task_plan_store,
            mcp_registry=self._mcp_registry,
            permission_store=self._permission_store,
            audit_store=self._audit_store,
            agent_settings_store=self._agent_settings,
            default_user_id=user_id,
            default_session_id=session_id,
            sandbox_dir=self._sandbox_dir,
            workspace_dir=self._workspace_dir,
            skills_dir=self._skills_dir,
            memory_service=self._memory,
            agent_name=self.agent_name,
            agent_provider=str(self._base_kwargs.get("provider", self.provider)),
            agent_model_name=str(self._base_kwargs.get("model_name", self.model_name)),
            tool_timeout=int(self._base_kwargs.get("tool_timeout", 300)),
        )
        agent = BaseAgent(config=cfg, memory=self._memory, tools=tools, post_hooks=[self._post_response_hook])
        self._agent_cache[cache_key] = agent
        return agent
        
    def clear_session_cache(self, user_id: str, session_id: str) -> None:
        keys_to_del = [k for k in self._agent_cache if k[0] == user_id and k[1] == session_id]
        evicted = [self._agent_cache.pop(k) for k in keys_to_del if k in self._agent_cache]
        self._evict_agents(evicted)

    def register_session_scoped_tools(self, agent: BaseAgent, user_id: str, session_id: str, get_memory_address_fn: Any) -> None:
        if self.mode != "agentify" or not self._subagent_enabled:
            return
        if not self._base_kwargs:
            return

        from .permission_runtime import wrap_tool_with_permission

        subagent_cfg = AgentConfig(**self._base_kwargs, stream=False)
        parent_addr = get_memory_address_fn(user_id=user_id, session_id=session_id)
        _debug_tool_names = list(agent._tools.keys())
        logging.getLogger(__name__).warning("DEBUG SUBAGENT: agent._tools count=%d names=%s", len(_debug_tool_names), _debug_tool_names)
        spawn_tool = SpawnAgentTool(
            base_config=subagent_cfg,
            memory_service=self._memory,
            parent_addr=parent_addr,
            tools=list(agent._tools.values()),
        )
        wrapped_permission = wrap_tool_with_permission(
            tool=spawn_tool,
            scope="subagent_spawn",
            permission_store=self._permission_store,
            audit_store=self._audit_store,
        )
        guarded = wrap_subagent_with_policy(
            tool=wrapped_permission,
            max_calls_per_request=self._subagent_max_calls_per_request,
            max_instruction_chars=self._subagent_max_instruction_chars,
        )
        agent.register_tool(guarded)
