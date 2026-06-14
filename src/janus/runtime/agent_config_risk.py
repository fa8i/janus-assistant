from __future__ import annotations

from typing import Any, Dict, Literal, Tuple

RiskLevel = Literal["low", "medium", "high"]


def classify_agent_config_risk(tool_name: str, kwargs: Dict[str, Any]) -> Tuple[RiskLevel, str]:
    name = tool_name.strip()

    if name == "mcp_connector_upsert_tool":
        connector_id = str(kwargs.get("connector_id", "")).strip()
        kind = str(kwargs.get("kind", "")).strip()
        return "medium", f"upsert MCP connector '{connector_id}' kind='{kind}'"

    if name == "mcp_connector_remove_tool":
        connector_id = str(kwargs.get("connector_id", "")).strip()
        return "high", f"remove MCP connector '{connector_id}'"

    if name == "mcp_install_tool":
        connector_id = str(kwargs.get("connector_id", "")).strip()
        manager = str(kwargs.get("manager", "")).strip()
        package = str(kwargs.get("package", "")).strip()
        return "high", f"install MCP dependency for '{connector_id}' via {manager}: {package}"

    if name == "mcp_connector_enable_tool":
        connector_id = str(kwargs.get("connector_id", "")).strip()
        return "medium", f"enable MCP connector '{connector_id}'"

    if name == "mcp_connector_disable_tool":
        connector_id = str(kwargs.get("connector_id", "")).strip()
        return "medium", f"disable MCP connector '{connector_id}'"

    if name == "agent_config_set_tool":
        key = str(kwargs.get("key", "")).strip()
        high_keys = {"AGENT_HTTP_ALLOW_PRIVATE", "AGENT_MEMORY_STORE", "AGENT_SOUL_PATH"}
        risk: RiskLevel = "high" if key in high_keys else "medium"
        return risk, f"set agent setting '{key}'"

    return "medium", f"agent configuration operation via '{name}'"


def build_agent_config_permission_reason(tool_name: str, kwargs: Dict[str, Any]) -> str:
    risk, summary = classify_agent_config_risk(tool_name, kwargs)
    return f"Agent configuration requires approval. Risk: {risk}. Operation: {summary}"
