from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import time
from typing import Any, Callable, Dict, Generator, Optional, Set, Tuple

from agentify.core.tool import Tool

from .agent_config_risk import build_agent_config_permission_reason, classify_agent_config_risk
from .audit import AuditStore
from .filesystem_risk import build_filesystem_permission_reason, classify_filesystem_risk
from .http_risk import build_http_permission_reason, classify_http_request_risk
from .permissions import PermissionStore
from .script_risk import build_script_permission_reason, classify_script_execution_risk
from .shell_risk import build_shell_permission_reason, classify_shell_risk

SHELL_SCOPE = "shell_command"
FILESYSTEM_WRITE_SCOPE = "filesystem_write"
HTTP_API_SCOPE = "http_api"
SCRIPT_EXECUTE_SCOPE = "script_execute"
AGENT_CONFIG_SCOPE = "agent_config"
INTEGRATION_MANAGE_SCOPE = "integration_manage"


@dataclass(frozen=True)
class RuntimePermissionContext:
    user_id: str
    grants: Set[str]
    session_id: Optional[str] = None


_permission_ctx: ContextVar[Optional[RuntimePermissionContext]] = ContextVar(
    "runtime_permission_ctx", default=None
)


class PermissionRequiredSignal(BaseException):
    def __init__(
        self,
        scope: str,
        reason: str,
        *,
        command: Optional[str] = None,
        risk: Optional[str] = None,
    ) -> None:
        super().__init__(reason)
        self.scope = scope
        self.reason = reason
        self.command = command
        self.risk = risk


class PermissionDeniedSignal(BaseException):
    def __init__(
        self,
        scope: str,
        reason: str,
        *,
        command: Optional[str] = None,
        risk: Optional[str] = None,
    ) -> None:
        super().__init__(reason)
        self.scope = scope
        self.reason = reason
        self.command = command
        self.risk = risk


def _tool_schema_with_permission_guidance(tool: Tool, scope: str) -> dict:
    schema = dict(tool.schema)
    base_description = str(schema.get("description", "")).strip()
    guidance = (
        f"Permission scope: '{scope}'. "
        "Use this tool directly when needed to complete the user's task. "
        "Do not ask the user to run commands manually if this tool can do it. "
        "If permission is missing, runtime will interrupt with status='permission_required' "
        f"and permission.tool_name='{scope}'. "
        "Permission payload may also include reason/risk/command context. "
        "After user approval, retry tool execution."
    )
    schema["description"] = (
        f"{base_description} {guidance}".strip() if base_description else guidance
    )
    return schema


@contextmanager
def bind_permission_context(*, user_id: str, grants: Set[str], session_id: Optional[str] = None) -> Generator[None, None, None]:
    token = _permission_ctx.set(RuntimePermissionContext(user_id=user_id, grants=grants, session_id=session_id))
    try:
        yield
    finally:
        _permission_ctx.reset(token)


def get_permission_context() -> Optional[RuntimePermissionContext]:
    return _permission_ctx.get()


def wrap_tool_with_permission(
    *,
    tool: Tool,
    scope: str,
    permission_store: PermissionStore,
    audit_store: Optional[AuditStore] = None,
) -> Tool:
    """Return a Tool wrapper that enforces permission at execution time."""

    original_func: Callable[..., object] = tool.func

    def classify_operation(kwargs: Dict[str, object]) -> Tuple[Optional[str], Optional[str]]:
        if scope == SHELL_SCOPE:
            command = str(kwargs.get("command", "")).strip()
            risk = classify_shell_risk(command) if command else "medium"
            return risk, command or None
        if scope == FILESYSTEM_WRITE_SCOPE:
            risk, summary = classify_filesystem_risk(tool.name, kwargs)
            return risk, summary
        if scope == HTTP_API_SCOPE:
            risk, summary = classify_http_request_risk(kwargs)
            return risk, summary
        if scope == SCRIPT_EXECUTE_SCOPE:
            risk, summary = classify_script_execution_risk(kwargs)
            return risk, summary
        if scope == AGENT_CONFIG_SCOPE:
            risk, summary = classify_agent_config_risk(tool.name, kwargs)
            return risk, summary
        if scope == INTEGRATION_MANAGE_SCOPE:
            risk, summary = classify_agent_config_risk(tool.name, kwargs)
            return risk, summary
        return None, None

    def is_filesystem_tool() -> bool:
        return tool.name in {
            "find_files_tool",
            "copy_directory_tool",
            "move_path_tool",
            "sync_directory_tool",
            "list_files",
            "read_file",
            "write_file",
        }

    def record_filesystem_event(event_type: str, *, ctx: RuntimePermissionContext, kwargs: Dict[str, object], result: Dict[str, Any]) -> None:
        if audit_store is None or not is_filesystem_tool():
            return
        risk, operation = classify_operation(kwargs)
        payload: Dict[str, Any] = {
            "session_id": ctx.session_id,
            "scope": scope,
            "tool_name": tool.name,
            "operation": operation,
            "risk": risk,
        }
        audit_store.record(
            event_type=event_type,
            correlation_id=None,
            user_id=ctx.user_id,
            payload=payload,
            result=result,
        )

    def guarded_func(*args: object, **kwargs: object) -> object:
        ctx = get_permission_context()
        if ctx is None:
            raise PermissionRequiredSignal(
                scope=scope,
                reason="Permission context missing for tool execution.",
            )

        decision = permission_store.get_decision(ctx.user_id, scope)
        if decision == "deny_always":
            if scope == SHELL_SCOPE:
                command = str(kwargs.get("command", "")).strip()
                risk = classify_shell_risk(command) if command else "medium"
                reason = build_shell_permission_reason(command) if command else "Shell command execution requires explicit approval for this command."
                raise PermissionDeniedSignal(
                    scope=scope,
                    reason=f"Action blocked by permission policy. {reason}",
                    command=command or None,
                    risk=risk,
                )
            if scope == FILESYSTEM_WRITE_SCOPE:
                risk, operation = classify_filesystem_risk(tool.name, kwargs)
                record_filesystem_event(
                    "filesystem_operation_blocked",
                    ctx=ctx,
                    kwargs=kwargs,
                    result={"status": "blocked", "reason": "deny_always"},
                )
                raise PermissionDeniedSignal(
                    scope=scope,
                    reason=f"Action blocked by permission policy. {build_filesystem_permission_reason(tool.name, kwargs)}",
                    command=operation,
                    risk=risk,
                )
            if scope == HTTP_API_SCOPE:
                risk, request_summary = classify_http_request_risk(kwargs)
                raise PermissionDeniedSignal(
                    scope=scope,
                    reason=f"Action blocked by permission policy. {build_http_permission_reason(kwargs)}",
                    command=request_summary,
                    risk=risk,
                )
            if scope == SCRIPT_EXECUTE_SCOPE:
                risk, operation = classify_script_execution_risk(kwargs)
                raise PermissionDeniedSignal(
                    scope=scope,
                    reason=f"Action blocked by permission policy. {build_script_permission_reason(kwargs)}",
                    command=operation,
                    risk=risk,
                )
            if scope == AGENT_CONFIG_SCOPE:
                risk, operation = classify_agent_config_risk(tool.name, kwargs)
                raise PermissionDeniedSignal(
                    scope=scope,
                    reason=f"Action blocked by permission policy. {build_agent_config_permission_reason(tool.name, kwargs)}",
                    command=operation,
                    risk=risk,
                )
            if scope == INTEGRATION_MANAGE_SCOPE:
                risk, operation = classify_agent_config_risk(tool.name, kwargs)
                raise PermissionDeniedSignal(
                    scope=scope,
                    reason=f"Action blocked by permission policy. {build_agent_config_permission_reason(tool.name, kwargs)}",
                    command=operation,
                    risk=risk,
                )
            raise PermissionDeniedSignal(
                scope=scope,
                reason="Action blocked by permission policy.",
            )

        if scope in ctx.grants:
            started = time.perf_counter()
            result = original_func(*args, **kwargs)
            duration_ms = int((time.perf_counter() - started) * 1000)
            if isinstance(result, dict):
                run_result = {
                    "status": "ok",
                    "ok": bool(result.get("ok", True)),
                    "duration_ms": duration_ms,
                }
                for key in ("count", "copied", "updated", "deleted"):
                    if key in result:
                        run_result[key] = result[key]
            else:
                run_result = {"status": "ok", "duration_ms": duration_ms}
            record_filesystem_event(
                "filesystem_operation_run",
                ctx=ctx,
                kwargs=kwargs,
                result=run_result,
            )
            return result
        if scope == SHELL_SCOPE:
            command = str(kwargs.get("command", "")).strip()
            risk = classify_shell_risk(command) if command else "medium"
            if risk == "low" and decision != "deny_always":
                return original_func(*args, **kwargs)
            reason = build_shell_permission_reason(command) if command else "Shell command execution requires explicit approval for this command."
            raise PermissionRequiredSignal(
                scope=scope,
                reason=reason,
                command=command or None,
                risk=risk,
            )

        if scope == FILESYSTEM_WRITE_SCOPE:
            risk, operation = classify_filesystem_risk(tool.name, kwargs)
            if decision == "allow_always":
                started = time.perf_counter()
                result = original_func(*args, **kwargs)
                duration_ms = int((time.perf_counter() - started) * 1000)
                run_result = {"status": "ok", "ok": bool(result.get("ok", True)), "duration_ms": duration_ms}
                for key in ("count", "copied", "updated", "deleted"):
                    if key in result:
                        run_result[key] = result[key]
                record_filesystem_event("filesystem_operation_run", ctx=ctx, kwargs=kwargs, result=run_result)
                return result
            record_filesystem_event(
                "filesystem_operation_permission_required",
                ctx=ctx,
                kwargs=kwargs,
                result={"status": "permission_required"},
            )
            raise PermissionRequiredSignal(
                scope=scope,
                reason=build_filesystem_permission_reason(tool.name, kwargs),
                command=operation,
                risk=risk,
            )

        if scope == HTTP_API_SCOPE:
            risk, request_summary = classify_http_request_risk(kwargs)
            if decision == "allow_always" or (risk == "low" and decision != "deny_always"):
                started = time.perf_counter()
                result = original_func(*args, **kwargs)
                duration_ms = int((time.perf_counter() - started) * 1000)
                return result
            raise PermissionRequiredSignal(
                scope=scope,
                reason=build_http_permission_reason(kwargs),
                command=request_summary,
                risk=risk,
            )

        if scope == SCRIPT_EXECUTE_SCOPE:
            risk, operation = classify_script_execution_risk(kwargs)
            if decision == "allow_always" or (risk == "low" and decision != "deny_always"):
                started = time.perf_counter()
                result = original_func(*args, **kwargs)
                duration_ms = int((time.perf_counter() - started) * 1000)
                return result
            raise PermissionRequiredSignal(
                scope=scope,
                reason=build_script_permission_reason(kwargs),
                command=operation,
                risk=risk,
            )

        if scope == AGENT_CONFIG_SCOPE:
            risk, operation = classify_agent_config_risk(tool.name, kwargs)
            if decision == "allow_always":
                started = time.perf_counter()
                result = original_func(*args, **kwargs)
                duration_ms = int((time.perf_counter() - started) * 1000)
                return result
            raise PermissionRequiredSignal(
                scope=scope,
                reason=build_agent_config_permission_reason(tool.name, kwargs),
                command=operation,
                risk=risk,
            )

        if scope == INTEGRATION_MANAGE_SCOPE:
            risk, operation = classify_agent_config_risk(tool.name, kwargs)
            if decision == "allow_always":
                started = time.perf_counter()
                result = original_func(*args, **kwargs)
                duration_ms = int((time.perf_counter() - started) * 1000)
                return result
            raise PermissionRequiredSignal(
                scope=scope,
                reason=build_agent_config_permission_reason(tool.name, kwargs),
                command=operation,
                risk=risk,
            )

        if decision == "allow_always":
            return original_func(*args, **kwargs)

        raise PermissionRequiredSignal(
            scope=scope,
            reason="Permission required before executing this tool.",
        )

    return Tool(schema=_tool_schema_with_permission_guidance(tool, scope), func=guarded_func)