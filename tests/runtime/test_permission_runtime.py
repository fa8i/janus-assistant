from pathlib import Path

from agentify.core.tool import Tool



from janus.runtime.permission_runtime import (  # noqa: E402
    PermissionDeniedSignal,
    PermissionRequiredSignal,
    bind_permission_context,
    wrap_tool_with_permission,
)
from janus.runtime.audit import AuditStore  # noqa: E402
from janus.runtime.permissions import PermissionStore  # noqa: E402


def test_tool_guard_blocks_without_permission(tmp_path: Path) -> None:
    db_path = tmp_path / "perm.db"
    store = PermissionStore(db_path)

    base_tool = Tool(
        schema={"name": "dummy_tool", "description": "dummy", "parameters": {"type": "object", "properties": {}}},
        func=lambda: {"ok": True, "value": 123},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="shell_command", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants=set()):
            _ = guarded()
    except PermissionRequiredSignal as exc:
        assert exc.scope == "shell_command"
    else:
        raise AssertionError("Expected PermissionRequiredSignal")


def test_tool_guard_allows_with_grant(tmp_path: Path) -> None:
    db_path = tmp_path / "perm2.db"
    store = PermissionStore(db_path)

    base_tool = Tool(
        schema={"name": "dummy_tool", "description": "dummy", "parameters": {"type": "object", "properties": {}}},
        func=lambda: {"ok": True, "value": 456},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="shell_command", permission_store=store)

    with bind_permission_context(user_id="u1", grants={"shell_command"}):
        result = guarded()
    assert "\"value\": 456" in result


def test_low_risk_shell_allowed_without_grant(tmp_path: Path) -> None:
    db_path = tmp_path / "perm-low-shell.db"
    store = PermissionStore(db_path)

    base_tool = Tool(
        schema={"name": "shell", "description": "shell", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True, "value": "ran"},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="shell_command", permission_store=store)

    with bind_permission_context(user_id="u1", grants=set()):
        result = guarded(command="pwd")
    assert '"value": "ran"' in result


def test_medium_risk_shell_requires_grant(tmp_path: Path) -> None:
    db_path = tmp_path / "perm-medium-shell.db"
    store = PermissionStore(db_path)

    base_tool = Tool(
        schema={"name": "shell", "description": "shell", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="shell_command", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants=set()):
            _ = guarded(command="cp -r a b")
    except PermissionRequiredSignal as exc:
        assert exc.scope == "shell_command"
        assert exc.risk == "medium"
    else:
        raise AssertionError("Expected PermissionRequiredSignal")


def test_deny_always_overrides_session_grant(tmp_path: Path) -> None:
    db_path = tmp_path / "perm3.db"
    store = PermissionStore(db_path)
    store.set_decision("u1", "shell_command", "deny_always")

    base_tool = Tool(
        schema={"name": "dummy_tool", "description": "dummy", "parameters": {"type": "object", "properties": {}}},
        func=lambda: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="shell_command", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants={"shell_command"}):
            _ = guarded(command="pwd")
    except PermissionDeniedSignal as exc:
        assert exc.scope == "shell_command"
    else:
        raise AssertionError("Expected PermissionDeniedSignal")


def test_filesystem_write_challenge_includes_risk_and_operation(tmp_path: Path) -> None:
    db_path = tmp_path / "perm4.db"
    store = PermissionStore(db_path, default_policies={"filesystem_write": "ask_every_time"})

    base_tool = Tool(
        schema={"name": "copy_directory_tool", "description": "copy", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="filesystem_write", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants=set()):
            _ = guarded(source_path="src", destination_path="dst", overwrite=True)
    except PermissionRequiredSignal as exc:
        assert exc.scope == "filesystem_write"
        assert exc.risk == "high"
        assert isinstance(exc.command, str)
        assert "copy directory" in exc.command
    else:
        raise AssertionError("Expected PermissionRequiredSignal")


def test_filesystem_operation_records_audit_metrics(tmp_path: Path) -> None:
    db_path = tmp_path / "perm5.db"
    perm_store = PermissionStore(db_path)
    audit_store = AuditStore(db_path)

    base_tool = Tool(
        schema={"name": "sync_directory_tool", "description": "sync", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True, "copied": 2, "updated": 1, "deleted": 0},
    )
    guarded = wrap_tool_with_permission(
        tool=base_tool,
        scope="filesystem_write",
        permission_store=perm_store,
        audit_store=audit_store,
    )

    with bind_permission_context(user_id="u1", session_id="s1", grants={"filesystem_write"}):
        result = guarded(source_path="src", destination_path="dst", delete_extra=False)
    assert "\"ok\": true" in result

    events = audit_store.list_events(user_id="u1", limit=20)
    fs_events = [e for e in events if e["event_type"] == "filesystem_operation_run"]
    assert fs_events
    latest = fs_events[0]
    assert latest["payload"]["tool_name"] == "sync_directory_tool"
    assert isinstance(latest["result"].get("duration_ms"), int)
    assert latest["result"].get("copied") == 2


def test_http_api_permission_includes_request_and_risk(tmp_path: Path) -> None:
    db_path = tmp_path / "perm6.db"
    store = PermissionStore(db_path, default_policies={"http_api": "ask_every_time"})

    base_tool = Tool(
        schema={"name": "http_request_tool", "description": "http", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="http_api", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants=set()):
            _ = guarded(url="https://api.example.com/v1/data", method="POST")
    except PermissionRequiredSignal as exc:
        assert exc.scope == "http_api"
        assert exc.risk == "high"
        assert "HTTP POST" in str(exc.command)
    else:
        raise AssertionError("Expected PermissionRequiredSignal")


def test_script_execute_permission_includes_operation_and_risk(tmp_path: Path) -> None:
    db_path = tmp_path / "perm7.db"
    store = PermissionStore(db_path, default_policies={"script_execute": "ask_every_time"})

    base_tool = Tool(
        schema={"name": "run_script_tool", "description": "script", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="script_execute", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants=set()):
            _ = guarded(script_path="scripts/hello.py", interpreter="python3")
    except PermissionRequiredSignal as exc:
        assert exc.scope == "script_execute"
        assert exc.risk == "medium"
        assert "run script" in str(exc.command)
    else:
        raise AssertionError("Expected PermissionRequiredSignal")


def test_agent_config_permission_includes_operation_and_risk(tmp_path: Path) -> None:
    db_path = tmp_path / "perm8.db"
    store = PermissionStore(db_path, default_policies={"agent_config": "ask_every_time"})

    base_tool = Tool(
        schema={"name": "agent_config_set_tool", "description": "config", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="agent_config", permission_store=store)

    try:
        with bind_permission_context(user_id="u1", grants=set()):
            _ = guarded(key="AGENT_HTTP_ALLOW_PRIVATE", value_json="true")
    except PermissionRequiredSignal as exc:
        assert exc.scope == "agent_config"
        assert exc.risk == "high"
        assert "set agent setting" in str(exc.command)
    else:
        raise AssertionError("Expected PermissionRequiredSignal")


def test_subagent_spawn_allowed_by_default(tmp_path: Path) -> None:
    db_path = tmp_path / "perm9.db"
    store = PermissionStore(db_path)

    base_tool = Tool(
        schema={"name": "spawn_subagent", "description": "delegate", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    guarded = wrap_tool_with_permission(tool=base_tool, scope="subagent_spawn", permission_store=store)

    with bind_permission_context(user_id="u1", grants=set()):
        result = guarded(role_name="Researcher", instructions="do x")
    assert '"ok": true' in result
