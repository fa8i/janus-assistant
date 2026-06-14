from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping

from agentify.core.tool import Tool

from .audit import AuditStore
from .permission_runtime import wrap_tool_with_permission
from .permissions import PermissionStore


@dataclass(frozen=True)
class ToolRegistration:
    name: str
    scope: str | None = None
    category: str = "general"


TOOL_CATALOG: List[ToolRegistration] = [
    ToolRegistration("system_info_tool", "system_info", "system"),
    ToolRegistration("tool_catalog_tool", "workspace_read", "system"),
    ToolRegistration("tool_author_create_tool", "agent_config", "tool_authoring"),
    ToolRegistration("tool_author_remove_tool", "agent_config", "tool_authoring"),
    ToolRegistration("notes_create_tool", "notes_write", "notes"),
    ToolRegistration("notes_list_tool", "notes_read", "notes"),
    ToolRegistration("scheduled_intent_create_tool", "automations_manage", "automations"),
    ToolRegistration("scheduled_intent_list_tool", "automations_manage", "automations"),
    ToolRegistration("scheduled_intent_cancel_tool", "automations_manage", "automations"),
    ToolRegistration("scheduled_intent_update_tool", "automations_manage", "automations"),
    ToolRegistration("scheduled_intent_run_now_tool", "automations_manage", "automations"),
    ToolRegistration("scheduled_runs_list_tool", "automations_manage", "automations"),
    ToolRegistration("conversation_events_list_tool", "automations_manage", "automations"),
    ToolRegistration("conversation_event_mark_seen_tool", "automations_manage", "automations"),
    ToolRegistration("task_plan_create_tool", "planning_manage", "planning"),
    ToolRegistration("task_plan_list_tool", "planning_manage", "planning"),
    ToolRegistration("task_plan_update_step_tool", "planning_manage", "planning"),
    ToolRegistration("task_plan_close_tool", "planning_manage", "planning"),
    ToolRegistration("memory_list_sessions_tool", "planning_manage", "memory"),
    ToolRegistration("memory_delete_session_tool", "planning_manage", "memory"),
    ToolRegistration("workspace_overview_tool", "workspace_read", "workspace"),
    ToolRegistration("image_find_tool", "workspace_read", "images"),
    ToolRegistration("image_analyze_tool", "http_api", "images"),
    ToolRegistration("skill_list_tool", "workspace_read", "skills"),
    ToolRegistration("skill_read_tool", "workspace_read", "skills"),
    ToolRegistration("skill_write_tool", "agent_config", "skills"),
    ToolRegistration("skill_remove_tool", "agent_config", "skills"),
    ToolRegistration("prompt_layer_list_tool", "workspace_read", "prompts"),
    ToolRegistration("prompt_layer_read_tool", "workspace_read", "prompts"),
    ToolRegistration("prompt_layer_write_tool", "agent_config", "prompts"),
    ToolRegistration("mcp_proxy_tool", "mcp_proxy", "mcp"),
    ToolRegistration("mcp_connectors_list_tool", "mcp_proxy", "mcp"),
    ToolRegistration("mcp_catalog_tool", "workspace_read", "mcp"),
    ToolRegistration("mcp_install_tool", "integration_manage", "mcp"),
    ToolRegistration("mcp_connector_upsert_tool", "integration_manage", "mcp"),
    ToolRegistration("mcp_connector_enable_tool", "integration_manage", "mcp"),
    ToolRegistration("mcp_connector_disable_tool", "integration_manage", "mcp"),
    ToolRegistration("mcp_connector_test_tool", "mcp_proxy", "mcp"),
    ToolRegistration("mcp_connector_remove_tool", "integration_manage", "mcp"),
    ToolRegistration("mcp_connector_set_credentials_tool", "integration_manage", "mcp"),
    ToolRegistration("agent_config_get_tool", "agent_config", "config"),
    ToolRegistration("agent_config_set_tool", "agent_config", "config"),
    ToolRegistration("http_request_tool", "http_api", "network"),
    ToolRegistration("create_script_tool", "filesystem_write", "scripts"),
    ToolRegistration("run_script_tool", "script_execute", "scripts"),
    ToolRegistration("sync_directory_tool", "filesystem_write", "filesystem"),
    ToolRegistration("fs_read_tool", "filesystem_read", "filesystem"),
    ToolRegistration("fs_write_tool", "filesystem_write", "filesystem"),
    ToolRegistration("fs_list_tool", "filesystem_list", "filesystem"),
    ToolRegistration("fs_find_tool", "filesystem_list", "filesystem"),
    ToolRegistration("fs_grep_tool", "filesystem_list", "filesystem"),
    ToolRegistration("fs_info_tool", "filesystem_read", "filesystem"),
    ToolRegistration("fs_tree_tool", "filesystem_list", "filesystem"),
    ToolRegistration("fs_copy_tool", "filesystem_write", "filesystem"),
    ToolRegistration("fs_move_tool", "filesystem_write", "filesystem"),
    ToolRegistration("fs_delete_tool", "filesystem_write", "filesystem"),
    ToolRegistration("run_safe_command", "shell_command", "shell"),
    ToolRegistration("health_check_tool", "system_info", "system"),
    # BEGIN GENERATED TOOL REGISTRATIONS
# BEGIN GENERATED TOOL REGISTRATION: text_sentiment_tool
    ToolRegistration('text_sentiment_tool', 'workspace_read', 'text_analysis'),
    # END GENERATED TOOL REGISTRATION: text_sentiment_tool
    # END GENERATED TOOL REGISTRATIONS
]


def build_registered_tools(
    available_tools: Mapping[str, Tool],
    *,
    permission_store: PermissionStore,
    audit_store: AuditStore,
    catalog: Iterable[ToolRegistration] = TOOL_CATALOG,
) -> List[Tool]:
    tools: List[Tool] = []
    missing: List[str] = []

    for registration in catalog:
        item = available_tools.get(registration.name)
        if item is None:
            missing.append(registration.name)
            continue
        if registration.scope is None:
            tools.append(item)
            continue
        tools.append(
            wrap_tool_with_permission(
                tool=item,
                scope=registration.scope,
                permission_store=permission_store,
                audit_store=audit_store,
            )
        )

    if missing:
        raise RuntimeError(f"Registered tools are not defined: {', '.join(missing)}")
    return tools


def tool_catalog_summary() -> List[Dict[str, str | None]]:
    return [registration.__dict__.copy() for registration in TOOL_CATALOG]
