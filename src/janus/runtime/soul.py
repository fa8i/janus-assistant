from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Sequence, Tuple


REQUIRED_SOUL_SECTIONS = (
    "Character",
    "Thinking Style",
    "Conversation Behavior",
    "Response Style",
    "Ambiguity Policy",
    "Error Behavior",
)


def parse_soul_sections(markdown: str) -> Dict[str, str]:
    sections: Dict[str, List[str]] = {}
    current: str | None = None

    for raw_line in markdown.splitlines():
        line = raw_line.rstrip()
        if line.startswith("## "):
            current = line[3:].strip()
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)

    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def missing_required_sections(markdown: str) -> List[str]:
    sections = parse_soul_sections(markdown)
    return [name for name in REQUIRED_SOUL_SECTIONS if name not in sections]


def load_soul_markdown(path: Path) -> Tuple[str, List[str]]:
    content = path.read_text(encoding="utf-8").strip()
    return content, missing_required_sections(content)


def list_skill_files(skills_dir: Path) -> List[Path]:
    if not skills_dir.exists() or not skills_dir.is_dir():
        return []
    files = sorted([p for p in skills_dir.glob("*.md") if p.is_file()], key=lambda p: p.name.lower())
    return files


def parse_skill_frontmatter(raw_markdown: str) -> Tuple[Dict[str, str], str]:
    text = raw_markdown.strip()
    if not text.startswith("---"):
        return {}, text

    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    closing_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break
    if closing_idx < 0:
        return {}, text

    front_lines = lines[1:closing_idx]
    body = "\n".join(lines[closing_idx + 1 :]).strip()
    meta: Dict[str, str] = {}
    for raw in front_lines:
        line = raw.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        k = key.strip().lower()
        v = value.strip().strip('"').strip("'")
        if k:
            meta[k] = v
    return meta, body


def normalize_skill_name_from_file(path: Path) -> str:
    stem = path.stem.replace("_", " ").replace("-", " ").strip()
    return re.sub(r"\s+", " ", stem).title() or path.name


def build_skill_manifest(path: Path) -> Dict[str, str]:
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    meta, body = parse_skill_frontmatter(raw)
    name = meta.get("name", "").strip() or normalize_skill_name_from_file(path)
    description = meta.get("description", "").strip()
    if not description:
        description = body.splitlines()[0].strip() if body else "No description"
    return {
        "file": path.name,
        "name": name,
        "description": description,
    }


def list_skill_manifests(skills_dir: Path) -> List[Dict[str, str]]:
    manifests: List[Dict[str, str]] = []
    for path in list_skill_files(skills_dir):
        try:
            manifests.append(build_skill_manifest(path))
        except Exception:
            manifests.append({"file": path.name, "name": path.name, "description": "Unreadable skill file"})
    return manifests


def build_skills_prompt_block(skill_files: Sequence[Path], *, max_chars: int = 30000) -> str:
    if not skill_files:
        return ""

    parts: List[str] = ["## Loaded Skills"]
    used_chars = len(parts[0])
    for skill_file in skill_files:
        raw = skill_file.read_text(encoding="utf-8").strip()
        if not raw:
            continue
        meta, _body = parse_skill_frontmatter(raw)
        title = meta.get("name", "").strip() or skill_file.name
        description = meta.get("description", "").strip()
        header = f"\n\n### Skill: {title} ({skill_file.name})"
        if description:
            header += f"\nDescription: {description}"
        block = f"{header}\n{raw}"
        if used_chars + len(block) > max_chars:
            break
        parts.append(block)
        used_chars += len(block)

    return "".join(parts).strip()


def build_skills_index_block(skill_files: Sequence[Path], *, max_items: int = 32) -> str:
    if not skill_files:
        return ""

    lines = [
        "## Skills Index",
        "Use skill tools to load detailed instructions only when needed.",
        "Each skill includes metadata (name and description) in YAML frontmatter.",
    ]
    for path in list(skill_files)[: max(1, max_items)]:
        try:
            manifest = build_skill_manifest(path)
            lines.append(f"- {manifest['name']}: {manifest['description']} (file: {manifest['file']})")
        except Exception:
            lines.append(f"- {path.name}")
    if len(skill_files) > max_items:
        lines.append(f"- ... ({len(skill_files) - max_items} more)")
    return "\n".join(lines).strip()
