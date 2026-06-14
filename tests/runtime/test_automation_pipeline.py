import asyncio
import time
from pathlib import Path



from janus.runtime.automations import AutomationStore, HEARTBEAT_SILENCE_TOKEN  # noqa: E402
from janus.runtime.reminder_scheduler import ReminderScheduler  # noqa: E402
from janus.runtime.config import settings  # noqa: E402


class FakeRuntime:
    def __init__(self, response: str = "automation done") -> None:
        self.response = response
        self.events = []

    async def run_internal_event(self, event):
        self.events.append(event)
        return self.response

    def is_silent_internal_response(self, text: str) -> bool:
        return text.strip().upper() == HEARTBEAT_SILENCE_TOKEN


class FakeNotifier:
    def __init__(self) -> None:
        self.notifications = []

    def notify(self, *, title: str, message: str) -> bool:
        self.notifications.append((title, message))
        return True


def _scheduler(store: AutomationStore, runtime: FakeRuntime | None = None) -> ReminderScheduler:
    scheduler = ReminderScheduler(runtime=runtime or FakeRuntime(), store=store, notifier=FakeNotifier())
    # Keep legacy behavior for most tests unless a test explicitly wants startup policy.
    scheduler._startup_policy_applied = True
    return scheduler


def _create_intent(
    store: AutomationStore,
    *,
    due: str = "2020-01-01T00:00:00Z",
    status: str = "active",
    execution_mode: str = "agent_instruction",
    recurrence_type: str = "none",
    interval_minutes: int = 0,
    target_session_id: str = "s1",
) -> int:
    intent_id = store.create_scheduled_intent(
        user_id="u1",
        title="Due automation",
        instruction="say done",
        trigger_at=due,
        target_session_id=target_session_id,
        delivery_mode="inbox",
        execution_mode=execution_mode,
        recurrence_type=recurrence_type,
        interval_minutes=interval_minutes,
    )
    if status == "cancelled":
        store.cancel_scheduled_intent(user_id="u1", intent_id=intent_id)
    return intent_id


def test_due_scheduled_intent_creates_run_and_internal_event(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    intent_id = _create_intent(store)
    scheduler = _scheduler(store)

    scheduler._enqueue_due_scheduled_intents()

    runs = store.list_scheduled_runs(user_id="u1")
    assert len(runs) == 1
    assert runs[0]["scheduled_intent_id"] == intent_id
    assert runs[0]["run_reason"] == "scheduled"

    event = store.claim_next_internal_event()
    assert event is not None
    assert event["type"] == "cron"
    assert event["payload"]["run_id"] == runs[0]["id"]


def test_cron_executes_in_isolated_session_and_creates_visible_event(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    _create_intent(store)
    runtime = FakeRuntime("isolated result")
    scheduler = _scheduler(store, runtime)

    asyncio.run(scheduler._tick())

    assert runtime.events[0]["type"] == "cron"
    payload = runtime.events[0]["payload"]
    assert payload["execution_session_id"]
    assert payload["execution_session_id"] != payload["target_session_id"]
    events = store.list_conversation_events(user_id="u1", session_id="global", status="all")
    assert len(events) == 1
    assert events[0]["event_type"] == "automation_result"
    assert events[0]["content"] == "isolated result"
    runs = store.list_scheduled_runs(user_id="u1")
    assert runs[0]["status"] == "succeeded"


def test_heartbeat_silent_response_is_suppressed(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    runtime = FakeRuntime(HEARTBEAT_SILENCE_TOKEN)
    scheduler = _scheduler(store, runtime)

    store.enqueue_internal_event(
        user_id="default_user",
        session_id="default_session",
        event_type="heartbeat",
        source="test",
        payload={},
        concurrency_key="default_session",
    )
    asyncio.run(scheduler._drain_internal_events(limit=1))

    assert runtime.events[0]["type"] == "heartbeat"
    events = store.list_conversation_events(user_id="default_user", session_id="default_session", status="all")
    assert events == []
    internal = store.get_internal_event(event_id=1)
    assert internal is not None
    assert internal["status"] == "suppressed"


def test_heartbeat_content_creates_visible_event(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    runtime = FakeRuntime("You should look at this.")
    scheduler = _scheduler(store, runtime)

    store.enqueue_internal_event(
        user_id="default_user",
        session_id="default_session",
        event_type="heartbeat",
        source="test",
        payload={},
        concurrency_key="default_session",
    )
    asyncio.run(scheduler._drain_internal_events(limit=1))

    events = store.list_conversation_events(user_id="default_user", session_id="default_session", status="all")
    assert len(events) == 1
    assert events[0]["event_type"] == "heartbeat_notice"
    assert events[0]["content"] == "You should look at this."


def test_cancelled_intent_does_not_execute(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    _create_intent(store, status="cancelled")

    _scheduler(store)._enqueue_due_scheduled_intents()

    assert store.list_scheduled_runs(user_id="u1") == []
    assert store.claim_next_internal_event() is None


def test_repeated_ticks_do_not_duplicate_same_run(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    _create_intent(store)
    scheduler = _scheduler(store)

    scheduler._enqueue_due_scheduled_intents()
    scheduler._enqueue_due_scheduled_intents()

    runs = store.list_scheduled_runs(user_id="u1")
    assert len(runs) == 1


def test_run_now_creates_manual_run_without_modifying_next_trigger(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    intent_id = _create_intent(store, due="2030-01-01T00:00:00Z")
    before = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)
    assert before is not None

    run_id = store.enqueue_manual_run(user_id="u1", intent_id=intent_id, request_id="req-1")
    after = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)
    assert run_id is not None
    assert after is not None
    assert after["next_trigger_at"] == before["next_trigger_at"]
    run = store.get_scheduled_run(run_id=run_id)
    assert run is not None
    assert run["run_reason"] == "manual"
    assert run["idempotency_key"] == f"scheduled_intent:{intent_id}:manual:req-1"


def test_daily_recurring_intent_advances_next_trigger_and_stays_active(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    intent_id = _create_intent(store, due="2020-01-01T08:00:00Z", recurrence_type="daily")
    scheduler = _scheduler(store)

    scheduler._enqueue_due_scheduled_intents()

    intent = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)
    assert intent is not None
    assert intent["status"] == "active"
    assert intent["next_trigger_at"] is not None
    assert intent["next_trigger_at"] > "2020-01-01T08:00:00+00:00"
    assert len(store.list_scheduled_runs(user_id="u1")) == 1


def test_weekly_recurring_intent_advances_next_trigger_and_stays_active(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    intent_id = _create_intent(store, due="2020-01-06T09:00:00Z", recurrence_type="weekly")

    _scheduler(store)._enqueue_due_scheduled_intents()

    intent = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)
    assert intent is not None
    assert intent["status"] == "active"
    assert intent["next_trigger_at"] is not None
    assert intent["next_trigger_at"] > "2020-01-06T09:00:00+00:00"


def test_interval_recurring_intent_advances_by_interval(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    intent_id = _create_intent(
        store,
        due="2020-01-01T00:00:00Z",
        recurrence_type="interval_minutes",
        interval_minutes=90,
    )

    _scheduler(store)._enqueue_due_scheduled_intents()

    intent = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)
    assert intent is not None
    assert intent["status"] == "active"
    assert intent["interval_minutes"] == 90
    assert intent["next_trigger_at"] is not None


def test_run_now_does_not_modify_recurring_next_trigger(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    intent_id = _create_intent(store, due="2030-01-01T08:00:00Z", recurrence_type="daily")
    before = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)
    assert before is not None

    run_id = store.enqueue_manual_run(user_id="u1", intent_id=intent_id, request_id="manual-daily")
    after = store.get_scheduled_intent(user_id="u1", intent_id=intent_id)

    assert run_id is not None
    assert after is not None
    assert after["next_trigger_at"] == before["next_trigger_at"]
    assert after["status"] == "active"


def test_internal_event_concurrency_key_blocks_second_claim(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    first = store.enqueue_internal_event(user_id="u1", session_id="s1", event_type="heartbeat", source="test", payload={}, concurrency_key="s1")
    second = store.enqueue_internal_event(user_id="u1", session_id="s1", event_type="heartbeat", source="test", payload={}, concurrency_key="s1")

    claimed = store.claim_next_internal_event()
    assert claimed is not None
    assert claimed["id"] == first
    assert store.claim_next_internal_event() is None

    store.finish_internal_event(event_id=first, status="succeeded")
    claimed_second = store.claim_next_internal_event()
    assert claimed_second is not None
    assert claimed_second["id"] == second


def test_run_errors_are_persisted(tmp_path: Path) -> None:
    class BrokenRuntime(FakeRuntime):
        async def run_internal_event(self, event):
            raise RuntimeError("boom")

    store = AutomationStore(tmp_path / "runtime.db")
    store.DEFAULT_MAX_ATTEMPTS = 1
    intent_id = store.create_scheduled_intent(
        user_id="u1",
        title="Broken",
        instruction="break",
        trigger_at="2020-01-01T00:00:00Z",
        target_session_id="s1",
        delivery_mode="inbox",
        execution_mode="agent_instruction",
    )
    scheduler = _scheduler(store, BrokenRuntime())

    asyncio.run(scheduler._tick())

    runs = store.list_scheduled_runs(user_id="u1")
    assert len(runs) == 1
    assert runs[0]["scheduled_intent_id"] == intent_id
    assert runs[0]["status"] == "failed"
    assert runs[0]["error_type"] == "RuntimeError"
    assert runs[0]["error_message"] == "boom"


def test_run_error_is_retried_when_attempt_budget_allows(tmp_path: Path) -> None:
    class BrokenRuntime(FakeRuntime):
        async def run_internal_event(self, event):
            raise RuntimeError("boom")

    store = AutomationStore(tmp_path / "runtime.db")
    _create_intent(store)
    scheduler = _scheduler(store, BrokenRuntime())

    # First tick fails and should enqueue retry instead of terminal failure.
    asyncio.run(scheduler._tick())

    runs = store.list_scheduled_runs(user_id="u1")
    assert len(runs) == 1
    assert runs[0]["status"] == "queued"
    assert int(runs[0]["attempt"]) == 1

    # A retry internal event should exist with source=retry.
    with store._connect() as conn:  # test-only low-level check
        row = conn.execute("SELECT COUNT(*) AS c FROM internal_events WHERE source = 'retry'").fetchone()
        assert row is not None
        assert int(row["c"]) >= 1


def test_stale_running_work_is_recovered(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    _create_intent(store)
    scheduler = _scheduler(store)

    scheduler._enqueue_due_scheduled_intents()
    event = store.claim_next_internal_event()
    assert event is not None
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    run_id = int(payload.get("run_id") or 0)
    assert run_id > 0
    assert store.mark_scheduled_run_running(run_id=run_id) is True

    # Force both rows to appear stale.
    with store._connect() as conn:
        conn.execute("UPDATE internal_events SET claimed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (int(event["id"]),))
        conn.execute("UPDATE scheduled_runs SET started_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (run_id,))
        conn.commit()

    scheduler._recover_stale_work()

    recovered_event = store.get_internal_event(event_id=int(event["id"]))
    assert recovered_event is not None
    assert recovered_event["status"] == "queued"

    run = store.get_scheduled_run(run_id=run_id)
    assert run is not None
    assert run["status"] == "queued"


def test_scheduler_processes_different_lanes_in_parallel(tmp_path: Path) -> None:
    class SlowRuntime(FakeRuntime):
        async def run_internal_event(self, event):
            await asyncio.sleep(0.35)
            self.events.append(event)
            return "ok"

    store = AutomationStore(tmp_path / "runtime.db")
    _create_intent(store, target_session_id="lane-a")
    _create_intent(store, target_session_id="lane-b")
    scheduler = _scheduler(store, SlowRuntime())

    start = time.perf_counter()
    asyncio.run(scheduler._tick())
    end = time.perf_counter()

    elapsed = end - start
    # Sequential would be ~0.7s; parallel should stay comfortably below that.
    assert elapsed < 0.65


def test_startup_does_not_catch_up_overdue_automations(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "runtime.db")
    one_shot_id = _create_intent(store, due="2020-01-01T00:00:00Z", recurrence_type="none")
    recurring_id = _create_intent(store, due="2020-01-01T00:00:00Z", recurrence_type="daily")
    scheduler = _scheduler(store)

    assert settings.scheduler_catch_up_on_start is False
    scheduler._startup_policy_applied = False
    scheduler._startup_utc = "2030-01-01T00:00:00+00:00"
    scheduler._apply_startup_backlog_policy_once()

    # No pending work should be executed retroactively.
    assert store.list_scheduled_runs(user_id="u1") == []
    assert store.claim_next_internal_event() is None

    one_shot = store.get_scheduled_intent(user_id="u1", intent_id=one_shot_id)
    recurring = store.get_scheduled_intent(user_id="u1", intent_id=recurring_id)
    assert one_shot is not None and one_shot["status"] == "completed"
    assert recurring is not None and recurring["status"] == "active"
    assert recurring["next_trigger_at"] is not None
    assert recurring["next_trigger_at"] > "2030-01-01T00:00:00+00:00"
