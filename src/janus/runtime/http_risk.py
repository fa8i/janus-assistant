from __future__ import annotations

from typing import Any, Dict, Literal, Tuple

RiskLevel = Literal["low", "medium", "high"]


def classify_http_request_risk(kwargs: Dict[str, Any]) -> Tuple[RiskLevel, str]:
    method = str(kwargs.get("method", "GET")).strip().upper() or "GET"
    url = str(kwargs.get("url", "")).strip()

    if method in {"GET", "HEAD", "OPTIONS"}:
        risk: RiskLevel = "low"
    elif method in {"POST", "PUT", "PATCH", "DELETE"}:
        risk = "high"
    else:
        risk = "medium"

    summary = f"HTTP {method} {url}".strip()
    return risk, summary


def build_http_permission_reason(kwargs: Dict[str, Any]) -> str:
    risk, summary = classify_http_request_risk(kwargs)
    return f"HTTP API request requires approval. Risk: {risk}. Request: {summary}"
