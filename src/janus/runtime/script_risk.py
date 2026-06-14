from __future__ import annotations

from typing import Any, Dict, Literal, Tuple

RiskLevel = Literal["low", "medium", "high"]


def classify_script_execution_risk(kwargs: Dict[str, Any]) -> Tuple[RiskLevel, str]:
    script_path = str(kwargs.get("script_path", "")).strip()
    interpreter = str(kwargs.get("interpreter", "python3")).strip().lower() or "python3"

    if interpreter in {"bash", "sh"}:
        risk: RiskLevel = "high"
    elif interpreter in {"python", "python3"}:
        risk = "medium"
    else:
        risk = "medium"

    summary = f"run script '{script_path}' with interpreter '{interpreter}'"
    return risk, summary


def build_script_permission_reason(kwargs: Dict[str, Any]) -> str:
    risk, summary = classify_script_execution_risk(kwargs)
    return f"Script execution requires approval. Risk: {risk}. Operation: {summary}"
