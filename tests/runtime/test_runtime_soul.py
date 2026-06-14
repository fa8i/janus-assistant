from pathlib import Path



from janus.runtime.runtime import AgentRuntime  # noqa: E402


def test_runtime_loads_system_prompt_from_soul_file(tmp_path: Path, monkeypatch) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text("You are SoulPrompt from markdown.", encoding="utf-8")

    monkeypatch.setenv("AGENT_RUNTIME_MODE", "stub")
    monkeypatch.setenv("AGENT_SOUL_PATH", str(soul_path))
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_ENABLED", "false")
    monkeypatch.delenv("AGENT_SYSTEM_PROMPT", raising=False)

    runtime = AgentRuntime()
    assert "You are SoulPrompt from markdown." in runtime.system_prompt


def test_runtime_env_prompt_overrides_soul_file(tmp_path: Path, monkeypatch) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text("You are SoulPrompt from markdown.", encoding="utf-8")

    monkeypatch.setenv("AGENT_RUNTIME_MODE", "stub")
    monkeypatch.setenv("AGENT_SOUL_PATH", str(soul_path))
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_ENABLED", "false")
    monkeypatch.setenv("AGENT_SYSTEM_PROMPT", "Use env prompt")

    runtime = AgentRuntime()
    assert runtime.system_prompt == "Use env prompt"


def test_runtime_can_append_skills_to_prompt(tmp_path: Path, monkeypatch) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text("Base soul prompt.", encoding="utf-8")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / "ops.md").write_text("# Skill Ops\nDo operations.", encoding="utf-8")

    monkeypatch.setenv("AGENT_RUNTIME_MODE", "stub")
    monkeypatch.setenv("AGENT_SOUL_PATH", str(soul_path))
    monkeypatch.setenv("AGENT_SKILLS_DIR", str(skills_dir))
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_ENABLED", "true")
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_MODE", "full")
    monkeypatch.delenv("AGENT_SYSTEM_PROMPT", raising=False)

    runtime = AgentRuntime()
    assert "Base soul prompt." in runtime.system_prompt
    assert "Loaded Skills" in runtime.system_prompt
    assert "ops.md" in runtime.system_prompt


def test_runtime_skills_index_mode_uses_compact_index(tmp_path: Path, monkeypatch) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text("Base soul prompt.", encoding="utf-8")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / "ops.md").write_text("# Skill Ops\nVery long content here.", encoding="utf-8")

    monkeypatch.setenv("AGENT_RUNTIME_MODE", "stub")
    monkeypatch.setenv("AGENT_SOUL_PATH", str(soul_path))
    monkeypatch.setenv("AGENT_SKILLS_DIR", str(skills_dir))
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_ENABLED", "true")
    monkeypatch.setenv("AGENT_SKILLS_PROMPT_MODE", "index")
    monkeypatch.delenv("AGENT_SYSTEM_PROMPT", raising=False)

    runtime = AgentRuntime()
    assert "Skills Index" in runtime.system_prompt
    assert "ops.md" in runtime.system_prompt
    assert "Skill File: ops.md" not in runtime.system_prompt
