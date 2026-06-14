"""Runtime lifecycle (pidfile/stop) and Gmail-path UX regressions."""

import argparse
import os

import pytest

from janus import paths
from janus.cli.commands import onboard, serve
from janus.cli.commands.mcp import cmd_mcp_test
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("JANUS_HOME", str(tmp_path / "home"))
    paths.reset_cached_paths()
    yield
    paths.reset_cached_paths()


# --- pidfile -----------------------------------------------------------------

def test_runtime_pid_none_without_pidfile():
    assert serve.runtime_pid() is None


def test_runtime_pid_cleans_stale_entries():
    serve.pid_file().parent.mkdir(parents=True, exist_ok=True)
    serve.pid_file().write_text("99999999", encoding="utf-8")
    assert serve.runtime_pid() is None
    assert not serve.pid_file().exists()


def test_runtime_pid_returns_alive_janus_process(monkeypatch):
    serve.pid_file().parent.mkdir(parents=True, exist_ok=True)
    serve.pid_file().write_text(str(os.getpid()), encoding="utf-8")
    monkeypatch.setattr(serve, "_pid_is_janus", lambda _pid: True)
    assert serve.runtime_pid() == os.getpid()


def test_stop_without_runtime_reports_cleanly(capsys):
    code = serve.cmd_stop(argparse.Namespace())
    assert code == 1
    out = capsys.readouterr().out
    assert "janus status" in out


# --- gmail path UX ------------------------------------------------------------

def test_resolve_user_path_forgives_missing_leading_slash(tmp_path):
    target = tmp_path / "client_secret_test.json"
    target.write_text("{}", encoding="utf-8")
    raw_without_slash = str(target)[1:]  # "tmp/.../client_secret_test.json"
    resolved = onboard._resolve_user_path(raw_without_slash)
    assert resolved == target


def test_find_oauth_client_jsons_scans_download_dirs(monkeypatch, tmp_path):
    fake_home = tmp_path / "userhome"
    downloads = fake_home / "Descargas"
    downloads.mkdir(parents=True)
    keys = downloads / "client_secret_123.apps.googleusercontent.com.json"
    keys.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(onboard.Path, "home", classmethod(lambda cls: fake_home))
    found = onboard._find_oauth_client_jsons()
    assert keys in found


# --- stdio probe must never hang -------------------------------------------------

def test_probe_times_out_on_silent_server(tmp_path):
    """A server that stays alive but never writes must hit the deadline
    (regression: blocking readline() hung the wizard forever)."""
    import sys
    import time as _time

    registry = MCPRegistry(store_path=tmp_path / "mcp.json")
    registry.upsert(
        connector_id="silent",
        kind="stdio",
        description="t",
        config={
            "command": sys.executable,
            "args": ["-c", "import time; time.sleep(60)"],
            "timeout_seconds": 2,
        },
    )
    start = _time.monotonic()
    result = registry.probe(connector_id="silent", sandbox_dir=tmp_path)
    elapsed = _time.monotonic() - start
    assert result["ok"] is False
    assert result.get("timed_out") is True
    assert elapsed < 10, f"probe took {elapsed:.1f}s — deadline not honored"


def test_probe_reports_stderr_from_crashing_server(tmp_path):
    import sys

    registry = MCPRegistry(store_path=tmp_path / "mcp.json")
    registry.upsert(
        connector_id="crasher",
        kind="stdio",
        description="t",
        config={
            "command": sys.executable,
            "args": ["-c", "import sys; print('boom diagnostic', file=sys.stderr); sys.exit(3)"],
            "timeout_seconds": 5,
        },
    )
    result = registry.probe(connector_id="crasher", sandbox_dir=tmp_path)
    assert result["ok"] is False
    assert "boom diagnostic" in result.get("stderr", "")


# --- mcp test pre-check ---------------------------------------------------------

def test_mcp_test_blocks_unauthenticated_connector_without_spawning(monkeypatch, capsys):
    registry = MCPRegistry(store_path=paths.mcp_store_path())
    registry.upsert(
        connector_id="notion",
        kind="stdio",
        description="t",
        config=mcp_catalog.build_default_config("notion"),
    )
    monkeypatch.delenv("NOTION_TOKEN", raising=False)

    def _no_spawn(self, **_kwargs):  # pragma: no cover - must not be called
        raise AssertionError("probe must not spawn while credentials are missing")

    monkeypatch.setattr(MCPRegistry, "probe", _no_spawn)
    code = cmd_mcp_test(argparse.Namespace(host="127.0.0.1", port=1, connector_id="notion", force=False))
    assert code == 2
    out = capsys.readouterr().out
    assert "NOTION_TOKEN" in out
    assert "--force" in out


def test_mcp_setup_rejects_unknown_connector(capsys):
    from janus.cli.commands.onboard import configure_connector_interactive

    code = configure_connector_interactive("does-not-exist")
    assert code == 1
    assert "janus mcp status" in capsys.readouterr().out
