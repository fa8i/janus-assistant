from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    service_name: str = "agent-runtime"
    version: str = "0.1.0-mvp-a2"
    notifications_enabled: bool = os.getenv("AGENT_NOTIFICATIONS_ENABLED", "true").lower() == "true"
    notification_app_name: str = os.getenv("AGENT_NOTIFICATION_APP_NAME", "Janus")
    scheduler_interval_seconds: int = int(os.getenv("AGENT_SCHEDULER_INTERVAL_SECONDS", "15"))
    scheduler_max_workers: int = int(os.getenv("AGENT_SCHEDULER_MAX_WORKERS", "4"))
    scheduler_drain_batch: int = int(os.getenv("AGENT_SCHEDULER_DRAIN_BATCH", "8"))
    scheduler_stale_event_seconds: int = int(os.getenv("AGENT_SCHEDULER_STALE_EVENT_SECONDS", "900"))
    scheduler_stale_run_seconds: int = int(os.getenv("AGENT_SCHEDULER_STALE_RUN_SECONDS", "900"))
    scheduler_retry_base_seconds: int = int(os.getenv("AGENT_SCHEDULER_RETRY_BASE_SECONDS", "30"))
    scheduler_catch_up_on_start: bool = os.getenv("AGENT_SCHEDULER_CATCH_UP_ON_START", "false").lower() == "true"
    heartbeat_interval_minutes: int = int(os.getenv("AGENT_HEARTBEAT_INTERVAL_MINUTES", "30"))


settings = Settings()
