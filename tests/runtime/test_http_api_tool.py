from pathlib import Path



from janus.runtime.audit import AuditStore  # noqa: E402
from janus.runtime.mcp_registry import MCPRegistry  # noqa: E402
from janus.runtime.permission_runtime import bind_permission_context  # noqa: E402
from janus.runtime.permissions import PermissionStore  # noqa: E402
from janus.runtime.task_plans import TaskPlanStore  # noqa: E402
from janus.runtime.automations import AutomationStore  # noqa: E402
from janus.runtime.tools import NotesStore, build_tools  # noqa: E402


def _tool_by_name(tools, name: str):
    for item in tools:
        if item.name == name:
            return item
    raise AssertionError(f"Tool '{name}' not found")


def test_http_request_tool_blocks_private_host_by_default(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "runtime.db"

    tools = build_tools(
        notes_store=NotesStore(db_path),
        automation_store=AutomationStore(db_path),
        task_plan_store=TaskPlanStore(db_path),
        mcp_registry=MCPRegistry(),
        permission_store=PermissionStore(db_path),
        audit_store=AuditStore(db_path),
        default_user_id="u1",
        sandbox_dir=sandbox,
        workspace_dir=sandbox,
        skills_dir=sandbox,
    )
    http_tool = _tool_by_name(tools, "http_request_tool")

    with bind_permission_context(user_id="u1", grants={"http_api"}):
        result = http_tool.func(url="http://127.0.0.1:8080", method="GET")

    assert result["ok"] is False
    assert "blocked" in result["error"].lower()


def test_http_request_tool_enforces_allowed_hosts_when_set(tmp_path: Path, monkeypatch) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "runtime.db"

    monkeypatch.setenv("AGENT_HTTP_ALLOWED_HOSTS", "example.com")

    tools = build_tools(
        notes_store=NotesStore(db_path),
        automation_store=AutomationStore(db_path),
        task_plan_store=TaskPlanStore(db_path),
        mcp_registry=MCPRegistry(),
        permission_store=PermissionStore(db_path),
        audit_store=AuditStore(db_path),
        default_user_id="u1",
        sandbox_dir=sandbox,
        workspace_dir=sandbox,
        skills_dir=sandbox,
    )
    http_tool = _tool_by_name(tools, "http_request_tool")

    with bind_permission_context(user_id="u1", grants={"http_api"}):
        result = http_tool.func(url="https://not-allowed.example.org/path", method="GET")

    assert result["ok"] is False
    assert "not in AGENT_HTTP_ALLOWED_HOSTS" in result["error"]

    monkeypatch.delenv("AGENT_HTTP_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("AGENT_HTTP_ALLOW_PRIVATE", raising=False)
