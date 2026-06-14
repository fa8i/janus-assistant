import sys
from pathlib import Path
import textwrap



from janus.runtime.mcp_registry import MCPRegistry  # noqa: E402


def test_mcp_registry_upsert_remove_and_persist(tmp_path: Path) -> None:
    store_path = tmp_path / "mcp_connectors.json"
    registry = MCPRegistry(store_path=store_path)

    created = registry.upsert(
        connector_id="weather-sse",
        kind="sse",
        description="Weather connector",
        config={"url": "https://example.com/sse"},
    )
    assert created["connector_id"] == "weather-sse"
    assert store_path.exists()

    reloaded = MCPRegistry(store_path=store_path)
    connectors = {c["connector_id"]: c for c in reloaded.list_connectors()}
    assert "weather-sse" in connectors
    assert connectors["weather-sse"]["kind"] == "sse"

    deleted = reloaded.remove("weather-sse")
    assert deleted["connector_id"] == "weather-sse"
    connectors_after = {c["connector_id"]: c for c in reloaded.list_connectors()}
    assert "weather-sse" not in connectors_after


def test_mcp_registry_invokes_stdio_connector(tmp_path: Path) -> None:
    server = tmp_path / "fake_mcp_server.py"
    server.write_text(
        textwrap.dedent(
            """
            import json
            import sys

            for line in sys.stdin:
                msg = json.loads(line)
                method = msg.get("method")
                if method == "initialize":
                    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"fake","version":"1"}}}), flush=True)
                elif method == "notifications/initialized":
                    continue
                elif method == "tools/list":
                    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"tools":[{"name":"echo","description":"Echo","inputSchema":{"type":"object"}}]}}), flush=True)
                elif method == "tools/call":
                    params = msg.get("params", {})
                    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"content":[{"type":"text","text":json.dumps(params)}]}}), flush=True)
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )

    registry = MCPRegistry(store_path=tmp_path / "mcp_connectors.json")
    registry.upsert(
        connector_id="fake-stdio",
        kind="stdio",
        description="Fake stdio MCP",
        config={"command": sys.executable, "args": [str(server)], "timeout_seconds": 5},
    )
    registry.enable("fake-stdio")

    listed = registry.invoke(connector_id="fake-stdio", action="tools/list", payload="", sandbox_dir=tmp_path)
    assert listed["ok"] is True
    assert listed["result"]["tools"][0]["name"] == "echo"

    called = registry.invoke(
        connector_id="fake-stdio",
        action="tools/call",
        payload='{"name":"echo","arguments":{"text":"hello"}}',
        sandbox_dir=tmp_path,
    )
    assert called["ok"] is True
    assert "hello" in called["result"]["content"][0]["text"]
