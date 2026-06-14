from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

try:
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.interval import IntervalTrigger
except ModuleNotFoundError:  # pragma: no cover
    AsyncIOScheduler = None  # type: ignore[assignment]
    IntervalTrigger = None  # type: ignore[assignment]

from .automations import AutomationStore, HEARTBEAT_SILENCE_TOKEN, utc_now_iso
from .config import settings
from .notifier import LinuxNotifier

logger = logging.getLogger(__name__)


class ReminderScheduler:
    """Scheduler that fires cheap ticks to enqueue internal agent runs."""

    def __init__(self, *, runtime: Any, store: AutomationStore, notifier: LinuxNotifier) -> None:
        self._runtime = runtime
        self._store = store
        self._notifier = notifier
        self._scheduler = AsyncIOScheduler() if AsyncIOScheduler is not None else None
        self._started = False
        self._tick_running = False
        self._startup_utc = ""
        self._startup_policy_applied = False

    def start(self) -> None:
        if self._started:
            return
        if self._scheduler is None or IntervalTrigger is None:
            logger.warning("APScheduler not installed; automation scheduler did not start")
            return
        interval = max(5, settings.scheduler_interval_seconds)
        self._scheduler.add_job(self._tick, IntervalTrigger(seconds=interval), id="automation_tick")
        self._scheduler.start()
        self._started = True
        self._startup_utc = utc_now_iso()
        self._startup_policy_applied = False
        logger.info("Automation scheduler started (interval=%ds)", interval)

    def stop(self) -> None:
        if not self._started:
            return
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
        self._started = False
        logger.info("Automation scheduler stopped")

    async def _tick(self) -> None:
        if self._tick_running:
            return
        self._tick_running = True
        try:
            self._apply_startup_backlog_policy_once()
            self._recover_stale_work()
            self._enqueue_due_intents()
            self._enqueue_heartbeat_if_due()
            batch = max(1, settings.scheduler_drain_batch)
            await self._drain_events(limit=batch)
        finally:
            self._tick_running = False

    def _recover_stale_work(self) -> None:
        stale_events = self._store.requeue_stale_internal_events(
            max_age_seconds=max(30, settings.scheduler_stale_event_seconds)
        )
        stale_runs = self._store.requeue_stale_scheduled_runs(
            max_age_seconds=max(30, settings.scheduler_stale_run_seconds)
        )
        if stale_events or stale_runs:
            logger.warning(
                "Recovered stale scheduler work: internal_events=%s scheduled_runs=%s",
                stale_events,
                stale_runs,
            )

    def _apply_startup_backlog_policy_once(self) -> None:
        if self._startup_policy_applied:
            return
        self._startup_policy_applied = True
        if settings.scheduler_catch_up_on_start:
            return
        cutoff = self._startup_utc or utc_now_iso()
        result = self._store.skip_due_before(cutoff_utc=cutoff)
        if result.get("total", 0) > 0:
            logger.info(
                "Startup backlog skipped (no catch-up): completed=%s advanced=%s",
                result.get("completed", 0),
                result.get("advanced", 0),
            )

    # ------------------------------------------------------------------
    # Enqueueing
    # ------------------------------------------------------------------

    def _enqueue_due_intents(self) -> None:
        now = utc_now_iso()
        for intent in self._store.due_scheduled_intents(now_utc=now):
            scheduled_for = str(intent.get("next_trigger_at") or intent.get("trigger_at") or now)
            run_id = self._store.enqueue_scheduled_run(intent=intent, scheduled_for=scheduled_for)
            if run_id is None:
                continue
            run = self._store.get_scheduled_run(run_id=run_id)
            if not run:
                continue
            user_id = str(intent.get("user_id", "default_user"))
            self._store.enqueue_internal_event(
                user_id=user_id,
                session_id="global",          # crons are runtime-scoped, not session-scoped
                event_type="cron",
                source="scheduled_intent",
                priority=40,
                payload={
                    "scheduled_intent_id": int(intent["id"]),
                    "run_id": run_id,
                    "title": str(intent.get("title", "Scheduled automation")),
                    "instruction": str(intent.get("instruction", "")),
                    "scheduled_for": scheduled_for,
                    "execution_session_id": str(run.get("execution_session_id", "")),
                    "target_session_id": str(intent.get("target_session_id") or "default_session"),
                    "delivery_mode": str(intent.get("delivery_mode") or "notify_and_inbox"),
                    "execution_mode": str(intent.get("execution_mode") or "agent_instruction"),
                    "approved_scopes": intent.get("approved_scopes") or [],
                },
                concurrency_key=None,
            )

    def _enqueue_due_scheduled_intents(self) -> None:
        """Backward-compatible alias used by tests and older callers."""
        self._enqueue_due_intents()

    def _enqueue_heartbeat_if_due(self) -> None:
        user_id = "default_user"
        session_id = "default_session"
        key = f"heartbeat:last:{user_id}:{session_id}"
        interval = timedelta(minutes=max(1, settings.heartbeat_interval_minutes))
        now_dt = datetime.now(timezone.utc)
        last_raw = self._store.get_state(key)
        if last_raw:
            try:
                last_dt = datetime.fromisoformat(last_raw.replace("Z", "+00:00"))
                if now_dt - last_dt < interval:
                    return
            except ValueError:
                pass
        self._store.set_state(key, now_dt.isoformat())
        self._store.enqueue_internal_event(
            user_id=user_id,
            session_id=session_id,
            event_type="heartbeat",
            source="timer",
            priority=90,
            payload={
                "silence_token": HEARTBEAT_SILENCE_TOKEN,
                "interval_minutes": settings.heartbeat_interval_minutes,
            },
            concurrency_key=None,
        )

    # ------------------------------------------------------------------
    # Draining
    # ------------------------------------------------------------------

    async def _drain_events(self, *, limit: int) -> None:
        claimed: list[Dict[str, Any]] = []
        max_claims = max(1, limit)
        max_workers = max(1, settings.scheduler_max_workers)
        for _ in range(max_claims):
            event = self._store.claim_next_internal_event()
            if event is None:
                break
            claimed.append(event)

        if not claimed:
            return

        semaphore = asyncio.Semaphore(max_workers)

        async def _run_one(event: Dict[str, Any]) -> None:
            async with semaphore:
                event_type = str(event.get("type"))
                try:
                    if event_type == "cron":
                        await self._handle_cron(event)
                    else:
                        await self._handle_heartbeat(event)
                except Exception as exc:
                    logger.warning("Internal event failed: %s", exc, extra={"event_id": event.get("id")})
                    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                    run_id = int(payload.get("run_id") or 0)
                    status = self._status_for_exception(exc)
                    if run_id and self._schedule_retry_if_possible(run_id=run_id, event=event, status=status):
                        self._store.finish_internal_event(
                            event_id=int(event["id"]),
                            status="retried",
                            error=f"retry_scheduled_after_error:{exc}",
                        )
                        return

                    if run_id:
                        self._store.finish_scheduled_run(
                            run_id=run_id,
                            status=status,
                            error=str(exc),
                            error_type=type(exc).__name__,
                            error_message=str(exc),
                        )
                    self._store.finish_internal_event(event_id=int(event["id"]), status=status, error=str(exc))

        await asyncio.gather(*[_run_one(event) for event in claimed])

    async def _drain_internal_events(self, *, limit: int) -> None:
        """Backward-compatible alias used by tests and older callers."""
        await self._drain_events(limit=limit)

    async def _handle_cron(self, event: Dict[str, Any]) -> None:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        run_id = int(payload.get("run_id") or 0)
        delivery_mode = str(payload.get("delivery_mode") or "notify_and_inbox")
        execution_mode = str(payload.get("execution_mode") or "agent_instruction")
        title = str(payload.get("title") or "Scheduled automation")

        if run_id:
            self._store.mark_scheduled_run_running(run_id=run_id)

        result = (
            str(payload.get("instruction") or "")
            if execution_mode == "notify_only"
            else (await self._runtime.run_internal_event(event)).strip()
        )

        if run_id:
            self._store.finish_scheduled_run(run_id=run_id, status="succeeded", result_text=result)

        if result and delivery_mode != "silent":
            target_session_id = str(payload.get("target_session_id") or "global")
            self._store.create_conversation_event(
                user_id=str(event.get("user_id", "default_user")),
                session_id="global",
                event_type="automation_result",
                source_type="scheduled_run",
                source_id=run_id or int(event["id"]),
                title=title,
                content=result,
                metadata={
                    "internal_event_id": event.get("id"),
                    "trigger": "cron",
                    "target_session_id": target_session_id,
                },
            )
            if delivery_mode in {"notify", "notify_and_inbox"}:
                self._notifier.notify(title=title, message=result[:240])

        self._store.finish_internal_event(event_id=int(event["id"]), status="succeeded")

    async def _handle_heartbeat(self, event: Dict[str, Any]) -> None:
        result = (await self._runtime.run_internal_event(event)).strip()
        event_id = int(event["id"])
        if self._runtime.is_silent_internal_response(result):
            self._store.finish_internal_event(event_id=event_id, status="suppressed")
            return
        if result:
            self._store.create_conversation_event(
                user_id=str(event.get("user_id", "default_user")),
                session_id=str(event.get("session_id", "default_session")),
                event_type="heartbeat_notice",
                source_type=str(event.get("type", "internal_event")),
                source_id=event_id,
                title="Heartbeat",
                content=result,
                metadata={"source": event.get("source")},
            )
        self._store.finish_internal_event(event_id=event_id, status="succeeded")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _status_for_exception(exc: Exception) -> str:
        name = type(exc).__name__.lower()
        if "permission" in name:
            return "blocked"
        if "timeout" in name:
            return "timed_out"
        return "failed"

    def _schedule_retry_if_possible(self, *, run_id: int, event: Dict[str, Any], status: str) -> bool:
        if status == "blocked":
            return False

        run = self._store.get_scheduled_run(run_id=run_id)
        if not run:
            return False

        attempt = int(run.get("attempt") or 0)
        max_attempts = int(run.get("max_attempts") or 1)
        if attempt >= max_attempts:
            return False

        delay_seconds = max(5, settings.scheduler_retry_base_seconds) * (2 ** max(0, attempt - 1))
        retry_for = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat()
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}

        requeued = self._store.requeue_scheduled_run_for_retry(run_id=run_id, scheduled_for=retry_for)
        if not requeued:
            return False

        self._store.enqueue_internal_event(
            user_id=str(event.get("user_id", "default_user")),
            session_id=str(event.get("session_id", "global")),
            event_type=str(event.get("type", "cron")),
            source="retry",
            priority=min(95, int(event.get("priority") or 50) + 5),
            payload=payload,
            scheduled_for=retry_for,
            concurrency_key=str(event.get("concurrency_key") or event.get("session_id") or event.get("user_id") or "global"),
        )
        logger.warning(
            "Scheduled retry for run_id=%s attempt=%s/%s delay=%ss",
            run_id,
            attempt + 1,
            max_attempts,
            delay_seconds,
        )
        return True
