from pathlib import Path



from janus.runtime.soul import (  # noqa: E402
    build_skills_prompt_block,
    list_skill_files,
    load_soul_markdown,
    missing_required_sections,
    parse_soul_sections,
)


def test_parse_soul_sections_extracts_h2_blocks() -> None:
    content = """
# SOUL

## Core Behavior
One

## Memory Behavior
Two
""".strip()

    sections = parse_soul_sections(content)
    assert sections["Core Behavior"] == "One"
    assert sections["Memory Behavior"] == "Two"


def test_missing_required_sections_reports_expected_items() -> None:
    content = """
## Core Behavior
Text
""".strip()
    missing = missing_required_sections(content)
    assert "Character" in missing
    assert "Error Behavior" in missing


def test_load_soul_markdown_returns_content_and_missing(tmp_path: Path) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text("## Core Behavior\nText", encoding="utf-8")

    content, missing = load_soul_markdown(soul_path)
    assert content.startswith("## Core Behavior")
    assert "Conversation Behavior" in missing


def test_list_skill_files_and_prompt_block(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / "b.md").write_text("# Skill B", encoding="utf-8")
    (skills_dir / "a.md").write_text("# Skill A", encoding="utf-8")

    files = list_skill_files(skills_dir)
    assert [p.name for p in files] == ["a.md", "b.md"]

    block = build_skills_prompt_block(files)
    assert "Loaded Skills" in block
    assert "### Skill: a.md (a.md)" in block
