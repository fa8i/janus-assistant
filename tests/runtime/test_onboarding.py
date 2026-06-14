

from janus.runtime.mcp_registry import MCPConnector, MCPRegistry  # noqa: E402
from janus.cli.commands.onboard import read_env_values, update_env_file  # noqa: E402


def test_update_env_file_replaces_and_appends(tmp_path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# comment kept\nAGENT_PROVIDER=deepseek\nOPENAI_API_KEY = \"\"\n",
        encoding="utf-8",
    )
    update_env_file(env_path, {"AGENT_PROVIDER": "openai", "NEW_KEY": "value"})
    content = env_path.read_text(encoding="utf-8")
    assert "# comment kept" in content
    assert "AGENT_PROVIDER=openai" in content
    assert "NEW_KEY=value" in content
    # untouched keys keep their original line
    assert 'OPENAI_API_KEY = ""' in content


def test_read_env_values_strips_quotes(tmp_path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text('A="x"\nB = \'y\'\n# C=z\n', encoding="utf-8")
    values = read_env_values(env_path)
    assert values == {"A": "x", "B": "y"}


def test_resolve_stdio_command_relocates_foreign_absolute_path(tmp_path) -> None:
    data_dir = tmp_path / "data"
    bin_dir = data_dir / "integrations" / "mcp" / "demo" / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    local_bin = bin_dir / "demo-mcp"
    local_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    registry = MCPRegistry(store_path=data_dir / "mcp_connectors.json")
    connector = MCPConnector(
        connector_id="demo",
        kind="stdio",
        description="demo",
        enabled=True,
        status="enabled",
        config={
            "command": "/opt/janus/services/agent-runtime/data/"
            "integrations/mcp/demo/node_modules/.bin/demo-mcp"
        },
    )
    assert registry.resolve_stdio_command(connector) == str(local_bin)


def test_resolve_stdio_command_keeps_existing_absolute_path(tmp_path) -> None:
    existing = tmp_path / "tool"
    existing.write_text("#!/bin/sh\n", encoding="utf-8")
    registry = MCPRegistry(store_path=tmp_path / "mcp_connectors.json")
    connector = MCPConnector(
        connector_id="demo",
        kind="stdio",
        description="demo",
        enabled=True,
        status="enabled",
        config={"command": str(existing)},
    )
    assert registry.resolve_stdio_command(connector) == str(existing)


def test_build_stdio_env_skips_empty_and_expands(monkeypatch) -> None:
    monkeypatch.setenv("REAL_TOKEN", "secret-value")
    monkeypatch.setenv("SOURCE_VAR", "expanded")
    registry = MCPRegistry(store_path=None)
    env = registry._build_stdio_env(
        {
            "env": {"REAL_TOKEN": "", "OTHER": "${SOURCE_VAR}"},
            "env_hints": ["REAL_TOKEN", "MISSING_HINT"],
        }
    )
    # empty config value must not shadow the real environment value
    assert env["REAL_TOKEN"] == "secret-value"
    assert env["OTHER"] == "expanded"
    assert env["MCP_MISSING_ENV_HINTS"] == "MISSING_HINT"
