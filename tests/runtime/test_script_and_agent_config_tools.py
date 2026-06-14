import json
from pathlib import Path



from janus.runtime.audit import AuditStore  # noqa: E402
from janus.runtime.agent_settings import AgentSettingsStore  # noqa: E402
from janus.runtime.mcp_registry import MCPRegistry  # noqa: E402
from janus.runtime.model_defaults import DEFAULT_AGENT_MODEL, DEFAULT_AGENT_PROVIDER  # noqa: E402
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


def test_create_and_run_script_tools(tmp_path: Path) -> None:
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
    create_tool = _tool_by_name(tools, "create_script_tool")
    run_tool = _tool_by_name(tools, "run_script_tool")

    with bind_permission_context(user_id="u1", grants={"filesystem_write", "script_execute"}):
        created = create_tool.func(
            script_path="scripts/hello.py",
            content="print('hello from script')\n",
            executable=True,
        )
        assert created["ok"] is True

        executed = run_tool.func(script_path="scripts/hello.py", interpreter="python3")
        assert executed["ok"] is True
        assert "hello from script" in executed["stdout"]


def test_mcp_connector_agent_config_tools(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "runtime.db"
    mcp_store = tmp_path / "mcp_connectors.json"

    tools = build_tools(
        notes_store=NotesStore(db_path),
        automation_store=AutomationStore(db_path),
        task_plan_store=TaskPlanStore(db_path),
        mcp_registry=MCPRegistry(store_path=mcp_store),
        permission_store=PermissionStore(db_path),
        audit_store=AuditStore(db_path),
        default_user_id="u1",
        sandbox_dir=sandbox,
        workspace_dir=sandbox,
        skills_dir=sandbox,
    )
    upsert_tool = _tool_by_name(tools, "mcp_connector_upsert_tool")
    list_tool = _tool_by_name(tools, "mcp_connectors_list_tool")
    remove_tool = _tool_by_name(tools, "mcp_connector_remove_tool")

    with bind_permission_context(user_id="u1", grants={"agent_config", "integration_manage", "mcp_proxy"}):
        upserted = upsert_tool.func(
            connector_id="weather-sse",
            kind="sse",
            description="Weather connector",
            config_json='{"url":"https://example.com/sse"}',
        )
        assert upserted["ok"] is True

        listed = list_tool.func()
        assert listed["ok"] is True
        ids = {item["connector_id"] for item in listed["connectors"]}
        assert "weather-sse" in ids

        removed = remove_tool.func(connector_id="weather-sse")
        assert removed["ok"] is True


def test_mcp_set_credentials_tool(tmp_path: Path, monkeypatch) -> None:
    import os
    import stat
    from janus import paths

    monkeypatch.setenv("JANUS_HOME", str(tmp_path / "home"))
    for var in ("CALDAV_BASE_URL", "CALDAV_USERNAME", "CALDAV_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "runtime.db"

    tools = build_tools(
        notes_store=NotesStore(db_path),
        automation_store=AutomationStore(db_path),
        task_plan_store=TaskPlanStore(db_path),
        mcp_registry=MCPRegistry(store_path=tmp_path / "mcp_connectors.json"),
        permission_store=PermissionStore(db_path),
        audit_store=AuditStore(db_path),
        default_user_id="u1",
        sandbox_dir=sandbox,
        workspace_dir=sandbox,
        skills_dir=sandbox,
    )
    set_creds = _tool_by_name(tools, "mcp_connector_set_credentials_tool")

    with bind_permission_context(user_id="u1", grants={"integration_manage"}):
        # unknown var names are rejected wholesale (no arbitrary env injection)
        bad = set_creds.func(connector_id="icloud-caldav", values_json='{"PATH":"/evil"}')
        assert bad["ok"] is False and "Unknown" in bad["error"]

        secret = "abcd-efgh-ijkl-mnop"
        ok = set_creds.func(
            connector_id="icloud-caldav",
            values_json='{"CALDAV_USERNAME":"me@example.com","CALDAV_PASSWORD":"' + secret + '"}',
        )
        assert ok["ok"] is True
        assert set(ok["set"]) == {"CALDAV_USERNAME", "CALDAV_PASSWORD"}
        assert ok["secret"] == ["CALDAV_PASSWORD"]
        # the result NEVER echoes the secret value
        assert secret not in json.dumps(ok)

    # applied live to os.environ and persisted to the hardened .env
    assert os.environ["CALDAV_PASSWORD"] == secret
    env_file = paths.env_file()
    assert f"CALDAV_PASSWORD={secret}" in env_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600


def test_agent_config_tools_update_http_policy(tmp_path: Path, monkeypatch) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "runtime.db"
    settings_store = AgentSettingsStore(tmp_path / "agent_settings.json")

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
        agent_settings_store=settings_store,
        agent_provider=DEFAULT_AGENT_PROVIDER,
        agent_model_name=DEFAULT_AGENT_MODEL,
    )
    get_tool = _tool_by_name(tools, "agent_config_get_tool")
    set_tool = _tool_by_name(tools, "agent_config_set_tool")
    http_tool = _tool_by_name(tools, "http_request_tool")

    with bind_permission_context(user_id="u1", grants={"agent_config", "http_api"}):
        before = get_tool.func()
        assert before["ok"] is True
        assert before["settings"]["_runtime_current"]["AGENT_PROVIDER"] == DEFAULT_AGENT_PROVIDER
        assert before["settings"]["_runtime_current"]["AGENT_MODEL"] == DEFAULT_AGENT_MODEL

        denied = set_tool.func(key="AGENT_HTTP_ALLOW_PRIVATE", value_json="true")
        assert denied["ok"] is False

        changed = set_tool.func(
            key="AGENT_HTTP_ALLOW_PRIVATE",
            value_json="true",
            confirmation_phrase="I_UNDERSTAND",
        )
        assert changed["ok"] is True

        localhost_result = http_tool.func(url="http://127.0.0.1:9", method="GET")
        if localhost_result.get("ok") is False:
            assert "blocked" not in str(localhost_result.get("error", "")).lower()

    monkeypatch.delenv("AGENT_HTTP_ALLOW_PRIVATE", raising=False)
