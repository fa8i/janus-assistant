from pathlib import Path



from janus.runtime.agent_settings import AgentSettingsStore  # noqa: E402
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


def _build_test_tools(tmp_path: Path):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "runtime.db"
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / "linux_desktop_ops.md").write_text("# Skill Linux Desktop Ops\n", encoding="utf-8")

    return build_tools(
        notes_store=NotesStore(db_path),
        automation_store=AutomationStore(db_path),
        task_plan_store=TaskPlanStore(db_path),
        mcp_registry=MCPRegistry(),
        permission_store=PermissionStore(db_path),
        audit_store=AuditStore(db_path),
        default_user_id="u1",
        sandbox_dir=sandbox,
        workspace_dir=workspace,
        skills_dir=skills_dir,
        agent_settings_store=AgentSettingsStore(tmp_path / "agent_settings.json"),
    ), workspace


def test_task_plan_tools_create_update_close(tmp_path: Path) -> None:
    tools, _workspace = _build_test_tools(tmp_path)
    create_tool = _tool_by_name(tools, "task_plan_create_tool")
    list_tool = _tool_by_name(tools, "task_plan_list_tool")
    update_tool = _tool_by_name(tools, "task_plan_update_step_tool")
    close_tool = _tool_by_name(tools, "task_plan_close_tool")

    with bind_permission_context(user_id="u1", grants={"planning_manage"}):
        created = create_tool.func(
            goal="Implement phase 1",
            steps_json='["scan workspace", "create scripts", "verify tests"]',
        )
        assert created["ok"] is True
        plan_id = int(created["plan"]["id"])

        listed = list_tool.func(status="active")
        assert listed["ok"] is True
        assert listed["count"] >= 1

        updated = update_tool.func(
            plan_id=plan_id,
            step_index=1,
            step_status="in_progress",
            notes="workspace scanned",
        )
        assert updated["ok"] is True
        assert updated["plan"]["steps"][0]["status"] == "in_progress"

        closed = close_tool.func(plan_id=plan_id, outcome="phase 1 completed")
        assert closed["ok"] is True
        assert closed["plan"]["status"] == "closed"


def test_workspace_overview_tool_scans_workspace(tmp_path: Path) -> None:
    tools, workspace = _build_test_tools(tmp_path)
    (workspace / "src").mkdir(parents=True, exist_ok=True)
    (workspace / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (workspace / "README.md").write_text("hello", encoding="utf-8")

    overview_tool = _tool_by_name(tools, "workspace_overview_tool")
    with bind_permission_context(user_id="u1", grants={"workspace_read"}):
        result = overview_tool.func(relative_path=".", max_entries=50)

    assert result["ok"] is True
    assert any(item.endswith("src/") or item == "src/" for item in result["top_entries"])
    file_paths = {item["path"] for item in result["files_sample"]}
    assert "README.md" in file_paths or "src/app.py" in file_paths


def test_skill_tools_list_and_read(tmp_path: Path) -> None:
    tools, _workspace = _build_test_tools(tmp_path)
    list_tool = _tool_by_name(tools, "skill_list_tool")
    read_tool = _tool_by_name(tools, "skill_read_tool")

    with bind_permission_context(user_id="u1", grants={"workspace_read"}):
        listed = list_tool.func()
        assert listed["ok"] is True
        assert listed["count"] >= 1
        first_name = listed["skills"][0]["name"]

        read = read_tool.func(skill_name=first_name)
        assert read["ok"] is True
        assert "Skill" in read["content"]


def test_skill_write_and_remove_tools(tmp_path: Path) -> None:
    tools, _workspace = _build_test_tools(tmp_path)
    write_tool = _tool_by_name(tools, "skill_write_tool")
    list_tool = _tool_by_name(tools, "skill_list_tool")
    remove_tool = _tool_by_name(tools, "skill_remove_tool")

    with bind_permission_context(user_id="u1", grants={"agent_config", "workspace_read"}):
        written = write_tool.func(skill_name="video_summary", content="# Skill Video Summary\nUse yt pipeline.\n")
        assert written["ok"] is True
        assert written["skill_name"] == "video_summary.md"

        listed = list_tool.func()
        names = {item["name"] for item in listed["skills"]}
        assert "Video Summary" in names

        removed = remove_tool.func(skill_name="video_summary")
        assert removed["ok"] is True
