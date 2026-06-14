"""Language-aware prompt layers: English by default, Spanish overlay on 'es'."""

from pathlib import Path

from janus import paths


def test_apply_prompt_language_switches_soul(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths.seed_defaults(home)  # English base
    soul = home / "prompts" / "SOUL.md"
    assert soul.is_file()

    # default seed is English
    assert "Always respond in English" in soul.read_text(encoding="utf-8")

    # switching to Spanish overlays the Spanish SOUL
    paths.apply_prompt_language(home, "es")
    es_text = soul.read_text(encoding="utf-8")
    assert "Responde siempre en español" in es_text

    # switching back to English restores the English SOUL
    paths.apply_prompt_language(home, "en")
    assert "Always respond in English" in soul.read_text(encoding="utf-8")


def test_apply_prompt_language_unknown_falls_back_to_english(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths.seed_defaults(home)
    paths.apply_prompt_language(home, "fr")  # no French variant → English base
    assert "Always respond in English" in (home / "prompts" / "SOUL.md").read_text(encoding="utf-8")
