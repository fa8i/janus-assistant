import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from agentify.extensions.tools import ShellSafeTool

from .config import settings
from .models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    ModelSwitchRequest,
    ModelSwitchResponse,
    SessionInterruptRequest,
    SessionInterruptResponse,
    PromptHealthResponse,
    PermissionChallenge,
    PermissionDecisionRequest,
    PermissionDecisionResponse,
    PermissionRecord,
    PermissionsListResponse,
    PermissionPolicyResponse,
    RunSafeCommandRequest,
    RunSafeCommandResponse,
    MCPConnectorRecord,
    MCPConnectorsResponse,
    MCPConnectorToggleResponse,
    MCPConnectorUpsertRequest,
    MCPConnectorDeleteResponse,
    AuditEventRecord,
    AuditListResponse,
    MemoryConversationRecord,
    MemoryConversationsResponse,
    MemoryHistoryResponse,
    MemoryDeleteResponse,
    ScheduledIntentCancelRequest,
    ScheduledIntentCancelResponse,
    ScheduledIntentCreateRequest,
    ScheduledIntentCreateResponse,
    ScheduledIntentUpdateRequest,
    ScheduledIntentUpdateResponse,
    ScheduledIntentRunNowRequest,
    ScheduledIntentRunNowResponse,
    ScheduledIntentListResponse,
    ScheduledIntentRecord,
    ScheduledRunListResponse,
    ScheduledRunRecord,
    ConversationEventListResponse,
    ConversationEventRecord,
    ConversationEventSeenRequest,
    ConversationEventSeenResponse,
)
from .runtime import (
    AgentRuntime,
    PermissionDeniedDuringExecution,
    PermissionRequiredDuringExecution,
)
from .shell_risk import build_shell_permission_reason, classify_shell_risk

router = APIRouter()
runtime = AgentRuntime()
shell_safe_tool = ShellSafeTool(timeout_seconds=int(os.getenv("AGENT_TOOL_TIMEOUT", "300")))


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.service_name,
        version=settings.version,
        mode=runtime.mode,
        provider=runtime.provider,
        model=runtime.model_name,
        memory_backend=runtime.memory_backend,
        scheduler=runtime.automation_store.scheduler_queue_stats(),
    )


@router.post("/model", response_model=ModelSwitchResponse)
async def switch_model(payload: ModelSwitchRequest) -> ModelSwitchResponse:
    try:
        result = runtime.set_model(
            model_name=payload.model,
            provider=payload.provider,
            user_id=payload.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ModelSwitchResponse(**result)


@router.post("/sessions/{user_id}/{session_id}/interrupt", response_model=SessionInterruptResponse)
async def interrupt_session(
    user_id: str,
    session_id: str,
    payload: SessionInterruptRequest,
) -> SessionInterruptResponse:
    try:
        result = runtime.interrupt_session(
            user_id=user_id,
            session_id=session_id,
            mode=payload.mode,
            message=payload.message,
            run_id=payload.run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SessionInterruptResponse(**result)


@router.get("/prompt/health", response_model=PromptHealthResponse)
async def prompt_health() -> PromptHealthResponse:
    return PromptHealthResponse(**runtime.prompt_health())


@router.get("/permissions", response_model=PermissionsListResponse)
async def list_permissions(user_id: str) -> PermissionsListResponse:
    rows = runtime.permission_store.list_permissions(user_id)
    return PermissionsListResponse(
        user_id=user_id,
        permissions=[PermissionRecord(tool_name=r.tool_name, decision=r.decision) for r in rows],
    )


@router.get("/permissions/policy", response_model=PermissionPolicyResponse)
async def get_permission_policy() -> PermissionPolicyResponse:
    return PermissionPolicyResponse(defaults=runtime.permission_store.get_default_policies())


@router.get("/audit/events", response_model=AuditListResponse)
async def list_audit_events(user_id: str | None = None, limit: int = 100) -> AuditListResponse:
    events = runtime.audit_store.list_events(user_id=user_id, limit=limit)
    return AuditListResponse(events=[AuditEventRecord(**e) for e in events])


@router.get("/memory/conversations", response_model=MemoryConversationsResponse)
async def list_memory_conversations(
    user_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> MemoryConversationsResponse:
    items = runtime.list_memory_conversations(user_id=user_id, limit=limit, offset=offset)
    return MemoryConversationsResponse(
        conversations=[
            MemoryConversationRecord(
                user_id=item.user_id,
                session_id=item.conversation_id,
                agent_id=item.agent_id,
            )
            for item in items
        ]
    )


@router.get("/memory/history", response_model=MemoryHistoryResponse)
async def get_memory_history(user_id: str, session_id: str) -> MemoryHistoryResponse:
    messages = runtime.get_memory_history(user_id=user_id, session_id=session_id)
    return MemoryHistoryResponse(user_id=user_id, session_id=session_id, messages=messages)


@router.delete("/memory/history", response_model=MemoryDeleteResponse)
async def delete_memory_history(user_id: str, session_id: str) -> MemoryDeleteResponse:
    runtime.clear_memory_history(user_id=user_id, session_id=session_id)
    runtime.audit_store.record(
        event_type="memory_history_deleted",
        correlation_id=None,
        user_id=user_id,
        payload={"session_id": session_id},
        result={"status": "ok"},
    )
    return MemoryDeleteResponse(status="ok", user_id=user_id, session_id=session_id)


@router.post("/permissions/decision", response_model=PermissionDecisionResponse)
async def set_permission_decision(payload: PermissionDecisionRequest) -> PermissionDecisionResponse:
    if payload.decision == "allow_once":
        return PermissionDecisionResponse(
            status="ok",
            user_id=payload.user_id,
            tool_name=payload.tool_name,
            decision="allow_once",
        )

    tool_name = payload.tool_name.strip().lower()
    mapped = payload.decision
    if tool_name == "shell_command" and payload.decision == "allow_always":
        mapped = "ask_every_time"
    runtime.permission_store.set_decision(payload.user_id, tool_name, mapped)
    runtime.audit_store.record(
        event_type="permission_decision",
        correlation_id=None,
        user_id=payload.user_id,
        payload={"tool_name": tool_name, "decision": payload.decision, "effective_decision": mapped},
        result={"status": "ok"},
    )
    return PermissionDecisionResponse(
        status="ok",
        user_id=payload.user_id,
        tool_name=tool_name,
        decision=mapped,
    )


@router.post("/tools/run-safe-command", response_model=RunSafeCommandResponse)
async def run_safe_command(payload: RunSafeCommandRequest) -> RunSafeCommandResponse:
    user_id = payload.user_id.strip()
    session_id = payload.session_id.strip()
    command = payload.command.strip()
    timeout_seconds = payload.timeout_seconds
    grants = {x.strip().lower() for x in (payload.permission_grants or []) if x.strip()}

    scope = "shell_command"
    risk = classify_shell_risk(command)
    decision = runtime.permission_store.get_decision(user_id, scope)
    if decision == "deny_always":
        runtime.audit_store.record(
            event_type="shell_command_blocked",
            correlation_id=None,
            user_id=user_id,
            payload={
                "session_id": session_id,
                "command": command,
                "timeout_seconds": timeout_seconds,
                "scope": scope,
                "risk": risk,
            },
            result={"status": "blocked", "reason": "deny_always"},
        )
        return RunSafeCommandResponse(
            status="blocked",
            user_id=user_id,
            session_id=session_id,
            command=command,
            permission=PermissionChallenge(
                tool_name=scope,
                reason="Action blocked by permission policy.",
                command=command,
                risk=risk,
            ),
        )

    if decision != "allow_always" and scope not in grants:
        runtime.audit_store.record(
            event_type="shell_command_permission_required",
            correlation_id=None,
            user_id=user_id,
            payload={
                "session_id": session_id,
                "command": command,
                "timeout_seconds": timeout_seconds,
                "scope": scope,
                "risk": risk,
            },
            result={"status": "permission_required"},
        )
        return RunSafeCommandResponse(
            status="permission_required",
            user_id=user_id,
            session_id=session_id,
            command=command,
            permission=PermissionChallenge(
                tool_name=scope,
                reason=build_shell_permission_reason(command),
                command=command,
                risk=risk,
            ),
        )

    started = time.perf_counter()
    raw_result = shell_safe_tool.func(command=command, timeout_seconds=timeout_seconds)
    result = raw_result if isinstance(raw_result, dict) else {"ok": False, "error": str(raw_result)}
    duration_ms = int((time.perf_counter() - started) * 1000)
    return_code = result.get("return_code") if isinstance(result.get("return_code"), int) else None
    runtime.audit_store.record(
        event_type="shell_command_run",
        correlation_id=None,
        user_id=user_id,
        payload={
            "session_id": session_id,
            "command": command,
            "timeout_seconds": timeout_seconds,
            "scope": scope,
            "risk": risk,
        },
        result={
            "status": "ok",
            "ok": bool(result.get("ok", False)),
            "return_code": return_code,
            "duration_ms": duration_ms,
            "stdout_truncated": bool(result.get("stdout_truncated", False)),
            "stderr_truncated": bool(result.get("stderr_truncated", False)),
        },
    )
    return RunSafeCommandResponse(
        status="ok",
        user_id=user_id,
        session_id=session_id,
        command=command,
        result=result,
    )


@router.post("/scheduled-intents", response_model=ScheduledIntentCreateResponse)
async def create_scheduled_intent(payload: ScheduledIntentCreateRequest) -> ScheduledIntentCreateResponse:
    try:
        due = datetime.fromisoformat(payload.trigger_at_iso_utc.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid trigger_at_iso_utc format") from exc

    if due.tzinfo is None:
        raise HTTPException(status_code=400, detail="trigger_at_iso_utc must include timezone offset")
    if payload.delivery_mode not in {"notify", "inbox", "notify_and_inbox", "live_or_inbox", "silent"}:
        raise HTTPException(status_code=400, detail="Invalid delivery_mode")
    if payload.execution_mode not in {"agent_instruction", "notify_only"}:
        raise HTTPException(status_code=400, detail="Invalid execution_mode")
    if payload.recurrence_type not in {"none", "daily", "weekly", "interval_minutes"}:
        raise HTTPException(status_code=400, detail="Invalid recurrence_type")
    if payload.recurrence_type == "interval_minutes" and payload.interval_minutes < 1:
        raise HTTPException(status_code=400, detail="interval_minutes must be >= 1")

    due_utc = due.astimezone(timezone.utc).isoformat()
    try:
        intent_id = runtime.automation_store.create_scheduled_intent(
            user_id=payload.user_id,
            title=payload.title,
            instruction=payload.instruction,
            trigger_at=due_utc,
            target_session_id=payload.target_session_id,
            delivery_mode=payload.delivery_mode,
            execution_mode=payload.execution_mode,
            recurrence_type=payload.recurrence_type,
            interval_minutes=payload.interval_minutes,
            approved_scopes=payload.approved_scopes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.audit_store.record(
        event_type="scheduled_intent_create",
        correlation_id=None,
        user_id=payload.user_id,
        payload={"title": payload.title, "instruction": payload.instruction, "trigger_at": due_utc},
        result={"status": "ok", "scheduled_intent_id": intent_id},
    )
    return ScheduledIntentCreateResponse(
        status="ok",
        scheduled_intent_id=intent_id,
        user_id=payload.user_id,
        trigger_at=due_utc,
    )


@router.get("/scheduled-intents", response_model=ScheduledIntentListResponse)
async def list_scheduled_intents(user_id: str, status: str = "active", limit: int = 50) -> ScheduledIntentListResponse:
    items = runtime.automation_store.list_scheduled_intents(user_id=user_id, status=status, limit=limit)
    return ScheduledIntentListResponse(
        user_id=user_id,
        status=status,
        scheduled_intents=[ScheduledIntentRecord(**item) for item in items],
    )


@router.post("/scheduled-intents/{scheduled_intent_id}/cancel", response_model=ScheduledIntentCancelResponse)
async def cancel_scheduled_intent(scheduled_intent_id: int, payload: ScheduledIntentCancelRequest) -> ScheduledIntentCancelResponse:
    ok = runtime.automation_store.cancel_scheduled_intent(user_id=payload.user_id, intent_id=scheduled_intent_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Scheduled intent not found or already inactive")
    runtime.audit_store.record(
        event_type="scheduled_intent_cancel",
        correlation_id=None,
        user_id=payload.user_id,
        payload={"scheduled_intent_id": scheduled_intent_id},
        result={"status": "ok"},
    )
    return ScheduledIntentCancelResponse(
        status="ok",
        user_id=payload.user_id,
        scheduled_intent_id=scheduled_intent_id,
    )


@router.post("/scheduled-intents/{scheduled_intent_id}/update", response_model=ScheduledIntentUpdateResponse)
async def update_scheduled_intent(scheduled_intent_id: int, payload: ScheduledIntentUpdateRequest) -> ScheduledIntentUpdateResponse:
    trigger_at = None
    if payload.trigger_at_iso_utc is not None:
        try:
            due = datetime.fromisoformat(payload.trigger_at_iso_utc.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid trigger_at_iso_utc format") from exc
        if due.tzinfo is None:
            raise HTTPException(status_code=400, detail="trigger_at_iso_utc must include timezone offset")
        trigger_at = due.astimezone(timezone.utc).isoformat()
    if payload.delivery_mode is not None and payload.delivery_mode not in {"notify", "inbox", "notify_and_inbox", "live_or_inbox", "silent"}:
        raise HTTPException(status_code=400, detail="Invalid delivery_mode")
    if payload.execution_mode is not None and payload.execution_mode not in {"agent_instruction", "notify_only"}:
        raise HTTPException(status_code=400, detail="Invalid execution_mode")
    if payload.recurrence_type is not None and payload.recurrence_type not in {"none", "daily", "weekly", "interval_minutes"}:
        raise HTTPException(status_code=400, detail="Invalid recurrence_type")
    if payload.recurrence_type == "interval_minutes" and (payload.interval_minutes or 0) < 1:
        raise HTTPException(status_code=400, detail="interval_minutes must be >= 1")
    try:
        updated = runtime.automation_store.update_scheduled_intent(
            user_id=payload.user_id,
            intent_id=scheduled_intent_id,
            title=payload.title,
            instruction=payload.instruction,
            trigger_at=trigger_at,
            target_session_id=payload.target_session_id,
            delivery_mode=payload.delivery_mode,
            execution_mode=payload.execution_mode,
            recurrence_type=payload.recurrence_type,
            interval_minutes=payload.interval_minutes,
            approved_scopes=payload.approved_scopes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Scheduled intent not found or not active")
    runtime.audit_store.record(
        event_type="scheduled_intent_update",
        correlation_id=None,
        user_id=payload.user_id,
        payload={"scheduled_intent_id": scheduled_intent_id},
        result={"status": "ok"},
    )
    return ScheduledIntentUpdateResponse(
        status="ok",
        user_id=payload.user_id,
        scheduled_intent=ScheduledIntentRecord(**updated),
    )


@router.post("/scheduled-intents/{scheduled_intent_id}/run-now", response_model=ScheduledIntentRunNowResponse)
async def run_scheduled_intent_now(scheduled_intent_id: int, payload: ScheduledIntentRunNowRequest) -> ScheduledIntentRunNowResponse:
    run_id = runtime.automation_store.enqueue_manual_run(
        user_id=payload.user_id,
        intent_id=scheduled_intent_id,
        request_id=payload.request_id,
    )
    if run_id is None:
        raise HTTPException(status_code=404, detail="Scheduled intent not found")
    run = runtime.automation_store.get_scheduled_run(run_id=run_id)
    if not run:
        raise HTTPException(status_code=500, detail="Scheduled run was not created")
    if not runtime.automation_store.has_internal_event_for_run(run_id=run_id):
        runtime.automation_store.enqueue_internal_event(
            user_id=payload.user_id,
            session_id=str(run.get("target_session_id") or "default_session"),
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
                "target_session_id": str(run.get("target_session_id") or "default_session"),
                "delivery_mode": str(run.get("delivery_mode") or "notify_and_inbox"),
                "execution_mode": str(run.get("execution_mode") or "agent_instruction"),
                "approved_scopes": run.get("approved_scopes") or [],
                "run_reason": "manual",
            },
            concurrency_key=str(run.get("concurrency_key") or run.get("target_session_id") or payload.user_id),
        )
    runtime.audit_store.record(
        event_type="scheduled_intent_run_now",
        correlation_id=None,
        user_id=payload.user_id,
        payload={"scheduled_intent_id": scheduled_intent_id, "request_id": payload.request_id},
        result={"status": "ok", "scheduled_run_id": run_id},
    )
    return ScheduledIntentRunNowResponse(
        status="ok",
        user_id=payload.user_id,
        scheduled_intent_id=scheduled_intent_id,
        scheduled_run_id=run_id,
    )


@router.get("/scheduled-runs", response_model=ScheduledRunListResponse)
async def list_scheduled_runs(user_id: str, status: str = "all", limit: int = 50) -> ScheduledRunListResponse:
    items = runtime.automation_store.list_scheduled_runs(user_id=user_id, status=status, limit=limit)
    return ScheduledRunListResponse(
        user_id=user_id,
        status=status,
        scheduled_runs=[ScheduledRunRecord(**item) for item in items],
    )


@router.get("/conversation/events", response_model=ConversationEventListResponse)
async def list_conversation_events(user_id: str, session_id: Optional[str] = None, status: str = "pending", limit: int = 20) -> ConversationEventListResponse:
    items = runtime.automation_store.list_conversation_events(user_id=user_id, session_id=session_id, status=status, limit=limit)
    return ConversationEventListResponse(
        user_id=user_id,
        session_id=session_id or "*",
        status=status,
        events=[ConversationEventRecord(**item) for item in items],
    )


@router.post("/conversation/events/{event_id}/seen", response_model=ConversationEventSeenResponse)
async def mark_conversation_event_seen(event_id: int, payload: ConversationEventSeenRequest) -> ConversationEventSeenResponse:
    ok = runtime.automation_store.mark_conversation_event_seen(user_id=payload.user_id, event_id=event_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Conversation event not found or already seen")
    return ConversationEventSeenResponse(status="ok", user_id=payload.user_id, event_id=event_id)


@router.get("/mcp/connectors", response_model=MCPConnectorsResponse)
async def list_mcp_connectors() -> MCPConnectorsResponse:
    connectors = [MCPConnectorRecord(**c) for c in runtime.mcp_registry.list_connectors()]
    return MCPConnectorsResponse(connectors=connectors)


@router.post("/mcp/connectors", response_model=MCPConnectorToggleResponse)
async def upsert_mcp_connector(payload: MCPConnectorUpsertRequest) -> MCPConnectorToggleResponse:
    try:
        connector = runtime.mcp_registry.upsert(
            connector_id=payload.connector_id,
            kind=payload.kind,
            description=payload.description,
            config=payload.config,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    runtime.audit_store.record(
        event_type="mcp_upsert",
        correlation_id=None,
        user_id=None,
        payload={"connector_id": payload.connector_id, "kind": payload.kind},
        result={"status": "ok"},
    )
    return MCPConnectorToggleResponse(status="ok", connector=MCPConnectorRecord(**connector))


@router.post("/mcp/connectors/{connector_id}/enable", response_model=MCPConnectorToggleResponse)
async def enable_mcp_connector(connector_id: str) -> MCPConnectorToggleResponse:
    try:
        connector = runtime.mcp_registry.enable(connector_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Connector not found") from exc
    runtime.audit_store.record(
        event_type="mcp_enable",
        correlation_id=None,
        user_id=None,
        payload={"connector_id": connector_id},
        result={"status": "ok"},
    )
    return MCPConnectorToggleResponse(status="ok", connector=MCPConnectorRecord(**connector))


@router.post("/mcp/connectors/{connector_id}/disable", response_model=MCPConnectorToggleResponse)
async def disable_mcp_connector(connector_id: str) -> MCPConnectorToggleResponse:
    try:
        connector = runtime.mcp_registry.disable(connector_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Connector not found") from exc
    runtime.audit_store.record(
        event_type="mcp_disable",
        correlation_id=None,
        user_id=None,
        payload={"connector_id": connector_id},
        result={"status": "ok"},
    )
    return MCPConnectorToggleResponse(status="ok", connector=MCPConnectorRecord(**connector))


@router.delete("/mcp/connectors/{connector_id}", response_model=MCPConnectorDeleteResponse)
async def delete_mcp_connector(connector_id: str) -> MCPConnectorDeleteResponse:
    try:
        connector = runtime.mcp_registry.remove(connector_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Connector not found") from exc

    runtime.audit_store.record(
        event_type="mcp_delete",
        correlation_id=None,
        user_id=None,
        payload={"connector_id": connector_id},
        result={"status": "ok"},
    )
    return MCPConnectorDeleteResponse(status="ok", connector=MCPConnectorRecord(**connector))


async def _stream_ndjson(
    *, correlation_id: str, session_id: str, user_id: str, payload: ChatRequest
) -> AsyncGenerator[bytes, None]:
    idx = 0
    try:
        async for stream_event in runtime.ask_stream_events(payload):
            idx += 1
            event_type = stream_event.get("type", "chunk")
            event = {
                "type": event_type,
                "correlation_id": correlation_id,
                "session_id": session_id,
                "user_id": user_id,
                "index": idx,
                "ts": datetime.now(timezone.utc).isoformat(),
            }
            if event_type in {"reasoning", "reasoning_full"}:
                event["text"] = stream_event.get("text", "")
            elif event_type == "assistant_with_tools":
                event["content"] = stream_event.get("content", "")
                event["tools"] = stream_event.get("tools", "")
                event["reasoning"] = stream_event.get("reasoning", "")
            elif event_type in {"permission_required", "blocked"}:
                event["tool_name"] = stream_event.get("tool_name", "unknown_scope")
                event["reason"] = stream_event.get("reason", "")
                if stream_event.get("command"):
                    event["command"] = stream_event.get("command")
                if stream_event.get("risk"):
                    event["risk"] = stream_event.get("risk")
            else:
                event["token"] = stream_event.get("token", "")
            yield (json.dumps(event, ensure_ascii=True) + "\n").encode("utf-8")
            await asyncio.sleep(0)
    except Exception as exc:
        error_event = {
            "type": "error",
            "correlation_id": correlation_id,
            "session_id": session_id,
            "user_id": user_id,
            "message": "Runtime stream execution failed.",
            "detail": str(exc),
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        yield (json.dumps(error_event, ensure_ascii=True) + "\n").encode("utf-8")
        return

    done = {
        "type": "done",
        "correlation_id": correlation_id,
        "session_id": session_id,
        "user_id": user_id,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    yield (json.dumps(done, ensure_ascii=True) + "\n").encode("utf-8")


@router.post("/chat")
async def chat(payload: ChatRequest):
    correlation_id = uuid.uuid4().hex
    runtime.audit_store.record(
        event_type="chat_request",
        correlation_id=correlation_id,
        user_id=payload.user_id,
        payload={"message": payload.message, "stream": payload.stream, "session_id": payload.session_id},
        result={},
    )

    if payload.stream:
        return StreamingResponse(
            _stream_ndjson(
                correlation_id=correlation_id,
                session_id=payload.session_id,
                user_id=payload.user_id,
                payload=payload,
            ),
            media_type="application/x-ndjson",
        )

    try:
        reply = await runtime.ask(payload)
    except PermissionRequiredDuringExecution as exc:
        required = ChatResponse(
            correlation_id=correlation_id,
            session_id=payload.session_id,
            user_id=payload.user_id,
            mode=runtime.mode,
            status="permission_required",
            response=f"Permission required for tool scope '{exc.scope}'.",
            permission=PermissionChallenge(
                tool_name=exc.scope,
                reason=exc.reason,
                command=exc.command,
                risk=exc.risk if exc.risk in {"low", "medium", "high"} else None,
            ),
        )
        runtime.audit_store.record(
            event_type="chat_permission_required",
            correlation_id=correlation_id,
            user_id=payload.user_id,
            payload={
                "session_id": payload.session_id,
                "scope": exc.scope,
                "command": exc.command,
                "risk": exc.risk,
            },
            result={"status": "permission_required"},
        )
        return required
    except PermissionDeniedDuringExecution as exc:
        blocked = ChatResponse(
            correlation_id=correlation_id,
            session_id=payload.session_id,
            user_id=payload.user_id,
            mode=runtime.mode,
            status="blocked",
            response=f"Action blocked by policy for tool scope '{exc.scope}'.",
            permission=PermissionChallenge(
                tool_name=exc.scope,
                reason=exc.reason,
                command=exc.command,
                risk=exc.risk if exc.risk in {"low", "medium", "high"} else None,
            ),
        )
        runtime.audit_store.record(
            event_type="chat_blocked",
            correlation_id=correlation_id,
            user_id=payload.user_id,
            payload={
                "session_id": payload.session_id,
                "scope": exc.scope,
                "command": exc.command,
                "risk": exc.risk,
            },
            result={"status": "blocked"},
        )
        return blocked
    except Exception as exc:
        runtime.audit_store.record(
            event_type="chat_error",
            correlation_id=correlation_id,
            user_id=payload.user_id,
            payload={"session_id": payload.session_id},
            result={"detail": str(exc)},
        )
        raise HTTPException(
            status_code=500,
            detail={
                "correlation_id": correlation_id,
                "message": "Runtime execution failed.",
                "detail": str(exc),
            },
        ) from exc

    response_obj = ChatResponse(
        correlation_id=correlation_id,
        session_id=payload.session_id,
        user_id=payload.user_id,
        mode=runtime.mode,
        status="ok",
        response=reply,
    )
    runtime.audit_store.record(
        event_type="chat_response",
        correlation_id=correlation_id,
        user_id=payload.user_id,
        payload={"session_id": payload.session_id},
        result={"status": "ok", "mode": runtime.mode},
    )
    return response_obj
