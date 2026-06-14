from __future__ import annotations

from typing import Any, Dict, Literal, Tuple

RiskLevel = Literal["low", "medium", "high"]


def classify_filesystem_risk(tool_name: str, kwargs: Dict[str, Any]) -> Tuple[RiskLevel, str]:
    name = tool_name.strip()

    if name == "copy_directory_tool":
        src = str(kwargs.get("source_path", "")).strip()
        dst = str(kwargs.get("destination_path", "")).strip()
        overwrite = bool(kwargs.get("overwrite", False))
        risk: RiskLevel = "high" if overwrite else "medium"
        summary = f"copy directory '{src}' -> '{dst}' (overwrite={str(overwrite).lower()})"
        return risk, summary

    if name == "move_path_tool":
        src = str(kwargs.get("source_path", "")).strip()
        dst = str(kwargs.get("destination_path", "")).strip()
        overwrite = bool(kwargs.get("overwrite", False))
        risk = "high" if overwrite else "medium"
        summary = f"move path '{src}' -> '{dst}' (overwrite={str(overwrite).lower()})"
        return risk, summary

    if name == "sync_directory_tool":
        src = str(kwargs.get("source_path", "")).strip()
        dst = str(kwargs.get("destination_path", "")).strip()
        delete_extra = bool(kwargs.get("delete_extra", False))
        risk = "high" if delete_extra else "medium"
        summary = f"sync directory '{src}' -> '{dst}' (delete_extra={str(delete_extra).lower()})"
        return risk, summary

    if name in {"write_file"}:
        file_path = str(kwargs.get("file_path", "")).strip()
        return "medium", f"write file '{file_path}'"

    return "medium", f"filesystem write operation via '{name}'"


def build_filesystem_permission_reason(tool_name: str, kwargs: Dict[str, Any]) -> str:
    risk, summary = classify_filesystem_risk(tool_name, kwargs)
    return f"Filesystem write requires approval. Risk: {risk}. Operation: {summary}"
