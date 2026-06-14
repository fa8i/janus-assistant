from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .model_defaults import ALLOWED_MODEL_NAMES, DEFAULT_AGENT_PROVIDER, is_allowed_model


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20000)
    session_id: str = Field(default="default_session", min_length=1, max_length=128)
    user_id: str = Field(default="default_user", min_length=1, max_length=128)
    stream: bool = False
    metadata: Optional[Dict[str, Any]] = None


class PermissionChallenge(BaseModel):
    tool_name: str
    reason: str
    command: Optional[str] = None
    risk: Optional[Literal["low", "medium", "high"]] = None


class ChatResponse(BaseModel):
    correlation_id: str
    session_id: str
    user_id: str
    mode: str
    status: Literal["ok", "permission_required", "blocked"] = "ok"
    response: str
    permission: Optional[PermissionChallenge] = None


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    mode: str
    provider: Optional[str] = None
    model: Optional[str] = None
    memory_backend: Optional[str] = None
    scheduler: Optional[Dict[str, int]] = None


class ModelSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(default="system", min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    provider: str = Field(default=DEFAULT_AGENT_PROVIDER, min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_model_for_provider(self) -> "ModelSwitchRequest":
        if not is_allowed_model(self.provider, self.model):
            raise ValueError(f"Unsupported model '{self.model}'. Allowed: {sorted(ALLOWED_MODEL_NAMES)}")
        return self


class ModelSwitchResponse(BaseModel):
    ok: bool
    provider: str
    model: str
    previous: Dict[str, str]


class SessionInterruptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(default="", max_length=20000)
    mode: Literal["cancel", "queue", "redirect", "inject"] = "queue"
    run_id: Optional[str] = Field(default=None, max_length=128)


class SessionInterruptResponse(BaseModel):
    status: str
    user_id: str
    session_id: str
    mode: str
    run_id: Optional[str] = None
    queued_count: int = 0


class PromptLayerHealthRecord(BaseModel):
    name: str
    path: str
    exists: bool
    required: bool
    chars: int


class PromptHealthResponse(BaseModel):
    total_chars: int
    layers: List[PromptLayerHealthRecord]
    skills_enabled: bool
    skills_mode: str
    skills_count: int
    duplicate_terms: Dict[str, int] = Field(default_factory=dict)


class PermissionRecord(BaseModel):
    tool_name: str
    decision: Literal["ask_every_time", "allow_always", "deny_always"]


class PermissionDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    tool_name: str = Field(min_length=1, max_length=128)
    decision: Literal["allow_once", "allow_always", "deny_always"]


class PermissionDecisionResponse(BaseModel):
    status: str
    user_id: str
    tool_name: str
    decision: str


class PermissionsListResponse(BaseModel):
    user_id: str
    permissions: List[PermissionRecord]


class PermissionPolicyResponse(BaseModel):
    defaults: Dict[str, Literal["ask_every_time", "allow_always", "deny_always"]]


class RunSafeCommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    session_id: str = Field(min_length=1, max_length=128)
    command: str = Field(min_length=1, max_length=2000)
    timeout_seconds: Optional[int] = Field(default=None, ge=1, le=60)
    permission_grants: Optional[List[str]] = None


class RunSafeCommandResponse(BaseModel):
    status: Literal["ok", "permission_required", "blocked"]
    user_id: str
    session_id: str
    command: str
    result: Optional[Dict[str, Any]] = None
    permission: Optional[PermissionChallenge] = None


class ScheduledIntentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    instruction: str = Field(min_length=1, max_length=4000)
    trigger_at_iso_utc: str = Field(min_length=1, max_length=64)
    target_session_id: str = Field(default="global", min_length=1, max_length=128)
    delivery_mode: str = Field(default="notify_and_inbox", max_length=64)
    execution_mode: str = Field(default="agent_instruction", max_length=64)
    recurrence_type: str = Field(default="none", max_length=64)
    interval_minutes: int = Field(default=0, ge=0, le=525600)
    approved_scopes: List[str] = Field(default_factory=list)


class ScheduledIntentCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)


class ScheduledIntentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    instruction: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    trigger_at_iso_utc: Optional[str] = Field(default=None, min_length=1, max_length=64)
    target_session_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    delivery_mode: Optional[str] = Field(default=None, max_length=64)
    execution_mode: Optional[str] = Field(default=None, max_length=64)
    recurrence_type: Optional[str] = Field(default=None, max_length=64)
    interval_minutes: Optional[int] = Field(default=None, ge=0, le=525600)
    approved_scopes: Optional[List[str]] = None


class ScheduledIntentRunNowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    request_id: Optional[str] = Field(default=None, max_length=128)


class ScheduledIntentRunNowResponse(BaseModel):
    status: str
    user_id: str
    scheduled_intent_id: int
    scheduled_run_id: int
    run_reason: str = "manual"


class ScheduledIntentRecord(BaseModel):
    id: int
    user_id: str
    title: str
    instruction: str
    status: str
    trigger_type: str
    trigger_at: Optional[str] = None
    delivery_mode: str
    target_session_id: str
    execution_mode: str
    recurrence_type: str = "none"
    interval_minutes: int = 0
    next_trigger_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ScheduledIntentUpdateResponse(BaseModel):
    status: str
    user_id: str
    scheduled_intent: ScheduledIntentRecord


class ScheduledIntentCreateResponse(BaseModel):
    status: str
    scheduled_intent_id: int
    user_id: str
    trigger_at: str


class ScheduledIntentListResponse(BaseModel):
    user_id: str
    status: str
    scheduled_intents: List[ScheduledIntentRecord]


class ScheduledIntentCancelResponse(BaseModel):
    status: str
    user_id: str
    scheduled_intent_id: int


class ScheduledRunRecord(BaseModel):
    id: int
    scheduled_intent_id: int
    user_id: str
    status: str
    scheduled_for: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    execution_session_id: str
    target_session_id: str
    run_reason: str = "scheduled"
    concurrency_key: str = ""
    result_text: str = ""
    error: str = ""
    error_type: str = ""
    error_message: str = ""
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ScheduledRunListResponse(BaseModel):
    user_id: str
    status: str
    scheduled_runs: List[ScheduledRunRecord]


class ConversationEventRecord(BaseModel):
    id: int
    user_id: str
    session_id: str
    event_type: str
    source_type: str
    source_id: Optional[int] = None
    title: str = ""
    content: str
    status: str
    created_at: Optional[str] = None
    delivered_at: Optional[str] = None


class ConversationEventListResponse(BaseModel):
    user_id: str
    session_id: str
    status: str
    events: List[ConversationEventRecord]


class ConversationEventSeenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)


class ConversationEventSeenResponse(BaseModel):
    status: str
    user_id: str
    event_id: int


class MCPConnectorRecord(BaseModel):
    connector_id: str
    kind: str
    description: str
    enabled: bool
    status: str
    config: Dict[str, Any] = Field(default_factory=dict)


class MCPConnectorsResponse(BaseModel):
    connectors: List[MCPConnectorRecord]


class MCPConnectorToggleResponse(BaseModel):
    status: str
    connector: MCPConnectorRecord


class MCPConnectorUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(min_length=1, max_length=128)
    kind: Literal["stdio", "sse"]
    description: str = Field(min_length=1, max_length=256)
    config: Dict[str, Any] = Field(default_factory=dict)


class MCPConnectorDeleteResponse(BaseModel):
    status: str
    connector: MCPConnectorRecord


class AuditEventRecord(BaseModel):
    id: int
    correlation_id: Optional[str] = None
    user_id: Optional[str] = None
    event_type: str
    payload: Dict[str, Any]
    result: Dict[str, Any]
    created_at: str


class AuditListResponse(BaseModel):
    events: List[AuditEventRecord]


class MemoryConversationRecord(BaseModel):
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    agent_id: Optional[str] = None


class MemoryConversationsResponse(BaseModel):
    conversations: List[MemoryConversationRecord]


class MemoryHistoryResponse(BaseModel):
    user_id: str
    session_id: str
    messages: List[Dict[str, Any]]


class MemoryDeleteResponse(BaseModel):
    status: str
    user_id: str
    session_id: str
