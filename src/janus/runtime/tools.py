from __future__ import annotations

import ast
import json
import os
import platform
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Set

from agentify import MemoryAddress, MemoryService, tool
from agentify.core.config import ImageConfig
from agentify.core.multimodal import encode_image_to_base64
from agentify.core.tool import Tool
from agentify.extensions.tools import ShellSafeTool
from agentify.llm.client import LLMClientFactory
from janus import paths as janus_paths
from .automations import AutomationStore, normalize_iso_utc
from .agent_settings import AgentSettingsStore
from .audit import AuditStore
from .mcp_registry import MCPRegistry
from .model_defaults import DEFAULT_AGENT_MODEL, DEFAULT_AGENT_PROVIDER
from .permissions import PermissionStore
from .soul import parse_skill_frontmatter
from .task_plans import TaskPlanStore
from .tool_catalog import build_registered_tools, tool_catalog_summary


GENERATED_TOOLS_BEGIN = "    # BEGIN GENERATED TOOLS"
GENERATED_TOOLS_END = "    # END GENERATED TOOLS"
GENERATED_CATALOG_BEGIN = "    # BEGIN GENERATED TOOL REGISTRATIONS"
GENERATED_CATALOG_END = "    # END GENERATED TOOL REGISTRATIONS"
PROTECTED_TOOL_NAMES = {"tool_author_create_tool", "tool_author_remove_tool"}
ALLOWED_TOOL_SCOPES = {
    "system_info",
    "notes_read",
    "notes_write",
    "automations_manage",
    "planning_manage",
    "workspace_read",
    "filesystem_read",
    "filesystem_list",
    "filesystem_write",
    "script_execute",
    "http_api",
    "mcp_proxy",
    "integration_manage",
    "agent_config",
    "shell_command",
}


class NotesStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()

    def create_note(self, user_id: str, title: str, body: str) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notes (user_id, title, body) VALUES (?, ?, ?)",
                (user_id, title, body),
            )
            conn.commit()
            rowid = cur.lastrowid
            if rowid is None:
                raise ValueError("Failed to retrieve lastrowid after INSERT")
            return int(rowid)

    def list_notes(self, user_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, body, created_at, updated_at
                FROM notes
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user_id, max(1, min(limit, 100))),
            ).fetchall()
        return [dict(row) for row in rows]


def build_tools(
    *,
    notes_store: NotesStore,
    automation_store: AutomationStore,
    task_plan_store: TaskPlanStore,
    mcp_registry: MCPRegistry,
    permission_store: PermissionStore,
    audit_store: AuditStore,
    default_user_id: str,
    default_session_id: str = "default_session",
    sandbox_dir: Path,
    workspace_dir: Path,
    skills_dir: Path,
    memory_service: MemoryService | None = None,
    agent_name: str = "DesktopAssistant",
    agent_provider: str = DEFAULT_AGENT_PROVIDER,
    agent_model_name: str = DEFAULT_AGENT_MODEL,
    agent_settings_store: AgentSettingsStore | None = None,
    tool_timeout: int = 300,
):
    sandbox_root = sandbox_dir.resolve()
    workspace_root = workspace_dir.resolve()
    skills_root = skills_dir.resolve()
    integrations_root = janus_paths.integrations_dir().resolve()
    integrations_root.mkdir(parents=True, exist_ok=True)

    def _normalize_connector_id(raw: str) -> str:
        value = re.sub(r"[^a-zA-Z0-9_.-]+", "-", raw.strip().lower())
        value = value.strip("-._")
        return value[:64]

    def _resolve_sandbox_path(raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser()
        resolved = candidate.resolve() if candidate.is_absolute() else (sandbox_root / candidate).resolve()
        if os.path.commonpath([str(sandbox_root), str(resolved)]) != str(sandbox_root):
            raise ValueError(f"Path outside sandbox: {raw_path}")
        return resolved

    def _effective_setting(key: str, default: str) -> str:
        env_value = os.getenv(key)
        if env_value is not None:
            return env_value
        if agent_settings_store is None:
            return default
        stored = agent_settings_store.get(key, default)
        if stored is None:
            return default
        return str(stored)

    def _resolve_workspace_path(raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser()
        resolved = candidate.resolve() if candidate.is_absolute() else (workspace_root / candidate).resolve()
        if os.path.commonpath([str(workspace_root), str(resolved)]) != str(workspace_root):
            raise ValueError(f"Path outside workspace: {raw_path}")
        return resolved

    image_suffixes = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}

    def _is_image_path(path: Path) -> bool:
        return path.is_file() and path.suffix.lower() in image_suffixes

    def _resolve_skill_path(skill_name: str) -> Path:
        candidate = Path(skill_name).name
        resolved = (skills_root / candidate).resolve()
        if os.path.commonpath([str(skills_root), str(resolved)]) != str(skills_root):
            raise ValueError(f"Skill outside skills dir: {skill_name}")
        return resolved

    def _normalize_skill_key(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", value.strip().lower())

    def _resolve_skill_read_target(skill_name: str) -> tuple[Path | None, List[str], bool]:
        query = skill_name.strip()
        if not query:
            return None, [], False

        files = [p for p in sorted(skills_root.glob("*.md"), key=lambda p: p.name.lower()) if p.is_file()]
        if not files:
            return None, [], False

        q_name = Path(query).name
        q_stem = Path(q_name).stem
        q_norm = _normalize_skill_key(q_stem)

        matches: List[Path] = []

        for path in files:
            if path.name.lower() == q_name.lower() or path.stem.lower() == q_stem.lower():
                matches.append(path)

        if not matches:
            for path in files:
                if _normalize_skill_key(path.stem) == q_norm:
                    matches.append(path)

        if not matches:
            for path in files:
                try:
                    raw = path.read_text(encoding="utf-8", errors="replace").strip()
                    meta, _body = parse_skill_frontmatter(raw)
                    skill_title = str(meta.get("name", "")).strip()
                    if skill_title and _normalize_skill_key(skill_title) == q_norm:
                        matches.append(path)
                except Exception:
                    continue

        candidates = [p.name for p in files]
        if not matches:
            return None, candidates, False

        unique = sorted({p.resolve() for p in matches}, key=lambda p: p.name.lower())
        if len(unique) > 1:
            return None, [p.name for p in unique], True
        return unique[0], candidates, False

    prompt_layers: Dict[str, Dict[str, str]] = {
        "system": {
            "path": str(Path(_effective_setting(
                "AGENT_SYSTEM_PROMPT_PATH",
                str(workspace_root / "docs" / "personal_assistant_mvp" / "SYSTEM_PROMPT.md"),
            )).expanduser().resolve()),
            "file": "SYSTEM_PROMPT.md",
            "responsibility": "Operational rules: tools, execution bias, verification, security, permissions, skills/MCP loading.",
            "do_not_store": "Personality, conversational tone, user preferences, temporary task state.",
        },
        "identity": {
            "path": str(Path(_effective_setting(
                "AGENT_IDENTITY_PATH",
                str(workspace_root / "docs" / "personal_assistant_mvp" / "IDENTITY.md"),
            )).expanduser().resolve()),
            "file": "IDENTITY.md",
            "responsibility": "Agent nature: mission, long-term objectives, hierarchy, non-negotiable principles.",
            "do_not_store": "Tool procedures, response style, user-specific preferences, transient memory.",
        },
        "soul": {
            "path": str(Path(_effective_setting(
                "AGENT_SOUL_PATH",
                str(workspace_root / "docs" / "personal_assistant_mvp" / "SOUL.md"),
            )).expanduser().resolve()),
            "file": "SOUL.md",
            "responsibility": "Personality and interaction character: directness, ambiguity handling, error behavior, conversational friction.",
            "do_not_store": "Technical tool rules, identity/mission, user facts, integration configs.",
        },
        "user": {
            "path": str(Path(_effective_setting(
                "AGENT_USER_PROMPT_PATH",
                str(workspace_root / "docs" / "personal_assistant_mvp" / "USER.md"),
            )).expanduser().resolve()),
            "file": "USER.md",
            "responsibility": "Stable user preferences that change behavior: language, CLI style, automation preferences, preferred integrations.",
            "do_not_store": "Biographical noise, temporary task state, secrets, one-off conversation details.",
        },
        "tools": {
            "path": str(Path(_effective_setting(
                "AGENT_TOOLS_PROMPT_PATH",
                str(workspace_root / "docs" / "personal_assistant_mvp" / "TOOLS.md"),
            )).expanduser().resolve()),
            "file": "TOOLS.md",
            "responsibility": "Compact guidance for choosing tool families; not tool availability.",
            "do_not_store": "Mission, personality, user profile, detailed task workflows.",
        },
        "memory": {
            "path": str(Path(_effective_setting(
                "AGENT_MEMORY_PROMPT_PATH",
                str(workspace_root / "docs" / "personal_assistant_mvp" / "MEMORY.md"),
            )).expanduser().resolve()),
            "file": "MEMORY.md",
            "responsibility": "Rules for what to remember, ignore, follow up, or convert into skills/notes/automations.",
            "do_not_store": "Tool catalogs, personality, transient current task state, secrets.",
        },
    }

    def _resolve_prompt_layer(layer: str) -> tuple[str, Path, Dict[str, str]]:
        key = layer.strip().lower()
        if key not in prompt_layers:
            raise ValueError("Invalid prompt layer. Use system, identity, soul, user, tools, or memory.")
        meta = prompt_layers[key]
        path = Path(meta["path"]).resolve()
        if os.path.commonpath([str(workspace_root), str(path)]) != str(workspace_root):
            raise ValueError(f"Prompt layer path outside workspace: {path}")
        return key, path, meta

    def _build_detailed_skill_body(title: str, description: str, raw_instructions: str) -> str:
        cleaned = raw_instructions.strip()
        return (
            f"# Skill: {title}\n\n"
            f"## Objetivo\n\n"
            f"{description}\n\n"
            "## Cuando usar\n\n"
            "- Cuando el usuario pida esta capacidad de forma explicita o implícita.\n"
            "- Cuando una tarea dependa de este flujo para completarse bien.\n\n"
            "## Herramientas y recursos\n\n"
            "- Enumera herramientas concretas del runtime que deben usarse.\n"
            "- Incluye conectores MCP, tools locales y/o APIs necesarias.\n"
            "- Indica credenciales o variables requeridas sin exponer secretos.\n\n"
            "## Flujo paso a paso\n\n"
            "1. Confirmar objetivo y criterio de exito.\n"
            "2. Validar precondiciones (permisos, conectividad, archivos, credenciales).\n"
            "3. Ejecutar herramientas en orden con verificaciones intermedias.\n"
            "4. Validar resultado final con una prueba real.\n"
            "5. Entregar salida breve para CLI con estado y evidencia.\n\n"
            "## Validacion y criterios de exito\n\n"
            "- Definir que prueba confirma que el flujo funciono.\n"
            "- No declarar exito sin evidencia de tool output.\n"
            "- Si falla, reportar fase exacta y accion correctiva.\n\n"
            "## Manejo de errores\n\n"
            "- permission_required: pedir aprobacion y reintentar.\n"
            "- dependencia ausente: instalar por flujo controlado.\n"
            "- credencial ausente: pedir solo el dato minimo.\n"
            "- timeout/conector caido: reintento acotado y diagnostico corto.\n\n"
            "## Formato de salida\n\n"
            "- Texto plano y breve (CLI).\n"
            "- Incluir estado, accion ejecutada, resultado clave y siguiente paso util.\n"
            "- No usar markdown decorativo ni respuestas extensas.\n\n"
            "## Instrucciones especificas de esta skill\n\n"
            f"{cleaned or '- Agrega aqui instrucciones detalladas y concretas para esta skill.'}\n"
        ).strip()

    def _build_skill_document(skill_file_name: str, content: str) -> tuple[str, Dict[str, str], List[str]]:
        raw = content.strip()
        meta, body = parse_skill_frontmatter(raw)
        inferred_name = Path(skill_file_name).stem.replace("_", " ").replace("-", " ").strip().title()
        name = meta.get("name", "").strip() or inferred_name
        description = meta.get("description", "").strip()
        if not description:
            description = body.splitlines()[0].strip() if body else "User-defined skill instructions."

        merged_body = body or raw
        required_sections = {
            "## objetivo",
            "## cuando usar",
            "## herramientas",
            "## flujo paso a paso",
            "## validacion",
            "## manejo de errores",
            "## formato de salida",
        }
        body_norm = merged_body.lower()
        present = [section for section in required_sections if section in body_norm]
        is_detailed = len(present) >= 5
        if not is_detailed:
            merged_body = _build_detailed_skill_body(name, description, merged_body)

        skill_doc = (
            "---\n"
            f"name: {name}\n"
            f"description: {description}\n"
            "---\n\n"
            f"{merged_body.strip()}"
        ).strip()
        return skill_doc, {"name": name, "description": description}, present

    @tool
    def system_info_tool() -> Dict[str, Any]:
        """Return a Linux system snapshot (OS, kernel, Python, CPU count, host, UTC timestamp)."""
        return {
            "platform": platform.platform(),
            "os": platform.system(),
            "os_release": platform.release(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "hostname": platform.node(),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }

    @tool
    def tool_catalog_tool() -> Dict[str, Any]:
        """List runtime tools in registration order with permission scopes and categories."""
        return {
            "ok": True,
            "tools": tool_catalog_summary(),
            "authoring_guidance": (
                "For task-specific procedures, create a skill with skill_write_tool. "
                "For external services, register an MCP connector. "
                "For product Python tools, edit src/janus/runtime/tools.py and register exactly one ToolRegistration "
                "in src/janus/runtime/tool_catalog.py. Compile and test before restarting/reloading the runtime."
            ),
        }

    def _find_marker_line(lines: list[str], marker: str) -> int:
        for idx, line in enumerate(lines):
            if line.rstrip("\r\n") == marker:
                return idx
        return -1

    def _replace_generated_block(text: str, begin: str, end: str, body: str) -> str:
        lines = text.splitlines(keepends=True)
        start = _find_marker_line(lines, begin)
        stop = _find_marker_line(lines, end)
        if start < 0 or stop < 0 or stop < start:
            raise ValueError(f"Generated block markers not found: {begin} / {end}")
        replacement_lines = [f"{begin}\n"]
        if body.strip():
            replacement_lines.extend(f"{line}\n" for line in body.rstrip().splitlines())
        replacement_lines.append(f"{end}\n")
        return "".join(lines[:start] + replacement_lines + lines[stop + 1:])

    def _generated_block_body(text: str, begin: str, end: str) -> str:
        lines = text.splitlines(keepends=False)
        start = _find_marker_line(lines, begin)
        stop = _find_marker_line(lines, end)
        if start < 0 or stop < 0 or stop < start:
            raise ValueError(f"Generated block markers not found: {begin} / {end}")
        return "\n".join(lines[start + 1:stop]).strip("\n")

    def _tool_marker(tool_name: str) -> tuple[str, str]:
        return f"    # BEGIN GENERATED TOOL: {tool_name}", f"    # END GENERATED TOOL: {tool_name}"

    def _catalog_marker(tool_name: str) -> tuple[str, str]:
        return f"    # BEGIN GENERATED TOOL REGISTRATION: {tool_name}", f"    # END GENERATED TOOL REGISTRATION: {tool_name}"

    def _validate_tool_name(name: str) -> str:
        cleaned = name.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]*_tool", cleaned):
            raise ValueError("Tool name must be snake_case, start with a letter, and end with '_tool'.")
        if cleaned in PROTECTED_TOOL_NAMES:
            raise ValueError(f"Tool '{cleaned}' is protected and cannot be generated or removed.")
        return cleaned

    def _parse_tool_parameters(parameters_json: str) -> list[dict[str, Any]]:
        try:
            raw = json.loads(parameters_json or "[]")
        except Exception as exc:
            raise ValueError(f"Invalid parameters_json: {exc}") from exc
        if not isinstance(raw, list):
            raise ValueError("parameters_json must be a JSON array.")

        allowed_types = {"str", "int", "float", "bool", "dict", "list"}
        params: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("Each parameter must be a JSON object.")
            param_name = str(item.get("name", "")).strip()
            if not re.fullmatch(r"[a-z][a-z0-9_]*", param_name):
                raise ValueError(f"Invalid parameter name: {param_name}")
            if param_name in seen:
                raise ValueError(f"Duplicate parameter name: {param_name}")
            param_type = str(item.get("type", "str")).strip()
            if param_type not in allowed_types:
                raise ValueError(f"Invalid type for {param_name}. Use one of {sorted(allowed_types)}.")
            required = bool(item.get("required", True))
            default = item.get("default")
            if not required and "default" not in item:
                defaults = {"str": "", "int": 0, "float": 0.0, "bool": False, "dict": {}, "list": []}
                default = defaults[param_type]
            params.append({"name": param_name, "type": param_type, "required": required, "default": default})
            seen.add(param_name)
        return params

    def _render_tool_function(tool_name: str, description: str, params: list[dict[str, Any]], implementation_code: str) -> str:
        desc = description.strip().replace('"""', "'''")
        if not desc:
            raise ValueError("description cannot be empty.")
        body = textwrap.dedent(implementation_code or "").strip()
        if not body:
            raise ValueError("implementation_code cannot be empty.")
        try:
            ast.parse(body)
        except SyntaxError as exc:
            raise ValueError(f"implementation_code is not valid Python: {exc}") from exc

        signature_parts: list[str] = []
        for param in params:
            part = f"{param['name']}: {param['type']}"
            if not param["required"]:
                part += f" = {repr(param['default'])}"
            signature_parts.append(part)

        indented_body = textwrap.indent(body, "        ")
        begin, end = _tool_marker(tool_name)
        return (
            f"{begin}\n"
            f"    @tool\n"
            f"    def {tool_name}({', '.join(signature_parts)}) -> Dict[str, Any]:\n"
            f"        \"\"\"{desc}\"\"\"\n"
            f"{indented_body}\n"
            f"{end}"
        )

    def _render_catalog_registration(tool_name: str, scope: str, category: str) -> str:
        begin, end = _catalog_marker(tool_name)
        safe_category = re.sub(r"[^a-zA-Z0-9_.-]+", "_", category.strip() or "generated")[:64]
        return (
            f"{begin}\n"
            f"    ToolRegistration({tool_name!r}, {scope!r}, {safe_category!r}),\n"
            f"{end}"
        )

    def _upsert_marked_entry(block_body: str, begin: str, end: str, entry: str, *, overwrite: bool) -> str:
        start = block_body.find(begin)
        stop = block_body.find(end)
        if start >= 0 and stop >= start:
            if not overwrite:
                raise ValueError("Generated tool already exists. Use overwrite=true to replace it.")
            return block_body[:start] + entry + block_body[stop + len(end):]
        if start >= 0 or stop >= 0:
            raise ValueError("Generated tool markers are inconsistent.")
        return (block_body.rstrip() + "\n\n" + entry).strip() if block_body.strip() else entry

    def _remove_marked_entry(block_body: str, begin: str, end: str) -> tuple[str, bool]:
        start = block_body.find(begin)
        stop = block_body.find(end)
        if start < 0 and stop < 0:
            return block_body, False
        if start < 0 or stop < start:
            raise ValueError("Generated tool markers are inconsistent.")
        removed = (block_body[:start] + block_body[stop + len(end):]).strip()
        return removed, True

    def _compile_tool_sources(tools_path: Path, catalog_path: Path) -> None:
        py_compile.compile(str(tools_path), doraise=True)
        py_compile.compile(str(catalog_path), doraise=True)

    @tool
    def tool_author_create_tool(
        name: str,
        description: str,
        parameters_json: str,
        implementation_code: str,
        scope: str,
        category: str = "generated",
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        """Create or replace a product runtime tool in tools.py and register it in the official catalog."""
        tools_path = Path(__file__).resolve()
        catalog_path = tools_path.parent / "tool_catalog.py"
        old_tools = tools_path.read_text(encoding="utf-8")
        old_catalog = catalog_path.read_text(encoding="utf-8")
        try:
            tool_name = _validate_tool_name(name)
            scope_name = scope.strip()
            if scope_name not in ALLOWED_TOOL_SCOPES:
                return {"ok": False, "error": f"Invalid scope '{scope}'.", "allowed_scopes": sorted(ALLOWED_TOOL_SCOPES)}
            params = _parse_tool_parameters(parameters_json)
            tool_entry = _render_tool_function(tool_name, description, params, implementation_code)
            catalog_entry = _render_catalog_registration(tool_name, scope_name, category)

            tool_begin, tool_end = _tool_marker(tool_name)
            tools_body = _generated_block_body(old_tools, GENERATED_TOOLS_BEGIN, GENERATED_TOOLS_END)
            tools_body = _upsert_marked_entry(tools_body, tool_begin, tool_end, tool_entry, overwrite=overwrite)
            new_tools = _replace_generated_block(old_tools, GENERATED_TOOLS_BEGIN, GENERATED_TOOLS_END, tools_body)

            catalog_begin, catalog_end = _catalog_marker(tool_name)
            catalog_body = _generated_block_body(old_catalog, GENERATED_CATALOG_BEGIN, GENERATED_CATALOG_END)
            catalog_body = _upsert_marked_entry(catalog_body, catalog_begin, catalog_end, catalog_entry, overwrite=overwrite)
            new_catalog = _replace_generated_block(old_catalog, GENERATED_CATALOG_BEGIN, GENERATED_CATALOG_END, catalog_body)

            tools_path.write_text(new_tools, encoding="utf-8")
            catalog_path.write_text(new_catalog, encoding="utf-8")
            _compile_tool_sources(tools_path, catalog_path)
        except Exception as exc:
            tools_path.write_text(old_tools, encoding="utf-8")
            catalog_path.write_text(old_catalog, encoding="utf-8")
            return {"ok": False, "error": str(exc), "rolled_back": True}

        audit_store.record(
            event_type="tool_author_create",
            correlation_id=None,
            user_id=default_user_id,
            payload={"tool_name": tool_name, "scope": scope_name, "category": category, "overwrite": overwrite},
            result={"ok": True},
        )
        return {
            "ok": True,
            "tool_name": tool_name,
            "scope": scope_name,
            "category": category or "generated",
            "overwrite": overwrite,
            "available": "next_request_after_post_hook_reload",
        }

    @tool
    def tool_author_remove_tool(name: str, confirmation_phrase: str = "") -> Dict[str, Any]:
        """Remove a generated product runtime tool from tools.py and the official catalog."""
        tools_path = Path(__file__).resolve()
        catalog_path = tools_path.parent / "tool_catalog.py"
        old_tools = tools_path.read_text(encoding="utf-8")
        old_catalog = catalog_path.read_text(encoding="utf-8")
        try:
            tool_name = _validate_tool_name(name)
            if confirmation_phrase.strip() != f"REMOVE {tool_name}":
                return {"ok": False, "error": f"Use confirmation_phrase='REMOVE {tool_name}' to remove this generated tool."}

            tool_begin, tool_end = _tool_marker(tool_name)
            tools_body = _generated_block_body(old_tools, GENERATED_TOOLS_BEGIN, GENERATED_TOOLS_END)
            tools_body, removed_tool = _remove_marked_entry(tools_body, tool_begin, tool_end)

            catalog_begin, catalog_end = _catalog_marker(tool_name)
            catalog_body = _generated_block_body(old_catalog, GENERATED_CATALOG_BEGIN, GENERATED_CATALOG_END)
            catalog_body, removed_catalog = _remove_marked_entry(catalog_body, catalog_begin, catalog_end)

            if not removed_tool and not removed_catalog:
                return {"ok": False, "error": f"Generated tool '{tool_name}' not found. Core tools cannot be removed by this tool."}
            if removed_tool != removed_catalog:
                raise ValueError("Generated tool and catalog registration are inconsistent; refusing partial removal.")

            tools_path.write_text(_replace_generated_block(old_tools, GENERATED_TOOLS_BEGIN, GENERATED_TOOLS_END, tools_body), encoding="utf-8")
            catalog_path.write_text(_replace_generated_block(old_catalog, GENERATED_CATALOG_BEGIN, GENERATED_CATALOG_END, catalog_body), encoding="utf-8")
            _compile_tool_sources(tools_path, catalog_path)
        except Exception as exc:
            tools_path.write_text(old_tools, encoding="utf-8")
            catalog_path.write_text(old_catalog, encoding="utf-8")
            return {"ok": False, "error": str(exc), "rolled_back": True}

        audit_store.record(
            event_type="tool_author_remove",
            correlation_id=None,
            user_id=default_user_id,
            payload={"tool_name": tool_name},
            result={"ok": True},
        )
        return {"ok": True, "tool_name": tool_name, "removed": True, "available": "next_request_after_post_hook_reload"}

    # BEGIN GENERATED TOOLS
# BEGIN GENERATED TOOL: text_sentiment_tool
    @tool
    def text_sentiment_tool(text: str, language: str = 'auto') -> Dict[str, Any]:
        """Analizar el sentimiento de un texto usando lexicón de palabras positivas/negativas en español e inglés. Devuelve polaridad (-1 a 1), clasificación (positivo/negativo/neutral), intensidad, subjetividad y palabras clave emocionales detectadas."""
        # Lexicons for sentiment analysis (Spanish and English)
        POS_ES = {"bueno","excelente","genial","maravilloso","fantástico","increíble","perfecto","feliz","alegre","contento","hermoso","magnífico","estupendo","brillante","extraordinario","impresionante","espectacular","sublime","notable","sobresaliente","optimista","positivo","beneficioso","favorable","agradable","encantador","divertido","emocionante","fascinante","grandioso","mejor","éxito","triunfo","amor","paz","alegría","risa","celebrar","disfrutar","sonreír","esperanza","bondad","generoso","amable","inteligente","sabio","valiente","fuerte","bonito","guay","chulo","precioso","encanta","gusta","apasiona","interesante","útil","cómodo","rápido","fácil","seguro","salud","ganar","mejorar","avanzar","crecer","lograr","conseguir","prosperar","florecer","apoyar","ayudar","contribuir","beneficiar","construir","crear","innovar","resolver"}
        NEG_ES = {"malo","pésimo","terrible","horrible","horroroso","espantoso","decepcionante","triste","deprimente","aburrido","feo","asqueroso","repugnante","atroz","detestable","despreciable","nefasto","funesto","lamentable","negativo","perjudicial","desfavorable","desagradable","molesto","frustrante","cansado","agotador","difícil","complicado","catastrófico","desastroso","fracaso","derrota","odio","ira","rabia","miedo","temor","ansiedad","preocupación","enojo","resentimiento","envidia","celos","tristeza","pena","dolor","sufrimiento","angustia","desesperación","miseria","pobre","enfermo","enfermedad","peligro","amenaza","riesgo","daño","perder","fallar","fracasar","empeorar","destruir","arruinar","dañar","herir","lastimar","ofender","insultar","criticar","odiar","detestar","aborrecer","despreciar","temer","asustar","preocupar","molestar","fastidiar","enfadar","enojar","irritar","harto","lamento","queja","penoso"}
        POS_EN = {"good","excellent","great","wonderful","fantastic","incredible","perfect","happy","joyful","glad","beautiful","magnificent","splendid","brilliant","outstanding","extraordinary","impressive","spectacular","sublime","remarkable","superb","amazing","awesome","lovely","delightful","fun","exciting","fascinating","better","best","success","victory","love","peace","joy","laughter","celebrate","enjoy","smile","hope","kindness","generous","kind","caring","smart","intelligent","wise","brave","strong","well","nice","pretty","cool","helpful","useful","effective","efficient","fast","easy","safe","healthy","win","improve","advance","grow","achieve","succeed","thrive","flourish","support","help","contribute","benefit","build","create","innovate","solve","progress","profit","gain"}
        NEG_EN = {"bad","terrible","horrible","awful","dreadful","disappointing","sad","depressing","boring","ugly","disgusting","repulsive","atrocious","despicable","contemptible","disastrous","catastrophic","regrettable","negative","harmful","unfavorable","unpleasant","annoying","frustrating","tiring","exhausting","difficult","hard","complicated","painful","failure","defeat","loss","hate","anger","rage","fury","fear","dread","anxiety","worry","resentment","envy","jealousy","sadness","grief","pain","suffering","anguish","despair","misery","poor","sick","ill","disease","death","danger","threat","risk","damage","hurt","harm","lose","fail","worsen","destroy","ruin","injure","offend","insult","criticize","blame","condemn","punish","detest","loathe","despise","scared","afraid","upset","angry","furious","irritated","annoyed","tired","exhausted","broken","worst","ugly","stupid","nasty","mean","cruel","violent","selfish","greedy","lazy","afraid","terrible","awful","hideous"}

        def _detect_language(txt: str) -> str:
            es_stops = {"el","la","los","las","de","del","en","con","por","para","que","es","un","una","se","no","lo","como","más","su","le","y","a","al","este","esta","pero","sin","qué","todo","entre","era","son","han","fue","muy","desde","está","estar","sido","tiene","sea","cuando","donde","solo","vez","así","después","cada","quien","otro","tres","ello","ellos","ellas","nuestro","cual","ese","esa","esos","esas","aquel","aquella","esto","eso","esa","también","había","ser","dos","años","menos"}
            en_stops = {"the","a","an","is","are","was","were","be","been","being","have","has","had","do","does","did","will","would","could","should","may","might","shall","can","to","of","in","for","on","with","at","by","from","as","into","through","during","before","after","above","below","between","out","off","over","under","again","then","once","here","there","when","where","why","how","all","each","every","both","few","more","most","other","some","such","no","nor","not","only","own","same","so","than","too","very","just","because","but","and","or","if","while","although","though","unless","until","what","which","who","whom","this","that","these","those","it","its","he","she","they","them","their","my","your","his","her","our","us","you","i","me","we"}
            words = txt.lower().split()
            es_count = sum(1 for w in words if w in es_stops)
            en_count = sum(1 for w in words if w in en_stops)
            has_accents = bool(sum(1 for c in txt.lower() if c in "ñáéíóúü"))
            return "es" if es_count > en_count or (has_accents and es_count >= en_count) else "en"

        lang = language.strip().lower() if language and language.strip() else "auto"
        if lang not in ("es", "en", "auto"):
            return {"ok": False, "error": f"Idioma no soportado: '{lang}'. Usa 'es', 'en' o 'auto'."}
        if not text or not text.strip():
            return {"ok": False, "error": "El texto no puede estar vacío."}

        if lang == "auto":
            lang = _detect_language(text)

        pos_set = POS_ES if lang == "es" else POS_EN
        neg_set = NEG_ES if lang == "es" else NEG_EN

        words = text.lower().split()
        found_pos = [w for w in words if w in pos_set]
        found_neg = [w for w in words if w in neg_set]

        # Check bigrams
        bigrams_list = [" ".join(words[i:i+2]) for i in range(len(words)-1)]
        found_pos += [bg for bg in bigrams_list if bg in pos_set]
        found_neg += [bg for bg in bigrams_list if bg in neg_set]

        total_words = len(words)
        pos_count = len(found_pos)
        neg_count = len(found_neg)

        max_possible = max(pos_count + neg_count, 1)
        polarity = (pos_count - neg_count) / max_possible
        subjectivity = min((pos_count + neg_count) / max(total_words, 1) * 5, 1.0)

        if polarity > 0.15:
            classification = "positivo"
        elif polarity < -0.15:
            classification = "negativo"
        else:
            classification = "neutral"

        if abs(polarity) > 0.5:
            intensity = "fuerte"
        elif abs(polarity) > 0.15:
            intensity = "moderado"
        else:
            intensity = "suave"

        return {
            "ok": True,
            "text_length": len(text),
            "total_words": total_words,
            "language": lang,
            "polarity": round(polarity, 4),
            "subjectivity": round(subjectivity, 4),
            "classification": classification,
            "intensity": intensity,
            "positive_words": sorted(set(found_pos))[:25],
            "negative_words": sorted(set(found_neg))[:25],
            "positive_count": pos_count,
            "negative_count": neg_count,
        }
    # END GENERATED TOOL: text_sentiment_tool
    # END GENERATED TOOLS

    @tool
    def notes_create_tool(title: str, body: str) -> Dict[str, Any]:
        """Create a persistent note for the current user and return note_id/title."""
        note_id = notes_store.create_note(default_user_id, title=title, body=body)
        return {"ok": True, "note_id": note_id, "title": title}

    @tool
    def notes_list_tool(limit: int = 20) -> Dict[str, Any]:
        """List recent notes for the current user. Use for recall/search tasks."""
        notes = notes_store.list_notes(default_user_id, limit=limit)
        return {"ok": True, "count": len(notes), "notes": notes}

    @tool
    def scheduled_intent_create_tool(
        title: str,
        instruction: str,
        trigger_at_iso_utc: str = "",
        target_session_id: str = "",
        delivery_mode: str = "notify_and_inbox",
        execution_mode: str = "agent_instruction",
        recurrence_type: str = "none",
        interval_minutes: int = 0,
        trigger_in_minutes: int = 0,
        trigger_in_hours: int = 0,
        trigger_in_days: int = 0,
        approved_scopes_json: str = "[]",
    ) -> Dict[str, Any]:
        """Create a scheduled intent.

        You can schedule with an absolute UTC datetime (`trigger_at_iso_utc`) or a
        relative delay (`trigger_in_minutes`/`trigger_in_hours`/`trigger_in_days`).
        If both are provided, absolute datetime wins.

        IMPORTANT: To allow autonomous background execution, provide required scopes
        in `approved_scopes_json` (for example '["http_api", "filesystem_write"]').
        """
        if delivery_mode not in {"notify", "inbox", "notify_and_inbox", "live_or_inbox", "silent"}:
            return {"ok": False, "error": "Invalid delivery_mode."}
        if execution_mode not in {"agent_instruction", "notify_only"}:
            return {"ok": False, "error": "Invalid execution_mode."}
        if recurrence_type not in {"none", "daily", "weekly", "interval_minutes"}:
            return {"ok": False, "error": "Invalid recurrence_type."}
        if recurrence_type == "interval_minutes" and int(interval_minutes) < 1:
            return {"ok": False, "error": "interval_minutes must be >= 1 for interval recurrence."}
        try:
            due = ""
            if trigger_at_iso_utc.strip():
                due = normalize_iso_utc(trigger_at_iso_utc)
            else:
                total_minutes = int(trigger_in_minutes or 0) + (int(trigger_in_hours or 0) * 60) + (int(trigger_in_days or 0) * 1440)
                if total_minutes <= 0:
                    return {
                        "ok": False,
                        "error": "Provide trigger_at_iso_utc or a positive relative delay (trigger_in_minutes/hours/days).",
                    }
                due = (datetime.now(timezone.utc) + timedelta(minutes=total_minutes)).isoformat()
            scopes_raw = json.loads(approved_scopes_json or "[]")
            scopes = [str(item).strip() for item in scopes_raw if str(item).strip()] if isinstance(scopes_raw, list) else []
        except Exception as exc:
            return {"ok": False, "error": f"Invalid input: {exc}"}
        intent_id = automation_store.create_scheduled_intent(
            user_id=default_user_id,
            title=title,
            instruction=instruction,
            trigger_at=due,
            target_session_id=target_session_id.strip() or "global",
            delivery_mode=delivery_mode,
            execution_mode=execution_mode,
            recurrence_type=recurrence_type,
            interval_minutes=int(interval_minutes),
            approved_scopes=scopes,
        )
        return {"ok": True, "scheduled_intent_id": intent_id, "trigger_at": due}

    @tool
    def scheduled_intent_list_tool(status: str = "active", limit: int = 50) -> Dict[str, Any]:
        """List generic scheduled intents by status: active, completed, cancelled, or all."""
        if status not in {"active", "completed", "cancelled", "all"}:
            return {"ok": False, "error": "Invalid status."}
        items = automation_store.list_scheduled_intents(user_id=default_user_id, status=status, limit=limit)
        return {"ok": True, "count": len(items), "items": items}

    @tool
    def scheduled_intent_cancel_tool(scheduled_intent_id: int) -> Dict[str, Any]:
        """Cancel a generic scheduled intent by id."""
        cancelled = automation_store.cancel_scheduled_intent(user_id=default_user_id, intent_id=scheduled_intent_id)
        return {"ok": cancelled, "scheduled_intent_id": scheduled_intent_id}

    @tool
    def scheduled_intent_update_tool(
        scheduled_intent_id: int,
        title: str = "",
        instruction: str = "",
        trigger_at_iso_utc: str = "",
        target_session_id: str = "",
        delivery_mode: str = "",
        execution_mode: str = "",
        recurrence_type: str = "",
        interval_minutes: int = -1,
        approved_scopes_json: str = "",
    ) -> Dict[str, Any]:
        """Update an active scheduled intent without cancelling/recreating it. Empty fields keep current values. IMPORTANT: if updating scopes, provide `approved_scopes_json` (e.g. '["http_api", "shell_command"]')."""
        trigger_at = None
        if trigger_at_iso_utc.strip():
            try:
                trigger_at = normalize_iso_utc(trigger_at_iso_utc)
            except Exception as exc:
                return {"ok": False, "error": f"Invalid trigger_at_iso_utc: {exc}"}
        scopes = None
        if approved_scopes_json.strip():
            try:
                raw_scopes = json.loads(approved_scopes_json)
                if not isinstance(raw_scopes, list):
                    return {"ok": False, "error": "approved_scopes_json must be a JSON array."}
                scopes = [str(item).strip() for item in raw_scopes if str(item).strip()]
            except Exception as exc:
                return {"ok": False, "error": f"Invalid approved_scopes_json: {exc}"}
        try:
            updated = automation_store.update_scheduled_intent(
                user_id=default_user_id,
                intent_id=scheduled_intent_id,
                title=title or None,
                instruction=instruction or None,
                trigger_at=trigger_at,
                target_session_id=target_session_id.strip() or None,
                delivery_mode=delivery_mode or None,
                execution_mode=execution_mode or None,
                recurrence_type=recurrence_type or None,
                interval_minutes=interval_minutes if interval_minutes >= 0 else None,
                approved_scopes=scopes,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if updated is None:
            return {"ok": False, "error": "Scheduled intent not found or not active.", "scheduled_intent_id": scheduled_intent_id}
        return {"ok": True, "scheduled_intent": updated}

    @tool
    def scheduled_intent_run_now_tool(scheduled_intent_id: int, request_id: str = "") -> Dict[str, Any]:
        """Queue an immediate ad-hoc/manual run for a scheduled intent without changing its future schedule."""
        run_id = automation_store.enqueue_manual_run(
            user_id=default_user_id,
            intent_id=scheduled_intent_id,
            request_id=request_id.strip() or None,
        )
        if run_id is None:
            return {"ok": False, "error": "Scheduled intent not found.", "scheduled_intent_id": scheduled_intent_id}
        run = automation_store.get_scheduled_run(run_id=run_id)
        if not run:
            return {"ok": False, "error": "Scheduled run was not created.", "scheduled_intent_id": scheduled_intent_id}
        if not automation_store.has_internal_event_for_run(run_id=run_id):
            automation_store.enqueue_internal_event(
                user_id=default_user_id,
                session_id=str(run.get("target_session_id") or "global"),
                event_type="cron",
                source="manual_run",
                priority=30,
                payload={
                    "scheduled_intent_id": scheduled_intent_id,
                    "run_id": run_id,
                    "title": str(run.get("title", "Scheduled automation")),
                    "instruction": str(run.get("instruction", "")),
                    "scheduled_for": str(run.get("scheduled_for", "")),
                    "execution_session_id": str(run.get("execution_session_id", "")),
                    "target_session_id": str(run.get("target_session_id") or "global"),
                    "delivery_mode": str(run.get("delivery_mode") or "notify_and_inbox"),
                    "execution_mode": str(run.get("execution_mode") or "agent_instruction"),
                    "approved_scopes": run.get("approved_scopes") or [],
                    "run_reason": "manual",
                },
                concurrency_key=str(run.get("concurrency_key") or run.get("target_session_id") or "global"),
            )
        return {"ok": True, "scheduled_intent_id": scheduled_intent_id, "scheduled_run_id": run_id, "run_reason": "manual"}

    @tool
    def scheduled_runs_list_tool(status: str = "all", limit: int = 50) -> Dict[str, Any]:
        """List scheduled automation runs by status: queued, running, succeeded, failed, suppressed, or all."""
        if status not in {"queued", "running", "succeeded", "failed", "cancelled", "blocked", "timed_out", "suppressed", "all"}:
            return {"ok": False, "error": "Invalid status."}
        items = automation_store.list_scheduled_runs(user_id=default_user_id, status=status, limit=limit)
        return {"ok": True, "count": len(items), "items": items}

    @tool
    def conversation_events_list_tool(session_id: str = "", status: str = "pending", limit: int = 20) -> Dict[str, Any]:
        """List proactive conversation events visible to the user."""
        if status not in {"pending", "seen", "all"}:
            return {"ok": False, "error": "Invalid status."}
        items = automation_store.list_conversation_events(user_id=default_user_id, session_id=session_id.strip() or default_session_id, status=status, limit=limit)
        return {"ok": True, "count": len(items), "items": items}

    @tool
    def conversation_event_mark_seen_tool(event_id: int) -> Dict[str, Any]:
        """Mark a proactive conversation event as seen."""
        ok = automation_store.mark_conversation_event_seen(user_id=default_user_id, event_id=event_id)
        return {"ok": ok, "event_id": event_id}

    @tool
    def task_plan_create_tool(goal: str, steps_json: str = "[]") -> Dict[str, Any]:
        """Create a persistent execution plan with ordered steps for current user."""
        steps: List[str] = []
        if steps_json.strip():
            try:
                raw_steps = json.loads(steps_json)
                if not isinstance(raw_steps, list):
                    return {"ok": False, "error": "steps_json must be a JSON array of strings."}
                steps = [str(item).strip() for item in raw_steps if str(item).strip()]
            except Exception as exc:
                return {"ok": False, "error": f"Invalid steps_json: {exc}"}

        created = task_plan_store.create_plan(user_id=default_user_id, goal=goal.strip(), steps=steps)
        return {"ok": True, "plan": created}

    @tool
    def task_plan_list_tool(status: str = "active", limit: int = 20) -> Dict[str, Any]:
        """List task plans by status: active, closed, or all."""
        status_norm = status.strip().lower() or "active"
        if status_norm not in {"active", "closed", "all"}:
            return {"ok": False, "error": "Invalid status. Use active, closed, or all."}
        plans = task_plan_store.list_plans(user_id=default_user_id, status=status_norm, limit=limit)
        return {"ok": True, "count": len(plans), "plans": plans}

    @tool
    def task_plan_update_step_tool(
        plan_id: int,
        step_index: int,
        step_status: str,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Update a step state (pending/in_progress/completed/cancelled) for a task plan."""
        step_status_norm = step_status.strip().lower()
        try:
            plan = task_plan_store.update_step(
                user_id=default_user_id,
                plan_id=int(plan_id),
                step_index=int(step_index),
                status=step_status_norm,
                notes=notes,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if plan is None:
            return {"ok": False, "error": "Plan or step not found."}
        return {"ok": True, "plan": plan}

    @tool
    def task_plan_close_tool(plan_id: int, outcome: str = "") -> Dict[str, Any]:
        """Close a task plan with optional outcome summary."""
        plan = task_plan_store.close_plan(user_id=default_user_id, plan_id=int(plan_id), outcome=outcome)
        if plan is None:
            return {"ok": False, "error": "Plan not found."}
        return {"ok": True, "plan": plan}

    @tool
    def memory_list_sessions_tool(limit: int = 100, offset: int = 0) -> Dict[str, Any]:
        """List stored session ids for current user."""
        if memory_service is None:
            return {"ok": False, "error": "Memory service unavailable in current runtime."}
        cap = max(1, min(int(limit), 200))
        start = max(0, int(offset))
        items = memory_service.list_conversations(limit=cap, offset=start)
        sessions = [
            {
                "user_id": item.user_id,
                "session_id": item.conversation_id,
                "agent_id": item.agent_id,
            }
            for item in items
            if item.user_id == default_user_id
        ]
        return {"ok": True, "count": len(sessions), "sessions": sessions}

    @tool
    def memory_delete_session_tool(session_id: str) -> Dict[str, Any]:
        """Delete all stored messages for the given session id of current user."""
        if memory_service is None:
            return {"ok": False, "error": "Memory service unavailable in current runtime."}
        session = session_id.strip()
        if not session:
            return {"ok": False, "error": "session_id is required."}
        if session == default_session_id:
            return {"ok": False, "error": f"Cannot delete the active session '{session}' from within the session itself to avoid memory corruption."}

        addr = MemoryAddress(user_id=default_user_id, conversation_id=session, agent_id=agent_name)
        memory_service.delete_history(addr)
        audit_store.record(
            event_type="memory_history_deleted_by_tool",
            correlation_id=None,
            user_id=default_user_id,
            payload={"session_id": session},
            result={"status": "ok"},
        )
        return {"ok": True, "session_id": session, "status": "deleted"}

    @tool
    def workspace_overview_tool(relative_path: str = ".", max_entries: int = 200) -> Dict[str, Any]:
        """Summarize workspace structure and key files for project-aware planning."""
        try:
            root = _resolve_workspace_path(relative_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if not root.exists() or not root.is_dir():
            return {"ok": False, "error": f"Workspace path '{relative_path}' is not a directory."}

        cap = max(10, min(int(max_entries), 1000))
        ignored_dirs: Set[str] = {".git", ".venv", "node_modules", "__pycache__"}
        files: List[Dict[str, Any]] = []
        dirs: List[str] = []

        for path in root.rglob("*"):
            rel = path.relative_to(root)
            if any(part in ignored_dirs for part in rel.parts):
                continue
            if path.is_dir():
                dirs.append(str(rel))
            else:
                try:
                    size = int(path.stat().st_size)
                except OSError:
                    size = -1
                files.append(
                    {
                        "path": str(rel),
                        "size": size,
                        "suffix": path.suffix.lower(),
                    }
                )
            if len(files) + len(dirs) >= cap:
                break

        top_entries = sorted(
            [p.name + ("/" if p.is_dir() else "") for p in root.iterdir() if p.name not in ignored_dirs]
        )[:100]

        return {
            "ok": True,
            "workspace_root": str(workspace_root),
            "relative_path": str(root.relative_to(workspace_root)),
            "top_entries": top_entries,
            "directories_sample": sorted(dirs)[:200],
            "files_sample": files[:200],
            "truncated": (len(files) + len(dirs)) >= cap,
        }

    @tool
    def image_find_tool(relative_path: str = ".", recursive: bool = True, limit: int = 50) -> Dict[str, Any]:
        """Find image files inside the workspace so they can be inspected with image_analyze_tool."""
        try:
            root = _resolve_workspace_path(relative_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if not root.exists():
            return {"ok": False, "error": f"Path does not exist: {relative_path}"}

        cap = max(1, min(int(limit), 200))
        candidates: List[Path]
        if root.is_file():
            candidates = [root] if _is_image_path(root) else []
        elif root.is_dir():
            iterator = root.rglob("*") if recursive else root.iterdir()
            candidates = [p for p in iterator if _is_image_path(p)]
        else:
            candidates = []

        images: List[Dict[str, Any]] = []
        for path in sorted(candidates, key=lambda p: str(p.relative_to(workspace_root)).lower())[:cap]:
            try:
                stat = path.stat()
                size = int(stat.st_size)
                modified_at = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
            except OSError:
                size = -1
                modified_at = None
            images.append(
                {
                    "path": str(path.relative_to(workspace_root)),
                    "name": path.name,
                    "suffix": path.suffix.lower(),
                    "size_bytes": size,
                    "modified_at": modified_at,
                }
            )

        return {
            "ok": True,
            "root": str(root.relative_to(workspace_root)) if root != workspace_root else ".",
            "recursive": recursive,
            "count": len(images),
            "images": images,
            "truncated": len(candidates) > cap,
        }

    @tool
    def image_analyze_tool(
        image_path: str,
        prompt: str = "Describe this image and identify what type of image it is.",
        detail: str = "auto",
    ) -> Dict[str, Any]:
        """Analyze a workspace image with a vision-capable model and return a text description."""
        try:
            path = _resolve_workspace_path(image_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if not _is_image_path(path):
            return {
                "ok": False,
                "error": "Path is not a supported image file.",
                "supported_suffixes": sorted(image_suffixes),
            }

        try:
            size = int(path.stat().st_size)
        except OSError as exc:
            return {"ok": False, "error": f"Unable to stat image: {exc}"}

        max_bytes = int(_effective_setting("AGENT_VISION_MAX_IMAGE_BYTES", str(20 * 1024 * 1024)))
        if size > max_bytes:
            return {
                "ok": False,
                "error": f"Image is too large ({size} bytes). Limit is {max_bytes} bytes.",
            }

        # Prefer a dedicated vision model when configured (AGENT_VISION_PROVIDER/
        # AGENT_VISION_MODEL); otherwise fall back to the chat provider/model.
        provider = _effective_setting("AGENT_VISION_PROVIDER", "").strip().lower() or agent_provider.strip().lower()
        model = _effective_setting("AGENT_VISION_MODEL", "").strip() or agent_model_name.strip()
        if not provider or not model:
            return {
                "ok": False,
                "error": "Assistant provider/model is not configured for image analysis.",
                "provider": provider,
                "model": model,
            }
        detail_norm = detail.strip().lower() if detail else "auto"
        if detail_norm not in {"low", "high", "auto"}:
            return {"ok": False, "error": "detail must be low, high, or auto."}

        try:
            b64_image = encode_image_to_base64(
                str(path),
                ImageConfig(
                    max_side_px=int(_effective_setting("AGENT_VISION_MAX_SIDE_PX", "1024")),
                    quality=int(_effective_setting("AGENT_VISION_JPEG_QUALITY", "90")),
                    detail=detail_norm,
                ),
            )
            messages = [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{b64_image}",
                                "detail": detail_norm,
                            },
                        },
                        {"type": "text", "text": prompt.strip() or "Describe this image."},
                    ],
                }
            ]

            def _run_vision_call(call_provider: str, call_model: str) -> str:
                client: Any = LLMClientFactory(default_timeout=tool_timeout).create_client(
                    provider=call_provider,
                    timeout=tool_timeout,
                )
                response = client.chat.completions.create(
                    model=call_model,
                    messages=messages,
                    temperature=0.2,
                )
                return response.choices[0].message.content if response.choices else ""

            used_provider = provider
            used_model = model
            try:
                content = _run_vision_call(provider, model)
                used_fallback = False
                initial_error = None
            except Exception as first_exc:
                initial_error = str(first_exc)
                fallback_provider = _effective_setting("AGENT_VISION_FALLBACK_PROVIDER", "").strip().lower()
                fallback_model = _effective_setting("AGENT_VISION_FALLBACK_MODEL", "").strip()
                if fallback_provider and fallback_model and (fallback_provider != provider or fallback_model != model):
                    content = _run_vision_call(fallback_provider, fallback_model)
                    used_provider = fallback_provider
                    used_model = fallback_model
                    used_fallback = True
                else:
                    return {
                        "ok": False,
                        "error": initial_error,
                        "provider": provider,
                        "model": model,
                        "path": str(path.relative_to(workspace_root)),
                        "needs_vision_default": True,
                        "vision_default_hint": {
                            "message": "Current assistant model/provider appears to not support image analysis. Ask user for default vision provider/model and persist it with agent_config_set_tool.",
                            "set_keys": ["AGENT_VISION_FALLBACK_PROVIDER", "AGENT_VISION_FALLBACK_MODEL"],
                        },
                    }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "provider": provider,
                "model": model,
                "path": str(path.relative_to(workspace_root)),
            }

        audit_store.record(
            event_type="image_analyzed",
            correlation_id=None,
            user_id=default_user_id,
            payload={"path": str(path.relative_to(workspace_root)), "provider": provider, "model": model},
            result={"ok": True, "size_bytes": size},
        )
        return {
            "ok": True,
            "path": str(path.relative_to(workspace_root)),
            "provider": used_provider,
            "model": used_model,
            "size_bytes": size,
            "used_fallback": used_fallback,
            "description": content,
        }

    @tool
    def skill_list_tool() -> Dict[str, Any]:
        """List available skill markdown files from configured skills directory."""
        if not skills_root.exists() or not skills_root.is_dir():
            return {"ok": True, "count": 0, "skills": []}

        skills: List[Dict[str, Any]] = []
        for path in sorted(skills_root.glob("*.md"), key=lambda p: p.name.lower()):
            if not path.is_file():
                continue
            preview = ""
            name = path.stem
            description = ""
            try:
                raw = path.read_text(encoding="utf-8").strip()
                meta, body = parse_skill_frontmatter(raw)
                name = meta.get("name", "").strip() or path.stem
                description = meta.get("description", "").strip()
                preview = body.splitlines()[0] if body else ""
            except Exception:
                preview = ""
            skills.append(
                {
                    "file": path.name,
                    "name": name,
                    "description": description or preview,
                    "preview": preview,
                }
            )

        return {"ok": True, "count": len(skills), "skills": skills}

    @tool
    def skill_read_tool(skill_name: str, max_chars: int = 6000) -> Dict[str, Any]:
        """Read one skill markdown file on demand to reduce prompt token usage."""
        path, candidates, ambiguous = _resolve_skill_read_target(skill_name)
        if path is None:
            if ambiguous:
                return {
                    "ok": False,
                    "error": f"Skill '{skill_name}' is ambiguous.",
                    "candidates": candidates,
                }
            return {
                "ok": False,
                "error": f"Skill '{skill_name}' not found.",
                "candidates": candidates,
            }

        cap = max(500, min(int(max_chars), 30000))
        content = path.read_text(encoding="utf-8", errors="replace")
        return {
            "ok": True,
            "skill_name": path.name,
            "content": content[:cap],
            "truncated": len(content) > cap,
        }

    @tool
    def skill_write_tool(skill_name: str, content: str, overwrite: bool = False) -> Dict[str, Any]:
        """Create or update a skill file with YAML frontmatter and detailed workflow structure."""
        safe_name = Path(skill_name).name
        if not safe_name.lower().endswith(".md"):
            safe_name = f"{safe_name}.md"
        try:
            path = _resolve_skill_path(safe_name)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if path.exists() and not overwrite:
            return {"ok": False, "error": "Skill file already exists. Use overwrite=true to replace."}

        raw, parsed_meta, present_sections = _build_skill_document(safe_name, content)

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw, encoding="utf-8")
        return {
            "ok": True,
            "skill_name": path.name,
            "bytes": len(raw.encode("utf-8")),
            "overwrite": overwrite,
            "registered": {
                "name": parsed_meta.get("name", "").strip() or Path(safe_name).stem,
                "description": parsed_meta.get("description", "").strip(),
            },
            "detailed_sections_detected": len(present_sections),
        }

    @tool
    def skill_remove_tool(skill_name: str) -> Dict[str, Any]:
        """Delete a skill markdown file from the skills directory."""
        safe_name = Path(skill_name).name
        if not safe_name.lower().endswith(".md"):
            safe_name = f"{safe_name}.md"
        try:
            path = _resolve_skill_path(safe_name)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if not path.exists() or not path.is_file():
            return {"ok": False, "error": f"Skill '{safe_name}' not found."}

        path.unlink()
        return {"ok": True, "skill_name": safe_name}

    @tool
    def prompt_layer_list_tool() -> Dict[str, Any]:
        """List editable prompt layers and explain what belongs in each layer."""
        layers = []
        for key, meta in prompt_layers.items():
            path = Path(meta["path"])
            layers.append(
                {
                    "layer": key,
                    "file": meta["file"],
                    "path": str(path.relative_to(workspace_root)) if path.is_relative_to(workspace_root) else str(path),
                    "exists": path.exists(),
                    "responsibility": meta["responsibility"],
                    "do_not_store": meta["do_not_store"],
                }
            )
        return {
            "ok": True,
            "precedence": ["system", "identity", "soul", "user", "skills_index", "mcp_index", "task_context"],
            "layers": layers,
            "guidance": "Use prompt_layer_write_tool for prompt layers; use skill_write_tool for task-specific procedural skills.",
        }

    @tool
    def prompt_layer_read_tool(layer: str, max_chars: int = 12000) -> Dict[str, Any]:
        """Read one prompt layer file (system, identity, soul, or user)."""
        try:
            key, path, meta = _resolve_prompt_layer(layer)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not path.exists() or not path.is_file():
            return {"ok": False, "layer": key, "error": f"Prompt layer file not found: {meta['file']}"}
        cap = max(1000, min(int(max_chars), 50000))
        content = path.read_text(encoding="utf-8", errors="replace")
        return {
            "ok": True,
            "layer": key,
            "file": meta["file"],
            "responsibility": meta["responsibility"],
            "content": content[:cap],
            "truncated": len(content) > cap,
        }

    @tool
    def prompt_layer_write_tool(layer: str, content: str, overwrite: bool = False) -> Dict[str, Any]:
        """Create or replace one prompt layer. Use only for system/identity/soul/user, not skills."""
        try:
            key, path, meta = _resolve_prompt_layer(layer)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if path.exists() and not overwrite:
            return {
                "ok": False,
                "layer": key,
                "error": "Prompt layer already exists. Read it first and pass overwrite=true to replace deliberately.",
            }
        text = content.strip()
        if not text:
            return {"ok": False, "layer": key, "error": "content cannot be empty."}
        expected_title = f"# {meta['file'].removesuffix('.md')}"
        if not text.startswith("# "):
            text = f"{expected_title}\n\n{text}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.strip() + "\n", encoding="utf-8")
        return {
            "ok": True,
            "layer": key,
            "file": meta["file"],
            "bytes": len((text.strip() + "\n").encode("utf-8")),
            "applies": "Prompt is rebuilt on the next agent request; current in-flight model context cannot be rewritten mid-response.",
        }

    def _mcp_auth_blocker(connector_id: str) -> Dict[str, Any] | None:
        """Fail fast (instead of hanging until timeout) when a connector still
        needs credentials/authentication/config according to the catalog."""
        try:
            from . import mcp_catalog

            state = mcp_catalog.connector_state(connector_id, mcp_registry)
        except Exception:
            return None
        if state["state"] == "needs_credentials":
            return {
                "ok": False,
                "connector_id": connector_id,
                "error": (
                    f"Connector '{connector_id}' is missing required env vars: "
                    f"{', '.join(state['missing_env'])}. Ask the user to set them in the "
                    "Janus .env (or run 'janus onboard') before retrying."
                ),
            }
        if state["state"] == "needs_auth":
            return {
                "ok": False,
                "connector_id": connector_id,
                "error": (
                    f"Connector '{connector_id}' has not completed its authentication flow yet "
                    "(would hang waiting for authorization). Tell the user to run "
                    f"'janus mcp info {connector_id}' and follow the one-time auth steps."
                ),
            }
        if state["state"] == "needs_config":
            return {
                "ok": False,
                "connector_id": connector_id,
                "error": f"Connector '{connector_id}' has no real URL configured yet.",
            }
        return None

    @tool
    def mcp_proxy_tool(connector_id: str, action: str, payload: str = "") -> Dict[str, Any]:
        """Invoke an enabled MCP connector by id (connector_id, action, optional payload string)."""
        blocker = _mcp_auth_blocker(connector_id)
        if blocker is not None:
            return blocker
        return mcp_registry.invoke(
            connector_id=connector_id,
            action=action,
            payload=payload,
            sandbox_dir=sandbox_dir,
        )

    @tool
    def mcp_connectors_list_tool() -> Dict[str, Any]:
        """List MCP connectors and current enablement status."""
        connectors = mcp_registry.list_connectors()
        return {"ok": True, "count": len(connectors), "connectors": connectors}

    @tool
    def mcp_catalog_tool(connector_id: str = "") -> Dict[str, Any]:
        """Knowledge base of known MCP connectors with lifecycle states.

        Without arguments: every catalog/registered connector with its state
        (ready/disabled/needs_credentials/needs_auth/needs_install/available).
        With connector_id: full setup recipe — required env vars (names only),
        auth type and one-time setup steps to relay to the user, the exact
        auth command, the default connector config to pass to
        mcp_connector_upsert_tool, and the install package. Use this FIRST
        when the user asks to set up, fix or remove an MCP integration.
        """
        from . import mcp_catalog

        if not connector_id.strip():
            states = mcp_catalog.all_connector_states(mcp_registry)
            return {
                "ok": True,
                "connectors": [
                    {k: s[k] for k in (
                        "connector_id", "name", "category", "state", "recommended",
                        "registered", "enabled", "installed", "missing_env", "auth_type",
                    )}
                    for s in states
                ],
                "hint": "Call again with connector_id for the full setup recipe.",
            }

        cid = connector_id.strip()
        spec = mcp_catalog.CATALOG.get(cid)
        state = mcp_catalog.connector_state(cid, mcp_registry)
        if not spec and not state["registered"]:
            return {"ok": False, "error": f"'{cid}' is not in the catalog nor registered."}
        result: Dict[str, Any] = {"ok": True, "state": state}
        if spec:
            auth = dict(spec.get("auth", {}))
            result["recipe"] = {
                "description": mcp_catalog.catalog_description(cid),
                "install": spec.get("install"),
                "default_config": mcp_catalog.build_default_config(cid),
                "env_vars": spec.get("env", []),
                "auth_type": auth.get("type", "none"),
                "auth_setup_steps": auth.get("setup_steps_en", []),
                "auth_setup_command": auth.get("setup_command", ""),
                "auth_artifact_path": auth.get("check_path", ""),
                "auth_notes": auth.get("notes_en", ""),
                "troubleshooting": auth.get("troubleshoot_en", ""),
                "workflow": (
                    "1) relay auth_setup_steps to the user; when they give you the values, "
                    "save them with mcp_connector_set_credentials_tool (never echo them back); "
                    "2) mcp_install_tool if install is set and not installed; "
                    "3) mcp_connector_upsert_tool with default_config; "
                    "4) interactive OAuth (auth_setup_command) must be run by the USER in a "
                    "terminal — never run it yourself; suggest 'janus mcp setup " + cid + "'; "
                    "5) mcp_connector_enable_tool + mcp_connector_test_tool once nothing is pending."
                ),
            }
        return result

    @tool
    def mcp_install_tool(
        connector_id: str,
        manager: str,
        package: str,
        timeout_seconds: int = 300,
        upgrade: bool = False,
    ) -> Dict[str, Any]:
        """Install MCP dependencies in an isolated integration directory (no global install)."""
        normalized_id = _normalize_connector_id(connector_id)
        if not normalized_id:
            return {"ok": False, "error": "Invalid connector_id."}

        manager_norm = manager.strip().lower()
        if manager_norm not in {"npm", "pip"}:
            return {"ok": False, "error": "manager must be 'npm' or 'pip'."}

        target_dir = (integrations_root / normalized_id).resolve()
        if os.path.commonpath([str(integrations_root), str(target_dir)]) != str(integrations_root):
            return {"ok": False, "error": "Resolved integration path is outside managed directory."}
        target_dir.mkdir(parents=True, exist_ok=True)

        timeout = max(30, min(int(timeout_seconds), 1800))
        if manager_norm == "npm":
            command = ["npm", "install", "--prefix", str(target_dir)]
            if upgrade:
                command.append("--force")
            command.append(package)
        else:
            venv_dir = target_dir / ".venv"
            if not venv_dir.exists():
                try:
                    subprocess.run(
                        [sys.executable, "-m", "venv", str(venv_dir)],
                        capture_output=True,
                        text=True,
                        timeout=180,
                        check=True,
                    )
                except subprocess.CalledProcessError as exc:
                    return {
                        "ok": False,
                        "error": "Failed to create venv for pip installation.",
                        "stderr": (exc.stderr or "")[:4000],
                    }
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}

            pip_bin = venv_dir / "bin" / "pip"
            command = [str(pip_bin), "install"]
            if upgrade:
                command.append("--upgrade")
            command.append(package)

        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": f"Install command timed out after {timeout} seconds.",
                "connector_id": normalized_id,
                "command": command,
            }
        except FileNotFoundError:
            return {
                "ok": False,
                "error": f"Installer command not found for manager '{manager_norm}'.",
                "connector_id": normalized_id,
                "command": command,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "connector_id": normalized_id,
                "command": command,
            }

        return {
            "ok": proc.returncode == 0,
            "connector_id": normalized_id,
            "manager": manager_norm,
            "package": package,
            "integration_dir": str(target_dir.relative_to(workspace_root)),
            "command": command,
            "return_code": int(proc.returncode),
            "stdout": (proc.stdout or "")[:8000],
            "stderr": (proc.stderr or "")[:8000],
            "stdout_truncated": len(proc.stdout or "") > 8000,
            "stderr_truncated": len(proc.stderr or "") > 8000,
        }

    @tool
    def mcp_connector_upsert_tool(
        connector_id: str,
        kind: str,
        description: str,
        config_json: str = "",
        enable: bool = False,
    ) -> Dict[str, Any]:
        """Create or update an MCP connector definition (stdio or sse)."""
        config: Dict[str, Any] = {}
        if config_json.strip():
            try:
                raw = json.loads(config_json)
                if not isinstance(raw, dict):
                    return {"ok": False, "error": "config_json must be a JSON object."}
                config = raw
            except Exception as exc:
                return {"ok": False, "error": f"Invalid config_json: {exc}"}

        try:
            connector = mcp_registry.upsert(
                connector_id=connector_id,
                kind=kind,
                description=description,
                config=config,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if enable:
            try:
                connector = mcp_registry.enable(connector_id)
            except KeyError:
                return {"ok": False, "error": "Connector not found after upsert."}
        return {"ok": True, "connector": connector}

    @tool
    def mcp_connector_enable_tool(connector_id: str) -> Dict[str, Any]:
        """Enable an MCP connector by id."""
        try:
            connector = mcp_registry.enable(connector_id)
        except KeyError:
            return {"ok": False, "error": "Connector not found."}
        return {"ok": True, "connector": connector}

    @tool
    def mcp_connector_disable_tool(connector_id: str) -> Dict[str, Any]:
        """Disable an MCP connector by id."""
        try:
            connector = mcp_registry.disable(connector_id)
        except KeyError:
            return {"ok": False, "error": "Connector not found."}
        return {"ok": True, "connector": connector}

    @tool
    def mcp_connector_test_tool(connector_id: str, action: str = "tools/list", payload: str = "") -> Dict[str, Any]:
        """Probe MCP connector reachability and action execution without requiring enabled state."""
        blocker = _mcp_auth_blocker(connector_id)
        if blocker is not None:
            return blocker
        try:
            result = mcp_registry.probe(
                connector_id=connector_id,
                action=action,
                payload=payload,
                sandbox_dir=sandbox_dir,
            )
        except KeyError:
            return {"ok": False, "error": "Connector not found."}
        return result

    @tool
    def mcp_connector_remove_tool(connector_id: str) -> Dict[str, Any]:
        """Remove an MCP connector definition by id."""
        try:
            connector = mcp_registry.remove(connector_id)
        except KeyError:
            return {"ok": False, "error": "Connector not found."}
        return {"ok": True, "connector": connector}

    @tool
    def mcp_connector_set_credentials_tool(connector_id: str, values_json: str) -> Dict[str, Any]:
        """Save the credentials a user gives you for a catalog MCP into the Janus .env.

        Use this when an MCP is unconfigured and the user hands you the values
        (API key, username, CalDAV password, etc.). ``values_json`` is a JSON object
        mapping env-var NAMES — exactly as declared in the catalog for this connector
        (see mcp_catalog_tool → env_vars) — to their values. Only declared names are
        accepted; anything else is rejected. Values are written to the profile .env
        (chmod 600) and applied to the live runtime, so the connector works without a
        restart. The values are NEVER echoed back: the result lists only the names set
        and the connector's new state. This does NOT cover interactive OAuth
        (browser/device-code, e.g. Gmail): if the new state is 'needs_auth', tell the
        user to run 'janus mcp setup <id>' on their terminal.
        """
        from . import mcp_catalog

        cid = _normalize_connector_id(connector_id)
        spec = mcp_catalog.CATALOG.get(cid)
        if not spec:
            return {"ok": False, "error": f"'{connector_id}' is not a known catalog connector."}
        declared = {item["name"]: item for item in spec.get("env", [])}
        if not declared:
            return {"ok": False, "error": f"Connector '{cid}' declares no credential env vars."}

        try:
            raw = json.loads(values_json)
        except Exception as exc:
            return {"ok": False, "error": f"Invalid values_json: {exc}"}
        if not isinstance(raw, dict) or not raw:
            return {"ok": False, "error": "values_json must be a non-empty JSON object {VAR_NAME: value}."}

        updates: Dict[str, str] = {}
        unknown: List[str] = []
        for name, value in raw.items():
            if name not in declared:
                unknown.append(str(name))
                continue
            text = "" if value is None else str(value).strip()
            if text:
                updates[str(name)] = text
        if unknown:
            return {
                "ok": False,
                "error": (
                    f"Unknown env var(s) for '{cid}': {', '.join(unknown)}. "
                    f"Allowed: {', '.join(declared)}."
                ),
            }
        if not updates:
            return {"ok": False, "error": "No usable (non-empty) values provided."}

        # Persist to the profile .env (chmod 600) and reflect into this process so the
        # MCP subprocess — which inherits os.environ — picks it up without a restart.
        janus_paths.update_env_file(janus_paths.env_file(), updates)
        for key, value in updates.items():
            os.environ[key] = value

        state = mcp_catalog.connector_state(cid, mcp_registry)
        return {
            "ok": True,
            "connector_id": cid,
            "set": sorted(updates),  # names only — never the values
            "secret": sorted(n for n in updates if declared[n].get("secret")),
            "still_missing": state.get("missing_env", []),
            "state": state.get("state"),
            "hint": (
                "If not registered yet: mcp_install_tool (when needed) → "
                "mcp_connector_upsert_tool with the catalog default_config → "
                "mcp_connector_enable_tool → mcp_connector_test_tool. If state is "
                f"'needs_auth', interactive OAuth is required: tell the user to run 'janus mcp setup {cid}'."
            ),
        }

    @tool
    def agent_config_get_tool() -> Dict[str, Any]:
        """Read current mutable runtime settings used for self-configuration."""
        keys = [
            "AGENT_PROVIDER",
            "AGENT_MODEL",
            "AGENT_HTTP_ALLOWED_HOSTS",
            "AGENT_HTTP_ALLOW_PRIVATE",
            "AGENT_MEMORY_STORE",
            "AGENT_SYSTEM_PROMPT_PATH",
            "AGENT_IDENTITY_PATH",
            "AGENT_SOUL_PATH",
            "AGENT_USER_PROMPT_PATH",
            "AGENT_VISION_PROVIDER",
            "AGENT_VISION_MODEL",
            "AGENT_VISION_FALLBACK_PROVIDER",
            "AGENT_VISION_FALLBACK_MODEL",
            "AGENT_VOICE_BACKEND",
            "AGENT_WHISPER_MODEL",
        ]
        values: Dict[str, Any] = {}
        for key in keys:
            values[key] = _effective_setting(key, "")
        values["_runtime_current"] = {
            "AGENT_PROVIDER": agent_provider,
            "AGENT_MODEL": agent_model_name,
        }
        values["_source"] = "runtime_current_for_model_provider; otherwise env_overrides_then_agent_settings"
        return {"ok": True, "settings": values}

    @tool
    def agent_config_set_tool(key: str, value_json: str, confirmation_phrase: str = "") -> Dict[str, Any]:
        """Set a mutable runtime setting. High-risk keys require confirmation phrase I_UNDERSTAND."""
        allowed: Dict[str, str] = {
            "AGENT_HTTP_ALLOWED_HOSTS": "str",
            "AGENT_HTTP_ALLOW_PRIVATE": "bool",
            "AGENT_MEMORY_STORE": "enum",
            "AGENT_SYSTEM_PROMPT_PATH": "str",
            "AGENT_IDENTITY_PATH": "str",
            "AGENT_SOUL_PATH": "str",
            "AGENT_USER_PROMPT_PATH": "str",
            "AGENT_VISION_PROVIDER": "str",
            "AGENT_VISION_MODEL": "str",
            "AGENT_VISION_FALLBACK_PROVIDER": "str",
            "AGENT_VISION_FALLBACK_MODEL": "str",
            "AGENT_VOICE_BACKEND": "str",
            "AGENT_WHISPER_MODEL": "str",
        }
        normalized_key = key.strip().upper()
        if normalized_key not in allowed:
            return {
                "ok": False,
                "error": f"Unsupported setting key: {key}",
                "allowed_keys": sorted(allowed.keys()),
            }

        try:
            parsed_value = json.loads(value_json)
        except Exception as exc:
            return {"ok": False, "error": f"Invalid value_json: {exc}"}

        if allowed[normalized_key] == "str" and not isinstance(parsed_value, str):
            return {"ok": False, "error": f"{normalized_key} expects a JSON string."}

        if allowed[normalized_key] == "bool" and not isinstance(parsed_value, bool):
            return {"ok": False, "error": f"{normalized_key} expects a JSON boolean."}

        if allowed[normalized_key] == "enum":
            if not isinstance(parsed_value, str):
                return {"ok": False, "error": f"{normalized_key} expects a JSON string."}
            valid = {"in_memory", "sqlite", "redis", "elasticsearch"}
            if parsed_value.strip().lower() not in valid:
                return {
                    "ok": False,
                    "error": f"Invalid value for {normalized_key}.",
                    "allowed_values": sorted(valid),
                }
            parsed_value = parsed_value.strip().lower()

        high_risk_keys = {
            "AGENT_HTTP_ALLOW_PRIVATE",
            "AGENT_MEMORY_STORE",
            "AGENT_SYSTEM_PROMPT_PATH",
            "AGENT_IDENTITY_PATH",
            "AGENT_SOUL_PATH",
            "AGENT_USER_PROMPT_PATH",
        }
        if normalized_key in high_risk_keys and confirmation_phrase.strip() != "I_UNDERSTAND":
            return {
                "ok": False,
                "error": "High-risk configuration change requires confirmation_phrase='I_UNDERSTAND'.",
            }

        previous_value = _effective_setting(normalized_key, "")
        if agent_settings_store is not None:
            agent_settings_store.set(normalized_key, parsed_value)

        if isinstance(parsed_value, bool):
            os.environ[normalized_key] = "true" if parsed_value else "false"
        else:
            os.environ[normalized_key] = str(parsed_value)

        requires_restart = normalized_key in {
            "AGENT_MEMORY_STORE",
            "AGENT_SYSTEM_PROMPT_PATH",
            "AGENT_IDENTITY_PATH",
            "AGENT_SOUL_PATH",
            "AGENT_USER_PROMPT_PATH",
        }
        return {
            "ok": True,
            "key": normalized_key,
            "previous": previous_value,
            "value": parsed_value,
            "requires_restart": requires_restart,
        }

    @tool
    def create_script_tool(script_path: str, content: str, executable: bool = True) -> Dict[str, Any]:
        """Create or update a script file inside sandbox."""
        try:
            path = _resolve_sandbox_path(script_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        if executable:
            current_mode = path.stat().st_mode
            path.chmod(current_mode | 0o111)
        return {
            "ok": True,
            "script_path": str(path.relative_to(sandbox_root)),
            "bytes": len(content.encode("utf-8")),
            "executable": executable,
        }

    @tool
    def run_script_tool(
        script_path: str,
        interpreter: str = "python3",
        args_json: str = "[]",
        timeout_seconds: int = 300,
    ) -> Dict[str, Any]:
        """Run a script from sandbox with controlled interpreter and timeout."""
        try:
            path = _resolve_sandbox_path(script_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if not path.exists() or not path.is_file():
            return {"ok": False, "error": f"Script '{script_path}' does not exist."}

        interp = interpreter.strip().lower()
        allowed_interpreters = {"python", "python3", "bash", "sh"}
        if interp not in allowed_interpreters:
            return {
                "ok": False,
                "error": f"Interpreter '{interpreter}' is not allowed.",
                "allowed_interpreters": sorted(allowed_interpreters),
            }

        args: List[str] = []
        if args_json.strip():
            try:
                raw_args = json.loads(args_json)
                if not isinstance(raw_args, list):
                    return {"ok": False, "error": "args_json must be a JSON array of strings."}
                args = [str(item) for item in raw_args]
            except Exception as exc:
                return {"ok": False, "error": f"Invalid args_json: {exc}"}

        timeout = max(1, min(int(timeout_seconds), tool_timeout))
        command = [interp, str(path)] + args

        try:
            proc = subprocess.run(
                command,
                cwd=str(sandbox_root),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=os.environ.copy(),
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "script_path": str(path.relative_to(sandbox_root)),
                "interpreter": interp,
                "error": f"Script timed out after {timeout} seconds.",
                "timed_out": True,
            }
        except Exception as exc:
            return {
                "ok": False,
                "script_path": str(path.relative_to(sandbox_root)),
                "interpreter": interp,
                "error": str(exc),
            }

        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        max_output = 20000
        return {
            "ok": proc.returncode == 0,
            "script_path": str(path.relative_to(sandbox_root)),
            "interpreter": interp,
            "args": args,
            "return_code": int(proc.returncode),
            "stdout": stdout[:max_output],
            "stderr": stderr[:max_output],
            "stdout_truncated": len(stdout) > max_output,
            "stderr_truncated": len(stderr) > max_output,
            "timed_out": False,
        }

    @tool
    def http_request_tool(
        url: str,
        method: str = "GET",
        headers_json: str = "{}",
        body: str = "",
        timeout_seconds: int = 300,
    ) -> Dict[str, Any]:
        """Perform an outbound HTTP request for API/internet integrations."""
        audit_store.record(
            event_type="http_request_start",
            correlation_id=None,
            user_id=default_user_id,
            payload={"url": url, "method": method},
            result=None,
        )
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"}:
            return {"ok": False, "error": "Only http/https URLs are allowed."}

        hostname = (parsed.hostname or "").strip().lower()
        if not hostname:
            return {"ok": False, "error": "Invalid URL host."}

        allow_private = _effective_setting("AGENT_HTTP_ALLOW_PRIVATE", "false").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        if not allow_private and hostname in {"localhost", "127.0.0.1", "::1"}:
            return {
                "ok": False,
                "error": "Private/local hosts are blocked. Set AGENT_HTTP_ALLOW_PRIVATE=true to allow.",
            }

        allowed_hosts_raw = _effective_setting("AGENT_HTTP_ALLOWED_HOSTS", "").strip()
        if allowed_hosts_raw:
            allowed_hosts = [h.strip().lower() for h in allowed_hosts_raw.split(",") if h.strip()]
            if not any(hostname == h or hostname.endswith(f".{h}") for h in allowed_hosts):
                return {
                    "ok": False,
                    "error": f"Host '{hostname}' is not in AGENT_HTTP_ALLOWED_HOSTS.",
                }

        method_norm = method.strip().upper()
        if method_norm not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
            return {"ok": False, "error": f"Unsupported HTTP method: {method_norm}"}

        headers: Dict[str, str] = {}
        if headers_json.strip():
            try:
                raw_headers = json.loads(headers_json)
                if not isinstance(raw_headers, dict):
                    return {"ok": False, "error": "headers_json must be a JSON object."}
                headers = {str(k): str(v) for k, v in raw_headers.items()}
            except Exception as exc:
                return {"ok": False, "error": f"Invalid headers_json: {exc}"}

        timeout = max(1, min(int(timeout_seconds), tool_timeout))
        data = body.encode("utf-8") if method_norm in {"POST", "PUT", "PATCH", "DELETE"} and body else None
        req = urllib.request.Request(url=url, data=data, headers=headers, method=method_norm)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                text = raw.decode("utf-8", errors="replace")
                content_type = str(resp.headers.get("Content-Type", "")).lower()
                parsed_json: Any = None
                if "application/json" in content_type:
                    try:
                        parsed_json = json.loads(text)
                    except Exception:
                        parsed_json = None

                result = {
                    "ok": True,
                    "url": url,
                    "method": method_norm,
                    "status_code": int(resp.status),
                    "content_type": content_type,
                    "body_text": text[:20000],
                    "body_json": parsed_json,
                    "truncated": len(text) > 20000,
                }
                audit_store.record(
                    event_type="http_request_complete",
                    correlation_id=None,
                    user_id=default_user_id,
                    payload={"url": url, "method": method_norm},
                    result={"ok": result["ok"], "status_code": result.get("status_code")},
                )
                return result
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            result = {
                "ok": False,
                "url": url,
                "method": method_norm,
                "status_code": int(exc.code),
                "error": detail[:4000],
            }
            audit_store.record(
                event_type="http_request_complete",
                correlation_id=None,
                user_id=default_user_id,
                payload={"url": url, "method": method_norm},
                result={"ok": False, "status_code": result.get("status_code")},
            )
            return result
        except Exception as exc:
            result = {"ok": False, "url": url, "method": method_norm, "error": str(exc)}
            audit_store.record(
                event_type="http_request_complete",
                correlation_id=None,
                user_id=default_user_id,
                payload={"url": url, "method": method_norm},
                result={"ok": False, "error": str(exc)[:200]},
            )
            return result

    @tool
    def sync_directory_tool(source_path: str, destination_path: str, delete_extra: bool = False) -> Dict[str, Any]:
        """Synchronize directory contents from source to destination inside sandbox."""
        try:
            src = _resolve_sandbox_path(source_path)
            dst = _resolve_sandbox_path(destination_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if not src.exists() or not src.is_dir():
            return {"ok": False, "error": f"Source '{source_path}' is not a directory."}

        if os.path.commonpath([str(src), str(dst)]) == str(src):
            return {"ok": False, "error": "Destination cannot be inside source directory."}

        dst.mkdir(parents=True, exist_ok=True)

        copied = 0
        updated = 0
        deleted = 0

        src_entries: set[str] = set()
        for root, dirnames, filenames in os.walk(src):
            root_path = Path(root)
            rel_root = root_path.relative_to(src)
            dst_root = dst / rel_root
            dst_root.mkdir(parents=True, exist_ok=True)
            src_entries.add(str(rel_root))

            for dirname in dirnames:
                rel_dir = str((rel_root / dirname))
                src_entries.add(rel_dir)
                (dst / rel_dir).mkdir(parents=True, exist_ok=True)

            for filename in filenames:
                src_file = root_path / filename
                rel_file = rel_root / filename
                dst_file = dst / rel_file
                src_entries.add(str(rel_file))

                if not dst_file.exists():
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, dst_file)
                    copied += 1
                    continue

                src_stat = src_file.stat()
                dst_stat = dst_file.stat()
                if src_stat.st_size != dst_stat.st_size or int(src_stat.st_mtime) != int(dst_stat.st_mtime):
                    shutil.copy2(src_file, dst_file)
                    updated += 1

        if delete_extra:
            dst_all = sorted(dst.rglob("*"), key=lambda p: len(str(p)), reverse=True)
            for path in dst_all:
                rel = str(path.relative_to(dst))
                if rel in src_entries:
                    continue
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
                deleted += 1

        return {
            "ok": True,
            "source": str(src.relative_to(sandbox_root)),
            "destination": str(dst.relative_to(sandbox_root)),
            "copied": copied,
            "updated": updated,
            "deleted": deleted,
            "delete_extra": delete_extra,
        }

    @tool
    def fs_read_tool(file_path: str, start_line: int = 0, end_line: int = 0) -> Dict[str, Any]:
        """Lee un archivo del sistema. Opcionalmente especifica rango de lineas."""
        try:
            p = Path(file_path).expanduser().resolve()
            if not p.exists():
                return {"ok": False, "error": f"Archivo no encontrado: {file_path}"}
            if not p.is_file():
                return {"ok": False, "error": f"No es un archivo: {file_path}"}
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            total = len(lines)
            if start_line > 0 and end_line > 0:
                start = max(0, start_line - 1)
                end = min(total, end_line)
                lines = lines[start:end]
            elif start_line > 0:
                start = max(0, start_line - 1)
                lines = lines[start:]
            return {
                "ok": True, "file": str(p), "lineas": len(lines), "total_lineas": total,
                "contenido": "\n".join(lines)
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_write_tool(file_path: str, content: str, mode: str = "overwrite", line_number: int = 0, encoding: str = "utf-8") -> Dict[str, Any]:
        """Escribe contenido en un archivo. Modos: overwrite, append, insert, replace."""
        try:
            p = Path(file_path).expanduser().resolve()
            if mode == "overwrite":
                if line_number > 0:
                    # Si se pasa line_number con overwrite, hacer replace de linea
                    if not p.exists():
                        return {"ok": False, "error": f"Archivo no encontrado: {file_path}"}
                    lines = p.read_text(encoding=encoding).splitlines()
                    ln = max(0, min(line_number - 1, len(lines) - 1))
                    new_lines = content.splitlines()
                    lines[ln:ln + 1] = new_lines
                    p.write_text("\n".join(lines), encoding=encoding)
                    return {"ok": True, "file": str(p), "mode": "overwrite+line", "linea": line_number, "bytes": len(content.encode(encoding))}
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding=encoding)
                return {"ok": True, "file": str(p), "mode": "overwrite", "bytes": len(content.encode(encoding))}
            elif mode == "append":
                with p.open("a", encoding=encoding) as f:
                    f.write(content)
                return {"ok": True, "file": str(p), "mode": "append", "bytes": len(content.encode(encoding))}
            elif mode == "insert":
                if not p.exists():
                    return {"ok": False, "error": f"Archivo no encontrado para insert: {file_path}"}
                lines = p.read_text(encoding=encoding).splitlines()
                ln = max(0, line_number - 1) if line_number > 0 else len(lines)
                new_lines = content.splitlines()
                lines[ln:ln] = new_lines
                p.write_text("\n".join(lines), encoding=encoding)
                return {"ok": True, "file": str(p), "mode": "insert", "linea": line_number}
            elif mode == "replace":
                if not p.exists():
                    return {"ok": False, "error": f"Archivo no encontrado para replace: {file_path}"}
                if line_number < 1:
                    return {"ok": False, "error": "replace requiere line_number > 0"}
                lines = p.read_text(encoding=encoding).splitlines()
                ln = max(0, min(line_number - 1, len(lines) - 1))
                new_lines = content.splitlines()
                lines[ln:ln + 1] = new_lines
                p.write_text("\n".join(lines), encoding=encoding)
                return {"ok": True, "file": str(p), "mode": "replace", "linea": line_number, "bytes": len(content.encode(encoding))}
            else:
                return {"ok": False, "error": f"Modo no valido: {mode}. Usa overwrite, append, insert o replace."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_list_tool(directory_path: str, sort_by: str = "name", reverse: bool = False, filter_type: str = "") -> Dict[str, Any]:
        """Lista el contenido de un directorio. Filtros: file, directory."""
        try:
            p = Path(directory_path).expanduser().resolve()
            if not p.exists():
                return {"ok": False, "error": f"Directorio no encontrado: {directory_path}"}
            if not p.is_dir():
                return {"ok": False, "error": f"No es un directorio: {directory_path}"}
            entries = []
            for child in p.iterdir():
                if filter_type == "file" and not child.is_file():
                    continue
                if filter_type == "directory" and not child.is_dir():
                    continue
                info = child.stat()
                entries.append({
                    "nombre": child.name,
                    "tipo": "directorio" if child.is_dir() else "archivo",
                    "tamano": info.st_size,
                    "modificado": info.st_mtime,
                    "permisos": oct(info.st_mode)[-3:]
                })
            if sort_by == "name":
                entries.sort(key=lambda e: e["nombre"], reverse=reverse)
            elif sort_by == "size":
                entries.sort(key=lambda e: e["tamano"], reverse=reverse)
            elif sort_by == "modified":
                entries.sort(key=lambda e: e["modificado"], reverse=reverse)
            elif sort_by == "type":
                entries.sort(key=lambda e: (e["tipo"], e["nombre"]), reverse=reverse)
            return {
                "ok": True, "directorio": str(p), "total": len(entries), "entradas": entries
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_find_tool(directory_path: str, pattern: str = "*", limit: int = 200) -> Dict[str, Any]:
        """Busca archivos y directorios por patron de nombre (glob)."""
        try:
            import fnmatch
            p = Path(directory_path).expanduser().resolve()
            if not p.exists() or not p.is_dir():
                return {"ok": False, "error": f"Directorio no encontrado: {directory_path}"}
            cap = max(1, min(int(limit), 1000))
            matches = []
            for entry in p.rglob("*"):
                rel = str(entry.relative_to(p))
                if fnmatch.fnmatch(entry.name, pattern) or fnmatch.fnmatch(rel, pattern):
                    matches.append({
                        "path": rel,
                        "tipo": "directorio" if entry.is_dir() else "archivo"
                    })
                    if len(matches) >= cap:
                        break
            return {
                "ok": True, "directorio": str(p), "pattern": pattern,
                "total": len(matches), "resultados": matches,
                "limitado": len(matches) >= cap
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_grep_tool(directory_path: str, search_text: str, pattern: str = "*", max_matches: int = 50) -> Dict[str, Any]:
        """Busca texto dentro de archivos en un directorio."""
        try:
            p = Path(directory_path).expanduser().resolve()
            if not p.exists() or not p.is_dir():
                return {"ok": False, "error": f"Directorio no encontrado: {directory_path}"}
            import fnmatch
            cap = max(1, min(int(max_matches), 500))
            results = []
            searched = 0
            for entry in p.rglob("*"):
                if not entry.is_file():
                    continue
                if not fnmatch.fnmatch(entry.name, pattern):
                    continue
                try:
                    searched += 1
                    for i, line in enumerate(entry.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if search_text in line:
                            rel = str(entry.relative_to(p))
                            results.append({"archivo": rel, "linea": i, "texto": line.strip()[:200]})
                            if len(results) >= cap:
                                break
                except Exception:
                    continue
                if len(results) >= cap:
                    break
            return {
                "ok": True, "directorio": str(p), "texto_buscado": search_text,
                "archivos_examinados": searched, "total_coincidencias": len(results),
                "resultados": results, "limitado": len(results) >= cap
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_info_tool(path: str) -> Dict[str, Any]:
        """Obtiene informacion detallada de un archivo o directorio."""
        try:
            p = Path(path).expanduser().resolve()
            if not p.exists():
                return {"ok": False, "error": f"Ruta no encontrada: {path}"}
            info = p.stat()
            result = {
                "ok": True, "path": str(p), "nombre": p.name,
                "tipo": "directorio" if p.is_dir() else "archivo",
                "tamano": info.st_size,
                "creado": info.st_ctime,
                "modificado": info.st_mtime,
                "acceso": info.st_atime,
                "permisos": oct(info.st_mode)[-3:],
                "uid": info.st_uid,
                "gid": info.st_gid,
            }
            if p.is_symlink():
                result["enlace"] = str(p.readlink())
            return result
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_tree_tool(directory_path: str, max_depth: int = 3) -> Dict[str, Any]:
        """Muestra el arbol de directorios hasta una profundidad maxima."""
        try:
            p = Path(directory_path).expanduser().resolve()
            if not p.exists() or not p.is_dir():
                return {"ok": False, "error": f"Directorio no encontrado: {directory_path}"}
            depth = max(1, min(int(max_depth), 20))
            tree = []
            def _walk(current: Path, prefix: str, remaining: int):
                if remaining <= 0:
                    return
                children = sorted([c for c in current.iterdir()], key=lambda x: (not x.is_dir(), x.name.lower()))
                for i, child in enumerate(children):
                    is_last = i == len(children) - 1
                    connector = "└── " if is_last else "├── "
                    tree.append(f"{prefix}{connector}{child.name}/" if child.is_dir() else f"{prefix}{connector}{child.name}")
                    if child.is_dir():
                        ext = "    " if is_last else "│   "
                        _walk(child, prefix + ext, remaining - 1)
            _walk(p, "", depth)
            return {
                "ok": True, "directorio": str(p), "profundidad": depth,
                "arbol": tree
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_copy_tool(source_path: str, destination_path: str, overwrite: bool = False) -> Dict[str, Any]:
        """Copia un archivo o directorio. Sobrescribe si overwrite=True."""
        try:
            import shutil
            src = Path(source_path).expanduser().resolve()
            dst = Path(destination_path).expanduser().resolve()
            if not src.exists():
                return {"ok": False, "error": f"Origen no encontrado: {source_path}"}
            if dst.exists() and not overwrite:
                return {"ok": False, "error": "Destino ya existe. Usa overwrite=True para sobrescribir."}
            if src.is_dir():
                if os.path.commonpath([str(src), str(dst)]) == str(src):
                    return {"ok": False, "error": "El destino no puede estar dentro del origen."}
                if dst.exists():
                    shutil.rmtree(dst)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, dst)
            else:
                if dst.exists():
                    dst.unlink()
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            return {"ok": True, "origen": str(src), "destino": str(dst), "overwrite": overwrite}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_move_tool(source_path: str, destination_path: str, overwrite: bool = False) -> Dict[str, Any]:
        """Mueve un archivo o directorio. Sobrescribe si overwrite=True."""
        try:
            import shutil
            src = Path(source_path).expanduser().resolve()
            dst = Path(destination_path).expanduser().resolve()
            if not src.exists():
                return {"ok": False, "error": f"Origen no encontrado: {source_path}"}
            if dst.exists() and not overwrite:
                return {"ok": False, "error": "Destino ya existe. Usa overwrite=True para sobrescribir."}
            if src.is_dir() and os.path.commonpath([str(src), str(dst)]) == str(src):
                return {"ok": False, "error": "El destino no puede estar dentro del origen."}
            if dst.exists():
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            return {"ok": True, "origen": source_path, "destino": destination_path, "overwrite": overwrite}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def fs_delete_tool(path: str, recursive: bool = False) -> Dict[str, Any]:
        """Elimina un archivo o directorio. recursive=True para directorios no vacios."""
        try:
            import shutil
            p = Path(path).expanduser().resolve()
            if not p.exists():
                return {"ok": False, "error": f"Ruta no encontrada: {path}"}
            if p.is_dir():
                if recursive:
                    shutil.rmtree(p)
                else:
                    p.rmdir()
            else:
                p.unlink()
            return {"ok": True, "path": str(p), "tipo": "directorio" if p.is_dir() else "archivo", "recursive": recursive}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @tool
    def health_check_tool() -> Dict[str, Any]:
        """Quick health check for the agent runtime. Returns system info, uptime, and overall status."""
        return {
            "status": "ok",
            "agent": agent_name,
            "provider": agent_provider,
            "model": agent_model_name,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "sandbox_dir": str(sandbox_root.relative_to(workspace_root)),
            "skills_count": len(list(skills_root.glob("*.md"))),
        }
    shell_tool = ShellSafeTool(timeout_seconds=tool_timeout)
    available_tools: Dict[str, Tool] = {
        item.name: item
        for item in locals().values()
        if isinstance(item, Tool)
    }
    return build_registered_tools(
        available_tools,
        permission_store=permission_store,
        audit_store=audit_store,
    )
