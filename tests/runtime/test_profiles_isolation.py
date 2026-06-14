"""Product isolation guarantees: profiles, fresh homes, headless, secrets."""

import argparse
import json
import os
import stat
import urllib.request
from pathlib import Path

import pytest

from janus import paths
from janus.cli.commands import onboard
from janus.cli.commands.telegram import cmd_telegram_doctor
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry


@pytest.fixture(autouse=True)
def _restore_paths():
    yield
    paths.reset_cached_paths()


def _make_fake_personal_home(root: Path) -> Path:
    """A checkout-shaped home full of 'personal' config (fake secrets)."""
    home = root / "personal-checkout"
    (home / "services" / "agent-runtime" / "data").mkdir(parents=True)
    (home / "pyproject.toml").write_text("[project]\nname='janus-assistant'\n", encoding="utf-8")
    (home / ".env").write_text(
        "DEEPSEEK_API_KEY=sk-fake-personal-key\nTELEGRAM_BOT_TOKEN=1234:fake\n",
        encoding="utf-8",
    )
    store = home / "services" / "agent-runtime" / "data" / "mcp_connectors.json"
    store.write_text(json.dumps([
        {
            "connector_id": "personal-secret-connector",
            "kind": "stdio",
            "description": "personal",
            "enabled": True,
            "status": "enabled",
            "config": {"command": "x", "env": {"PERSONAL_TOKEN": "super-secret"}},
        }
    ]), encoding="utf-8")
    (home / "services" / "agent-runtime" / "data" / "runtime.db").write_text("", encoding="utf-8")
    return home


def test_fresh_home_never_reads_personal_config(monkeypatch, tmp_path):
    personal = _make_fake_personal_home(tmp_path)
    clean = tmp_path / "clean-home"

    # Personal home is clearly detected as configured...
    info = paths.detect_existing_config(personal)
    assert info["looks_configured"]
    assert info["env_keys_set"] == 2
    assert info["connectors_enabled"] == 1
    # ...but the detection summary never carries secret values.
    assert "super-secret" not in json.dumps(info)
    assert "sk-fake-personal-key" not in json.dumps(info)

    # A fresh JANUS_HOME sees nothing of it.
    monkeypatch.setenv("JANUS_HOME", str(clean))
    paths.reset_cached_paths()
    assert paths.janus_home() == clean.resolve()
    assert paths.detect_existing_config()["looks_configured"] is False
    assert onboard.read_env_values(paths.env_file()) == {}

    registry = MCPRegistry(store_path=paths.mcp_store_path())
    ids = {s["connector_id"] for s in mcp_catalog.all_connector_states(registry)}
    assert "personal-secret-connector" not in ids
    assert ids == set(mcp_catalog.CATALOG.keys())


def test_profiles_do_not_contaminate_each_other(monkeypatch, tmp_path):
    monkeypatch.delenv("JANUS_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    paths.reset_cached_paths()

    home_a = paths.create_profile("alpha", activate=True)
    assert paths.janus_home() == home_a
    onboard.update_env_file(paths.env_file(), {"OPENAI_API_KEY": "sk-alpha-fake"})

    home_b = paths.create_profile("beta", activate=True)
    paths.reset_cached_paths()
    assert paths.janus_home() == home_b
    assert paths.active_profile_name() == "beta"
    # beta is pristine: nothing leaked from alpha
    assert onboard.read_env_values(paths.env_file()) == {}
    assert not (home_b / ".env").exists() or "alpha" not in (home_b / ".env").read_text()

    # switching back retrieves alpha untouched
    paths.set_active_profile("alpha")
    assert onboard.read_env_values(paths.env_file())["OPENAI_API_KEY"] == "sk-alpha-fake"

    # unregistering never deletes data
    removed_home = paths.remove_profile("alpha")
    assert removed_home == home_a
    assert (home_a / ".env").exists()


def test_catalog_entries_are_complete_and_secret_free():
    import re

    dump = json.dumps({k: {kk: str(vv) for kk, vv in v.items()} for k, v in mcp_catalog.CATALOG.items()})
    for catalog_id, spec in mcp_catalog.CATALOG.items():
        assert spec["category"] in mcp_catalog.CATEGORIES, catalog_id
        assert spec.get("description_en") and spec.get("description_es"), catalog_id
        assert "auth" in spec, catalog_id
        for item in spec.get("env", []):
            # env entries declare metadata only — never credential values
            assert set(item.keys()) <= {"name", "required", "secret", "hint", "default"}, catalog_id
            # a suggested default (e.g. the iCloud CalDAV URL) must never sit on a secret
            assert not (item.get("default") and item.get("secret")), catalog_id
        config = mcp_catalog.build_default_config(catalog_id)
        assert "env" not in config, f"{catalog_id} must not inline credentials"
        assert mcp_catalog.auth_summary(catalog_id) is not None
    # no realistic secret material in the catalog itself (hints like "xoxb-..." are fine)
    secret_pattern = re.compile(
        r"sk-[A-Za-z0-9]{20,}|xoxb-[0-9A-Za-z-]{20,}|AIza[0-9A-Za-z_-]{30,}|ghp_[A-Za-z0-9]{30,}"
    )
    assert not secret_pattern.search(dump)


def test_unconfigured_connectors_visible_without_secrets(tmp_path):
    registry = MCPRegistry(store_path=tmp_path / "mcp.json")
    states = mcp_catalog.all_connector_states(registry, env={})
    by_id = {s["connector_id"]: s for s in states}
    assert by_id["github"]["state"] in {"available"}
    assert by_id["github"]["missing_env"] == ["GITHUB_PERSONAL_ACCESS_TOKEN"]
    assert by_id["notion"]["missing_env"] == ["NOTION_TOKEN"]
    # states expose variable NAMES, never values
    assert all(isinstance(v, str) for s in states for v in s["missing_env"])


def test_headless_mode_never_opens_browser(monkeypatch, capsys):
    monkeypatch.setenv("JANUS_HEADLESS", "1")
    assert paths.is_headless() is True

    def _boom(*_a, **_k):  # pragma: no cover - must not be called
        raise AssertionError("webbrowser.open must not be called in headless mode")

    monkeypatch.setattr(onboard.webbrowser, "open", _boom)
    monkeypatch.setattr(onboard, "_HEADLESS", True)
    onboard._offer_url("https://example.test/auth")
    out = capsys.readouterr().out
    assert "https://example.test/auth" in out

    monkeypatch.setenv("JANUS_HEADLESS", "0")
    assert paths.is_headless() is False


def test_telegram_doctor_without_token_makes_no_network_calls(monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_API_KEY", raising=False)

    def _no_net(*_a, **_k):  # pragma: no cover - must not be called
        raise AssertionError("network access without explicit token")

    monkeypatch.setattr(urllib.request, "urlopen", _no_net)
    code = cmd_telegram_doctor(argparse.Namespace(host="127.0.0.1", port=1))
    assert code == 2
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().out


def test_env_file_gets_owner_only_permissions(tmp_path):
    env_path = tmp_path / ".env"
    onboard.update_env_file(env_path, {"A_KEY": "value"})
    mode = stat.S_IMODE(os.stat(env_path).st_mode)
    assert mode == 0o600
