"""Regression tests for the onboarding error-report fixes."""

from pathlib import Path

import pytest

from janus import paths
from janus.cli import auth_flows
from janus.cli.commands import onboard
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry


@pytest.fixture(autouse=True)
def _restore_paths():
    yield
    paths.reset_cached_paths()


def test_registry_starts_empty_without_legacy_builtins(tmp_path):
    registry = MCPRegistry(store_path=tmp_path / "mcp.json")
    assert registry.list_connectors() == []
    # the old broken built-in must be gone for good
    with pytest.raises(KeyError):
        registry.get("filesystem-local")


def test_filesystem_default_config_creates_sandbox(monkeypatch, tmp_path):
    monkeypatch.setenv("JANUS_HOME", str(tmp_path / "home"))
    paths.reset_cached_paths()
    config = mcp_catalog.build_default_config("filesystem-local")
    sandbox = Path(config["args"][0])
    assert sandbox.is_dir()
    assert config["command"] == "mcp-server-filesystem"


def test_find_free_port_skips_busy_port():
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy = sock.getsockname()[1]
        assert onboard.port_in_use("127.0.0.1", busy)
        free = onboard.find_free_port("127.0.0.1", busy)
        assert free != busy
        assert not onboard.port_in_use("127.0.0.1", free)


def test_microsoft_device_flow_happy_path(monkeypatch, capsys):
    responses = iter([
        {  # devicecode
            "device_code": "dev-123",
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://microsoft.com/devicelogin",
            "interval": 0,
            "expires_in": 60,
        },
        {"error": "authorization_pending"},
        {"refresh_token": "rt-fake-token", "access_token": "at"},
    ])
    monkeypatch.setattr(auth_flows, "_post_form", lambda *a, **k: next(responses))
    monkeypatch.setattr(auth_flows.time, "sleep", lambda *_: None)

    result = auth_flows.microsoft_device_flow("client-id", "consumers")
    assert result == {"ok": True, "refresh_token": "rt-fake-token"}
    out = capsys.readouterr().out
    assert "ABCD-EFGH" in out and "devicelogin" in out
    # tokens are never printed
    assert "rt-fake-token" not in out


def test_microsoft_device_flow_propagates_provider_error(monkeypatch):
    responses = iter([
        {"device_code": "dev", "user_code": "X", "verification_uri": "u", "interval": 0, "expires_in": 60},
        {"error": "invalid_client", "error_description": "public client flows disabled"},
    ])
    monkeypatch.setattr(auth_flows, "_post_form", lambda *a, **k: next(responses))
    monkeypatch.setattr(auth_flows.time, "sleep", lambda *_: None)
    result = auth_flows.microsoft_device_flow("client-id")
    assert result["ok"] is False
    assert "public client flows" in result["error"]


def test_outlook_and_gmail_have_guided_setup():
    outlook_auth = mcp_catalog.CATALOG["outlook-mail"]["auth"]
    assert outlook_auth["device_flow"] == "microsoft"
    assert "OUTLOOK_REFRESH_TOKEN" in outlook_auth["flow_provided"]
    assert len(outlook_auth["setup_steps_en"]) >= 5
    assert len(outlook_auth["setup_steps_es"]) == len(outlook_auth["setup_steps_en"])

    gmail_auth = mcp_catalog.CATALOG["gmail"]["auth"]
    assert gmail_auth["keys_path"].endswith("gcp-oauth.keys.json")
    assert gmail_auth["check_path"].endswith("credentials.json")
    assert len(gmail_auth["setup_steps_en"]) >= 4
    # the Google 'Testing mode' 403 must be explained both in the steps and
    # in the troubleshooting note shown when the auth run fails
    assert any("403" in step for step in gmail_auth["setup_steps_en"])
    assert "403" in gmail_auth["troubleshoot_en"]
    assert "Test user" in gmail_auth["troubleshoot_en"]
    assert gmail_auth["troubleshoot_es"]


def test_google_calendar_and_gdrive_have_guided_setup():
    for cid in ("google-calendar", "gdrive"):
        auth = mcp_catalog.CATALOG[cid]["auth"]
        assert auth["type"] == "oauth_local", cid
        assert auth["keys_path"].endswith("gcp-oauth.keys.json"), cid
        assert "npx " in auth["setup_command"], cid
        assert len(auth["setup_steps_en"]) >= 4, cid
        assert len(auth["setup_steps_es"]) == len(auth["setup_steps_en"]), cid
        assert "403" in auth["troubleshoot_en"], cid
        # env vars are provided by the keys flow, never prompted manually
        env_from_keys = auth["env_from_keys"]
        for var in auth["flow_provided"]:
            assert var in env_from_keys, (cid, var)
    # gdrive's auth needs its env vars inline (default keyfile path is broken)
    # and has a random callback port, so the SSH-tunnel option must not show
    gdrive_auth = mcp_catalog.CATALOG["gdrive"]["auth"]
    assert gdrive_auth["setup_command"].startswith("GDRIVE_OAUTH_PATH=")
    assert "callback_port" not in gdrive_auth
    # gmail's callback is fixed at 3000, so the tunnel option applies there
    assert mcp_catalog.CATALOG["gmail"]["auth"]["callback_port"] == 3000


def test_apply_env_from_keys_exports_expanded_paths(monkeypatch, tmp_path):
    from janus.cli.commands import onboard

    written = {}
    monkeypatch.setattr(onboard, "_apply_env", lambda updates: written.update(updates))
    onboard._apply_env_from_keys({"env_from_keys": {"GOOGLE_OAUTH_CREDENTIALS": "~/.x/keys.json"}})
    assert written["GOOGLE_OAUTH_CREDENTIALS"].startswith("/")
    assert written["GOOGLE_OAUTH_CREDENTIALS"].endswith(".x/keys.json")


def test_default_system_prompt_is_generic_and_keeps_invariants():
    from pathlib import Path

    from janus import paths as jpaths

    text = (Path(jpaths.PACKAGE_ROOT) / "_defaults" / "prompts" / "SYSTEM_PROMPT.md").read_text(encoding="utf-8")
    assert "fabian" not in text.lower()
    # critical invariants survive rewrites
    assert "HEARTBEAT_OK" in text
    assert "system-reminder" in text
    assert "janus restart" in text  # never self-restart rule
    assert "skill_read_tool" in text
    # token budget: keep it lean
    assert len(text) < 7000, f"default prompt grew too large ({len(text)} chars)"


def test_memory_connector_is_demoted_with_honest_description():
    spec = mcp_catalog.CATALOG["memory"]
    assert spec["recommended"] is False
    assert "empt" in spec["description_en"].lower()  # 'starts empty'
    assert "nativa" in spec["description_es"] or "built-in" in spec["description_en"]
