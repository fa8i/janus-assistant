import os
import uuid
import asyncio

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient



os.environ["AGENT_RUNTIME_MODE"] = "stub"

from janus.runtime.main import app  # noqa: E402
from janus.runtime.routes import runtime  # noqa: E402


def test_chat_works_in_stub_mode() -> None:
    client = TestClient(app)
    response = client.post(
        "/chat",
        json={
            "message": "hello",
            "session_id": "s1",
            "user_id": "u-test",
            "stream": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"


def test_allow_always_decision_unblocks_scope() -> None:
    client = TestClient(app)
    set_resp = client.post(
        "/permissions/decision",
        json={
            "user_id": "u-allow",
            "tool_name": "shell_command",
            "decision": "allow_always",
        },
    )
    assert set_resp.status_code == 200

    response = client.post(
        "/chat",
        json={
            "message": "run command pwd",
            "session_id": "s2",
            "user_id": "u-allow",
            "stream": False,
            "metadata": {"requested_scopes": ["shell_command"]},
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_permission_policy_endpoint_returns_defaults() -> None:
    # The hermetic test home seeds the hardened product policy.
    client = TestClient(app)
    response = client.get("/permissions/policy")
    assert response.status_code == 200
    body = response.json()
    assert "defaults" in body
    assert body["defaults"]["shell_command"] == "ask_every_time"
    assert body["defaults"]["system_info"] == "allow_always"


def test_health_includes_memory_backend() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body.get("memory_backend"), str)


def test_prompt_health_reports_loaded_layers() -> None:
    client = TestClient(app)
    response = client.get("/prompt/health")
    assert response.status_code == 200
    body = response.json()
    layer_names = {item["name"] for item in body["layers"]}
    assert "SYSTEM_PROMPT.md" in layer_names
    assert "TOOLS.md" in layer_names
    assert "MEMORY.md" in layer_names
    assert body["total_chars"] > 0
    assert isinstance(body["skills_count"], int)


def test_run_safe_command_requires_session_grant_even_with_allow_always() -> None:
    client = TestClient(app)
    _ = client.post(
        "/permissions/decision",
        json={
            "user_id": "u-shell-session",
            "tool_name": "shell_command",
            "decision": "allow_always",
        },
    )

    missing = client.post(
        "/tools/run-safe-command",
        json={
            "user_id": "u-shell-session",
            "session_id": "sess-a",
            "command": "pwd",
        },
    )
    assert missing.status_code == 200
    assert missing.json()["status"] == "permission_required"

    granted = client.post(
        "/tools/run-safe-command",
        json={
            "user_id": "u-shell-session",
            "session_id": "sess-a",
            "command": "pwd",
            "permission_grants": ["shell_command"],
        },
    )
    assert granted.status_code == 200
    assert granted.json()["status"] == "ok"


def test_shell_allow_always_is_effectively_ask_every_time() -> None:
    client = TestClient(app)
    response = client.post(
        "/permissions/decision",
        json={
            "user_id": "u-shell-effective",
            "tool_name": "shell_command",
            "decision": "allow_always",
        },
    )
    assert response.status_code == 200
    assert response.json()["decision"] == "ask_every_time"


def test_run_safe_command_permission_payload_includes_risk_and_command() -> None:
    # With the hardened policy (shell_command=ask_every_time), a destructive
    # command must come back as a permission request carrying risk + command.
    client = TestClient(app)
    response = client.post(
        "/tools/run-safe-command",
        json={
            "user_id": "u-shell-risk",
            "session_id": "sess-risk",
            "command": "rm -rf /tmp/example",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "permission_required"
    permission = body.get("permission", {})
    assert permission.get("command") == "rm -rf /tmp/example"
    assert permission.get("risk")


def test_run_safe_command_timeout_returns_error() -> None:
    client = TestClient(app)
    response = client.post(
        "/tools/run-safe-command",
        json={
            "user_id": "u-shell-timeout",
            "session_id": "sess-timeout",
            "command": "sleep 2",
            "timeout_seconds": 1,
            "permission_grants": ["shell_command"],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["result"]["ok"] is False
    assert "timed out" in body["result"]["error"].lower()


def test_run_safe_command_audit_event_has_metrics() -> None:
    client = TestClient(app)
    _ = client.post(
        "/tools/run-safe-command",
        json={
            "user_id": "u-shell-audit",
            "session_id": "sess-audit",
            "command": "pwd",
            "permission_grants": ["shell_command"],
        },
    )

    events_resp = client.get("/audit/events", params={"user_id": "u-shell-audit", "limit": 50})
    assert events_resp.status_code == 200
    events = events_resp.json()["events"]
    run_events = [e for e in events if e["event_type"] == "shell_command_run"]
    assert run_events
    latest = run_events[0]
    assert latest["payload"]["command"] == "pwd"
    assert latest["payload"]["risk"] == "low"
    assert isinstance(latest["result"].get("duration_ms"), int)
    assert latest["result"].get("return_code") == 0


def test_mcp_connector_toggle_endpoints() -> None:
    # The registry starts empty now (no built-in defaults): register one first.
    client = TestClient(app)
    created = client.post(
        "/mcp/connectors",
        json={
            "connector_id": "toggle-test",
            "kind": "sse",
            "description": "toggle test connector",
            "config": {"url": "https://example.test/sse"},
        },
    )
    assert created.status_code == 200

    enable = client.post("/mcp/connectors/toggle-test/enable")
    assert enable.status_code == 200
    assert enable.json()["connector"]["enabled"] is True

    disable = client.post("/mcp/connectors/toggle-test/disable")
    assert disable.status_code == 200
    assert disable.json()["connector"]["enabled"] is False

    deleted = client.delete("/mcp/connectors/toggle-test")
    assert deleted.status_code == 200


def test_mcp_connector_upsert_and_delete_endpoints() -> None:
    client = TestClient(app)

    upsert = client.post(
        "/mcp/connectors",
        json={
            "connector_id": "weather-sse-test",
            "kind": "sse",
            "description": "Weather connector",
            "config": {"url": "https://example.com/sse"},
        },
    )
    assert upsert.status_code == 200
    upsert_payload = upsert.json()
    assert upsert_payload["connector"]["connector_id"] == "weather-sse-test"
    assert upsert_payload["connector"]["config"]["url"] == "https://example.com/sse"

    connectors = client.get("/mcp/connectors")
    assert connectors.status_code == 200
    by_id = {c["connector_id"]: c for c in connectors.json()["connectors"]}
    assert "weather-sse-test" in by_id

    deleted = client.delete("/mcp/connectors/weather-sse-test")
    assert deleted.status_code == 200
    assert deleted.json()["connector"]["connector_id"] == "weather-sse-test"

    missing = client.delete("/mcp/connectors/weather-sse-test")
    assert missing.status_code == 404


def test_audit_events_endpoint_returns_records() -> None:
    client = TestClient(app)
    _ = client.post(
        "/chat",
        json={
            "message": "hello",
            "session_id": "s-audit-test",
            "user_id": "u-audit-test",
            "stream": False,
        },
    )

    events_resp = client.get("/audit/events", params={"user_id": "u-audit-test", "limit": 20})
    assert events_resp.status_code == 200
    events = events_resp.json()["events"]
    assert len(events) >= 1
    event_types = {e["event_type"] for e in events}
    assert "chat_request" in event_types


def test_runtime_repairs_incomplete_tool_call_history() -> None:
    user_id = f"u-repair-{uuid.uuid4().hex[:8]}"
    session_id = f"s-repair-{uuid.uuid4().hex[:8]}"
    addr = runtime._memory_address(user_id=user_id, session_id=session_id)

    runtime._memory.replace_history(
        addr,
        [
            {"role": "system", "content": runtime.system_prompt},
            {
                "role": "assistant",
                "content": "Ejecutando herramientas...",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "x", "arguments": "{}"},
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "y", "arguments": "{}"},
                    },
                ],
            },
            {
                "role": "tool",
                "name": "x",
                "tool_call_id": "call_1",
                "content": "ok",
            },
            {"role": "user", "content": "continua"},
        ],
    )

    changed = asyncio.run(
        runtime._sanitize_incomplete_tool_turns(
            addr=addr,
            user_id=user_id,
            session_id=session_id,
        )
    )
    assert changed is True

    repaired = runtime._memory.get_history(addr)
    assert [msg["role"] for msg in repaired] == ["system", "user"]
    assert repaired[-1]["content"] == "continua"


def test_interrupt_accepts_inject_mode() -> None:
    client = TestClient(app)
    suffix = uuid.uuid4().hex[:8]
    response = client.post(
        f"/sessions/u-inject-{suffix}/s-inject-{suffix}/interrupt",
        json={"mode": "inject", "message": "Hazlo sin Whisper."},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "stored"
    assert body["queued_count"] == 1


def test_mid_turn_injection_is_added_after_tool_results() -> None:
    user_id = f"u-inject-history-{uuid.uuid4().hex[:8]}"
    session_id = f"s-inject-history-{uuid.uuid4().hex[:8]}"
    addr = runtime._memory_address(user_id=user_id, session_id=session_id)
    runtime._memory.replace_history(
        addr,
        [
            {"role": "system", "content": runtime.system_prompt},
            {"role": "user", "content": "Resume este video"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_download",
                        "type": "function",
                        "function": {"name": "download_audio", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "name": "download_audio",
                "tool_call_id": "call_download",
                "content": "audio descargado correctamente",
            },
        ],
    )
    session = runtime._get_session_state(user_id, session_id)
    session.active_run = None
    session.mid_turn_inputs.clear()
    session.queued_inputs.clear()
    session.pending_interrupt = None
    runtime.interrupt_session(
        user_id=user_id,
        session_id=session_id,
        mode="inject",
        message="Hazlo sin Whisper.",
    )

    class MemoryAgent:
        async def _aadd(self, role: str, content: str, *, addr: object) -> None:
            await runtime._async_memory.append_history(addr, {"role": role, "content": content})

    asyncio.run(
        runtime._safe_boundary_interrupt_hook(
            user_id=user_id,
            session_id=session_id,
            agent=MemoryAgent(),
            addr=addr,
        )
    )

    history = runtime._memory.get_history(addr)
    assert [msg["role"] for msg in history][-3:] == ["assistant", "tool", "user"]
    assert "[mid_turn_injection]" in history[-1]["content"]
    assert "Hazlo sin Whisper." in history[-1]["content"]


def test_mid_turn_injections_drain_fifo_in_one_user_message() -> None:
    user_id = f"u-inject-fifo-{uuid.uuid4().hex[:8]}"
    session_id = f"s-inject-fifo-{uuid.uuid4().hex[:8]}"
    addr = runtime._memory_address(user_id=user_id, session_id=session_id)
    runtime._memory.replace_history(addr, [{"role": "system", "content": runtime.system_prompt}])
    session = runtime._get_session_state(user_id, session_id)
    session.active_run = None
    session.mid_turn_inputs.clear()
    session.queued_inputs.clear()
    session.pending_interrupt = None
    runtime.interrupt_session(user_id=user_id, session_id=session_id, mode="inject", message="Primera")
    runtime.interrupt_session(user_id=user_id, session_id=session_id, mode="inject", message="Segunda")

    class MemoryAgent:
        async def _aadd(self, role: str, content: str, *, addr: object) -> None:
            await runtime._async_memory.append_history(addr, {"role": role, "content": content})

    asyncio.run(
        runtime._safe_boundary_interrupt_hook(
            user_id=user_id,
            session_id=session_id,
            agent=MemoryAgent(),
            addr=addr,
        )
    )

    history = runtime._memory.get_history(addr)
    user_messages = [msg for msg in history if msg["role"] == "user"]
    assert len(user_messages) == 1
    content = user_messages[0]["content"]
    assert content.index("1. Primera") < content.index("2. Segunda")
    assert session.mid_turn_inputs == []


def test_scheduled_intent_create_update_run_now_and_list_endpoints() -> None:
    client = TestClient(app)
    suffix = uuid.uuid4().hex
    user_id = f"u-automation-api-{suffix}"
    request_id = f"api-test-run-{suffix}"
    create = client.post(
        "/scheduled-intents",
        json={
            "user_id": user_id,
            "title": "Daily briefing",
            "instruction": "Summarize important items.",
            "trigger_at_iso_utc": "2030-01-01T08:00:00Z",
            "target_session_id": "s-auto-api",
            "delivery_mode": "inbox",
            "execution_mode": "notify_only",
            "recurrence_type": "daily",
        },
    )
    assert create.status_code == 200
    intent_id = create.json()["scheduled_intent_id"]

    update = client.post(
        f"/scheduled-intents/{intent_id}/update",
        json={
            "user_id": user_id,
            "title": "Updated briefing",
            "trigger_at_iso_utc": "2030-01-01T09:00:00Z",
            "recurrence_type": "weekly",
        },
    )
    assert update.status_code == 200
    updated = update.json()["scheduled_intent"]
    assert updated["title"] == "Updated briefing"
    assert updated["recurrence_type"] == "weekly"
    assert updated["next_trigger_at"] == "2030-01-01T09:00:00+00:00"

    run_now = client.post(
        f"/scheduled-intents/{intent_id}/run-now",
        json={"user_id": user_id, "request_id": request_id},
    )
    assert run_now.status_code == 200
    assert run_now.json()["run_reason"] == "manual"

    runs = client.get("/scheduled-runs", params={"user_id": user_id, "status": "all"})
    assert runs.status_code == 200
    assert runs.json()["scheduled_runs"]
    assert runs.json()["scheduled_runs"][0]["run_reason"] == "manual"

    listed = client.get("/scheduled-intents", params={"user_id": user_id, "status": "active"})
    assert listed.status_code == 200
    assert any(item["id"] == intent_id for item in listed.json()["scheduled_intents"])


def test_conversation_events_list_and_seen_endpoints() -> None:
    client = TestClient(app)
    suffix = uuid.uuid4().hex
    user_id = f"u-events-api-{suffix}"
    session_id = f"s-events-api-{suffix}"
    event_id = runtime.automation_store.create_conversation_event(
        user_id=user_id,
        session_id=session_id,
        event_type="automation_result",
        source_type="test",
        source_id=None,
        title="Result",
        content="Found 3 relevant items.",
    )

    listed = client.get(
        "/conversation/events",
        params={"user_id": user_id, "session_id": session_id, "status": "pending"},
    )
    assert listed.status_code == 200
    assert listed.json()["events"][0]["id"] == event_id

    seen = client.post(f"/conversation/events/{event_id}/seen", json={"user_id": user_id})
    assert seen.status_code == 200
    assert seen.json()["event_id"] == event_id

    pending = client.get(
        "/conversation/events",
        params={"user_id": user_id, "session_id": session_id, "status": "pending"},
    )
    assert pending.status_code == 200
    assert pending.json()["events"] == []


def test_memory_endpoints_list_read_and_delete() -> None:
    client = TestClient(app)
    user_id = "u-memory-test"
    session_id = "sess-memory-test"

    addr = runtime._memory_address(user_id=user_id, session_id=session_id)
    runtime._memory.append_history(addr, {"role": "user", "content": "remember this"})

    conversations = client.get("/memory/conversations", params={"user_id": user_id, "limit": 500})
    assert conversations.status_code == 200
    items = conversations.json()["conversations"]
    assert any(x["session_id"] == session_id for x in items)

    history = client.get("/memory/history", params={"user_id": user_id, "session_id": session_id})
    assert history.status_code == 200
    assert len(history.json()["messages"]) >= 1

    deleted = client.delete("/memory/history", params={"user_id": user_id, "session_id": session_id})
    assert deleted.status_code == 200
    assert deleted.json()["status"] == "ok"
