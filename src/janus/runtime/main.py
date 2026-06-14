from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import settings
from .notifier import LinuxNotifier
from .reminder_scheduler import ReminderScheduler
from .routes import router, runtime

notifier = LinuxNotifier(
    enabled=settings.notifications_enabled,
    app_name=settings.notification_app_name,
)
reminder_scheduler = ReminderScheduler(runtime=runtime, store=runtime.automation_store, notifier=notifier)


@asynccontextmanager
async def app_lifespan(_app: FastAPI):
    reminder_scheduler.start()
    try:
        yield
    finally:
        reminder_scheduler.stop()


app = FastAPI(title=settings.service_name, version=settings.version, lifespan=app_lifespan)
app.include_router(router)
