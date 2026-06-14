from pathlib import Path



from janus.runtime.mcp_registry import MCPRegistry  # noqa: E402
from janus.runtime.audit import AuditStore  # noqa: E402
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


def test_fs_find_tool_lists_matches(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    (sandbox / "docs").mkdir(parents=True, exist_ok=True)
    (sandbox / "docs" / "a.txt").write_text("a", encoding="utf-8")
    (sandbox / "docs" / "b.md").write_text("b", encoding="utf-8")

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
    find_tool = _tool_by_name(tools, "fs_find_tool")

    with bind_permission_context(user_id="u1", grants={"filesystem_list"}):
        result = find_tool.func(directory_path=str(sandbox / "docs"), pattern="*.txt")

    assert result["ok"] is True
    assert result["total"] == 1
    assert result["resultados"][0]["path"] == "a.txt"


def test_copy_move_and_sync_tools_work(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    src = sandbox / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "file1.txt").write_text("hello", encoding="utf-8")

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
    copy_tool = _tool_by_name(tools, "fs_copy_tool")
    move_tool = _tool_by_name(tools, "fs_move_tool")
    sync_tool = _tool_by_name(tools, "sync_directory_tool")

    with bind_permission_context(user_id="u1", grants={"filesystem_write"}):
        copied = copy_tool.func(source_path=str(src), destination_path=str(sandbox / "dst"))
        assert copied["ok"] is True
        assert (sandbox / "dst" / "file1.txt").exists()

        moved = move_tool.func(
            source_path=str(sandbox / "dst" / "file1.txt"),
            destination_path=str(sandbox / "dst" / "file2.txt"),
        )
        assert moved["ok"] is True
        assert (sandbox / "dst" / "file2.txt").exists()

        (src / "file3.txt").write_text("sync", encoding="utf-8")
        synced = sync_tool.func(source_path="src", destination_path="dst", delete_extra=False)
        assert synced["ok"] is True
        assert (sandbox / "dst" / "file3.txt").exists()
