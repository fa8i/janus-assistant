"""Codex OAuth helper behavior (no real `codex login` is ever run)."""

from pathlib import Path

from janus.cli import auth_flows


def test_codex_auth_home_honors_codex_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "cdx"))
    assert auth_flows.codex_auth_home() == tmp_path / "cdx"


def test_codex_logged_in_detects_auth_file(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "cdx"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert auth_flows.codex_logged_in() is False
    home.mkdir(parents=True)
    (home / "auth.json").write_text("{}", encoding="utf-8")
    assert auth_flows.codex_logged_in() is True


def test_codex_login_reports_missing_cli(monkeypatch) -> None:
    monkeypatch.setattr(auth_flows.shutil, "which", lambda _name: None)
    result = auth_flows.codex_login()
    assert result["ok"] is False
    assert "codex" in result["error"].lower()
