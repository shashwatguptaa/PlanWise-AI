import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.adaptive.router import router as adaptive_router
from src.adaptive.workers import health as worker_health
from src.agents import goals, publish, reminders
from src.analytics.router import router as analytics_router
from src.calendar import oauth
from src.calendar import router as calendar
from src.chat.router import router as chat_router
from src.planning.router import router as planning_router
from src.scheduler.router import router as schedule_router
from src.task.router import task_router
from src.telegram import bot
from src.telegram.router import router as telegram_router
from src.user.router import user_router
from src.utils.db import engine
from src.utils.settings import settings


@asynccontextmanager
async def lifespan(app):
    if not settings.EMBED_TELEGRAM:
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(
        target=bot.poll, args=(stop,), daemon=True, name="planwise-telegram"
    )
    thread.start()
    try:
        yield
    finally:
        stop.set()


production = settings.APP_ENV == "production"
app = FastAPI(
    title="PlanWise AI",
    version="0.9.1",
    lifespan=lifespan,
    openapi_url=None if production else "/openapi.json",
)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Do not echo credentials or document contents in validation errors.
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {k: err[k] for k in ("type", "loc", "msg")} for err in exc.errors()
            ]
        },
    )


app.include_router(analytics_router)
app.include_router(telegram_router)
app.include_router(user_router)
app.include_router(task_router)
app.include_router(planning_router)
app.include_router(oauth.router)
app.include_router(calendar.router)
app.include_router(adaptive_router)
app.include_router(schedule_router)
app.include_router(chat_router)
app.include_router(goals.router)
app.include_router(reminders.router)
app.include_router(publish.router)


@app.middleware("http")
async def limit_upload(request: Request, call_next):
    if request.url.path.rstrip("/") == "/chat/upload" and request.method == "POST":
        length = request.headers.get("content-length", "")
        if not length.isdecimal() or len(length) > 12:
            return JSONResponse(
                {"detail": "Include Content-Length for uploads"}, status_code=411
            )
        if int(length) > 11 * 1024 * 1024:
            return JSONResponse(
                {"detail": "Upload request exceeds 11 MiB"}, status_code=413
            )
    return await call_next(request)


@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1 FROM user_tasks LIMIT 1"))
    return {"status": "ok"}


@app.get("/live", include_in_schema=False)
def live():
    return {"status": "ok"}


@app.get("/ready", include_in_schema=False)
def ready():
    """Full stack readiness. A stalled queue does not trigger API restart loops."""
    try:
        health()
    except SQLAlchemyError:
        return JSONResponse({"status": "database unavailable"}, status_code=503)
    if not worker_health()["periodic_jobs_running"]:
        return JSONResponse({"status": "waiting for background jobs"}, status_code=503)
    return {"status": "ready"}
