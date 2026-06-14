from pathlib import Path

import pytest

from janus import paths
from janus.i18n import get_lang, set_lang, t
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry


@pytest.fixture(autouse=True)
def _reset_paths_cache():
    paths.reset_cached_paths()
    yield
    paths.reset_cached_paths()


def test_janus_home_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    paths.reset_cached_paths()
    assert paths.janus_home() == tmp_path.resolve()
    assert not paths.is_checkout_mode()
    assert paths.data_dir() == tmp_path.resolve() / "data"


def test_checkout_mode_layout(monkeypatch):
    repo = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("JANUS_HOME", str(repo))
    paths.reset_cached_paths()
    assert paths.is_checkout_mode()
    assert paths.data_dir() == repo / "services" / "agent-runtime" / "data"
    assert paths.prompts_dir() == repo / "docs" / "personal_assistant_mvp"
    assert paths.skills_dir() == repo / "SKILLS"


def test_seed_defaults_populates_fresh_home(tmp_path):
    paths.seed_defaults(tmp_path)
    assert (tmp_path / "prompts" / "SYSTEM_PROMPT.md").exists()
    assert (tmp_path / "prompts" / "USER.md").exists()
    assert (tmp_path / "config" / "permission_policy.json").exists()
    assert (tmp_path / "skills").is_dir()
    # never overwrites existing files
    marker = tmp_path / "prompts" / "USER.md"
    marker.write_text("custom", encoding="utf-8")
    paths.seed_defaults(tmp_path)
    assert marker.read_text(encoding="utf-8") == "custom"


def test_packaged_defaults_contain_no_personal_data():
    defaults = Path(paths.PACKAGE_ROOT) / "_defaults"
    for md in defaults.rglob("*.md"):
        content = md.read_text(encoding="utf-8").lower()
        assert "fabian" not in content, f"personal data leaked into {md}"


def test_i18n_resolution(monkeypatch):
    monkeypatch.delenv("JANUS_LANG", raising=False)
    set_lang("es")
    assert get_lang() == "es"
    assert t("hello", "hola") == "hola"
    monkeypatch.setenv("JANUS_LANG", "en")
    assert get_lang() == "en"
    assert t("hello", "hola") == "hello"
    assert t("hi {name}", "hola {name}", name="x") == "hi x"
    set_lang(None)


def test_catalog_default_configs_are_portable():
    for catalog_id, spec in mcp_catalog.CATALOG.items():
        config = mcp_catalog.build_default_config(catalog_id)
        if spec["kind"] == "stdio":
            # bare command names: resolved at spawn time, never absolute paths
            assert not Path(config["command"]).is_absolute()
            required = [e["name"] for e in spec.get("env", []) if e.get("required")]
            for name in required:
                assert name in config.get("env_hints", [])
            # secrets never inline in the template
            assert "env" not in config
        else:
            assert "url" in config


def test_connector_state_lifecycle(monkeypatch, tmp_path):
    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    paths.reset_cached_paths()
    registry = MCPRegistry(store_path=tmp_path / "data" / "mcp_connectors.json")

    state = mcp_catalog.connector_state("brave-search", registry)
    assert state["state"] == "available"
    assert not state["registered"]

    registry.upsert(
        connector_id="brave-search",
        kind="stdio",
        description="test",
        config=mcp_catalog.build_default_config("brave-search"),
    )
    registry.enable("brave-search")

    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    state = mcp_catalog.connector_state("brave-search", registry, env={})
    assert state["state"] == "needs_install"  # binary not installed in tmp home

    # simulate installation
    bin_dir = tmp_path / "data" / "integrations" / "mcp" / "brave-search" / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "brave-search-mcp-server").write_text("#!/bin/sh\n", encoding="utf-8")

    state = mcp_catalog.connector_state("brave-search", registry, env={})
    assert state["state"] == "needs_credentials"
    assert state["missing_env"] == ["BRAVE_API_KEY"]

    state = mcp_catalog.connector_state("brave-search", registry, env={"BRAVE_API_KEY": "x"})
    assert state["state"] == "ready"

    registry.disable("brave-search")
    state = mcp_catalog.connector_state("brave-search", registry, env={"BRAVE_API_KEY": "x"})
    assert state["state"] == "disabled"
