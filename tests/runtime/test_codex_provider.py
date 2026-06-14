"""Codex provider integration: defaults, runtime config and memory handling."""

import asyncio
import json
from pathlib import Path

from janus.runtime.model_defaults import (
    ALLOWED_MODEL_NAMES,
    PROVIDERS,
    is_allowed_model,
    is_known_provider,
    provider_is_local,
    provider_uses_oauth,
)
from janus.runtime.runtime import AgentRuntime


# ---------------------------------------------------------------------------
# model_defaults
# ---------------------------------------------------------------------------

def test_codex_is_registered_as_oauth_provider() -> None:
    assert "codex" in PROVIDERS
    assert provider_uses_oauth("codex") is True
    assert provider_uses_oauth("Codex") is True
    assert provider_uses_oauth("openai") is False
    assert is_known_provider("codex") is True
    assert is_known_provider("nope") is False


def test_codex_models_are_allowed() -> None:
    for model in PROVIDERS["codex"]["models"]:
        assert model in ALLOWED_MODEL_NAMES
    assert "gpt-5.4-mini" in ALLOWED_MODEL_NAMES


def test_local_provider_allows_custom_models_without_oauth() -> None:
    assert "local" in PROVIDERS
    assert is_known_provider("local") is True
    assert provider_is_local("local") is True
    assert provider_uses_oauth("local") is False
    assert is_allowed_model("local", "any-local-model-name") is True
    assert is_allowed_model("local", "") is False


# ---------------------------------------------------------------------------
# AgentFactory codex overrides
# ---------------------------------------------------------------------------

def _codex_runtime(monkeypatch, tmp_home: Path) -> AgentRuntime:
    monkeypatch.setenv("JANUS_HOME", str(tmp_home))
    monkeypatch.setenv("AGENT_RUNTIME_MODE", "stub")
    monkeypatch.setenv("AGENT_PROVIDER", "codex")
    monkeypatch.setenv("AGENT_MODEL", "gpt-5.4")
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_ENABLED", "false")
    return AgentRuntime()


def test_runtime_marks_codex_thread_memory_active(monkeypatch, tmp_path: Path) -> None:
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")
    assert runtime._factory.codex_thread_memory_active is True
    # The persisted thread map lives under the profile's data dir.
    assert runtime._codex_thread_map_path.name == "codex_threads.json"


def test_codex_override_carries_instructions_mode(monkeypatch, tmp_path: Path) -> None:
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")
    # The stub runtime builds the agent config lazily; force the codex override.
    runtime._factory.set_model(model_name="gpt-5.4", provider="codex")
    override = runtime._factory._base_kwargs["client_config_override"]
    assert override["instructions_mode"] == "developer"  # library-safe default
    assert override["memory_mode"] == "codex_thread"


def test_codex_instructions_mode_honours_env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENT_CODEX_INSTRUCTIONS_MODE", "base")
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")
    runtime._factory.set_model(model_name="gpt-5.4", provider="codex")
    override = runtime._factory._base_kwargs["client_config_override"]
    assert override["instructions_mode"] == "base"


def test_switching_away_from_codex_clears_thread_memory(monkeypatch, tmp_path: Path) -> None:
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")
    runtime._factory.set_model(model_name="gpt-5.4-mini", provider="openai")
    assert runtime._factory.codex_thread_memory_active is False
    assert "client_config_override" not in runtime._factory._base_kwargs

    runtime._factory.set_model(model_name="gpt-5.4", provider="codex")
    assert runtime._factory.codex_thread_memory_active is True


def test_summarizer_is_skipped_under_codex_thread_memory(monkeypatch, tmp_path: Path) -> None:
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")
    result = asyncio.run(
        runtime._summarize_history_if_needed("u1", "s1", agent=None)
    )
    assert result is False


def test_clear_memory_history_drops_codex_thread_mapping(monkeypatch, tmp_path: Path) -> None:
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")
    addr = runtime._memory_address(user_id="u1", session_id="s1")
    key = addr.key_str()

    # Seed a thread map as the Codex backend would.
    map_path = runtime._codex_thread_map_path
    map_path.parent.mkdir(parents=True, exist_ok=True)
    map_path.write_text(json.dumps({key: "codex_thread_1", "other": "x"}), encoding="utf-8")

    runtime.clear_memory_history(user_id="u1", session_id="s1")

    remaining = json.loads(map_path.read_text(encoding="utf-8"))
    assert key not in remaining
    # Unrelated sessions are left untouched.
    assert remaining == {"other": "x"}


# ---------------------------------------------------------------------------
# Local provider
# ---------------------------------------------------------------------------

def test_local_runtime_does_not_require_provider_key(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JANUS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_RUNTIME_MODE", "agentify")
    monkeypatch.setenv("AGENT_PROVIDER", "local")
    monkeypatch.setenv("AGENT_MODEL", "custom-local")
    monkeypatch.setenv("LOCAL_API_BASE", "http://localhost:9999/v1")
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_ENABLED", "false")
    monkeypatch.delenv("LOCAL_API_KEY", raising=False)

    runtime = AgentRuntime()

    assert runtime.mode == "agentify"
    assert runtime._factory._base_kwargs["client_config_override"] == {
        "base_url": "http://localhost:9999/v1",
    }


def test_switching_to_local_accepts_free_form_model(monkeypatch, tmp_path: Path) -> None:
    runtime = _codex_runtime(monkeypatch, tmp_path / "home")

    result = runtime.set_model(model_name="my-local-model", provider="local")

    assert result["provider"] == "local"
    assert result["model"] == "my-local-model"
    assert runtime._factory._base_kwargs["client_config_override"]["base_url"] == "http://localhost:1234/v1"
