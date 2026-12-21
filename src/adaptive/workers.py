"""Periodic jobs are read-only for schedules. Only approved notices may be sent."""

import logging
import time

from celery import Celery
from redis import Redis
from redis.exceptions import RedisError

from src.utils.settings import settings

app = Celery("planwise", broker=settings.REDIS_URL)
app.conf.update(
    task_default_queue="planwise",
    task_ignore_result=True,
    accept_content=["json"],
    task_serializer="json",
    broker_connection_retry_on_startup=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "live-focus": {
            "task": "planwise.focus",
            "schedule": 60.0,
            "options": {"expires": 55},
        },
        "check-due": {
            "task": "planwise.tick",
            "schedule": 15.0,
            "options": {"expires": 30},
        },
        "check-conflicts": {
            "task": "planwise.monitor",
            "schedule": 300.0,
            "options": {"expires": 280},
        },
    },
)
log = logging.getLogger(__name__)


def redis():
    return Redis.from_url(
        settings.REDIS_URL, socket_timeout=1, socket_connect_timeout=1
    )


def health():
    try:
        client = redis()
        client.ping()
        heartbeat = client.get("planwise:last_tick")
        return {
            "redis": True,
            "periodic_jobs_running": bool(
                heartbeat and time.time() - float(heartbeat) < 60
            ),
            "last_tick_epoch": float(heartbeat) if heartbeat else None,
        }
    except (RedisError, ValueError):
        return {"redis": False, "periodic_jobs_running": False}


def session():
    # Load the same SQLAlchemy metadata as the API in a fresh worker process.
    import main  # noqa: F401
    from src.utils.db import LocalSession

    return LocalSession()


@app.task(name="planwise.tick")
def tick():
    from src.adaptive.models import Notice
    from src.task.models import utcnow
    from src.telegram import client, service
    from src.telegram.models import Alert

    with session() as db:
        if client.bot_id():
            service.summaries(db, utcnow())
            for (key,) in (
                db.query(Alert.id)
                .filter(Alert.status == "pending", Alert.due <= utcnow())
                .order_by(Alert.due)
                .limit(100)
            ):
                telegram_send.delay(key)
        for (key,) in (
            db.query(Notice.id)
            .filter(Notice.status == "pending", Notice.due <= utcnow())
            .order_by(Notice.due)
            .limit(100)
        ):
            send.delay(key)
    # Only a completed scan counts as healthy.
    redis().set("planwise:last_tick", str(time.time()), ex=120)


@app.task(name="planwise.send")
def send(key):
    from src.adaptive.delivery import dispatch
    from src.task.models import utcnow

    with session() as db:
        dispatch(db, key, utcnow())


@app.task(name="planwise.monitor")
def monitor():
    from src.adaptive.models import Monitor

    with session() as db:
        for (owner,) in db.query(Monitor.owner):
            scan.apply_async(args=[owner], expires=290)


@app.task(name="planwise.scan")
def scan(owner):
    from src.adaptive.models import Monitor
    from src.adaptive.monitor import inspect_plan
    from src.task.models import utcnow

    with session() as db:
        row = db.get(Monitor, owner)
        if not row:
            return
        try:
            result = inspect_plan(db, owner, utcnow(), reconcile=True)
            before = (row.findings or {}).get("busy_events")
            if before is not None:
                after = result["busy_events"]
                result["calendar_changes"] = {
                    k: {"old": before.get(k), "new": after.get(k)}
                    for k in before.keys() | after.keys()
                    if before.get(k) != after.get(k)
                }
            from fastapi import HTTPException

            from src.adaptive.engine import Request, solve
            from src.adaptive.models import Revision
            from src.adaptive.revisions import save

            if (
                result["conflicts"]
                and not result["links"]
                and not any(
                    c["reason"] == "elapsed_unconfirmed" for c in result["conflicts"]
                )
            ):
                try:
                    draft = solve(
                        db, owner, Request(reason="Background conflict check"), utcnow()
                    )
                    prior = (
                        db.get(Revision, (row.findings or {}).get("draft_id"))
                        if (row.findings or {}).get("draft_id")
                        else None
                    )
                    if draft["changed"]:
                        if (
                            prior
                            and prior.owner == owner
                            and prior.state in ("draft", "rejected")
                            and prior.details["fingerprint"] == draft["fingerprint"]
                            and prior.details["sessions"] == draft["sessions"]
                        ):
                            if prior.state == "draft":
                                result["draft_id"] = prior.id
                            else:
                                result["review"] = "Earlier recommendation rejected."
                        else:
                            result["draft_id"] = save(db, owner, draft, utcnow())["id"]
                except HTTPException as exc:
                    result["review"] = exc.detail
            row.findings = result
            row.checked = utcnow()
            db.commit()
        except Exception:  # noqa: BLE001 - isolate one failed account and suppress provider details
            db.rollback()
            log.warning("Schedule check failed for account %s", owner)
            row = db.get(Monitor, owner)
            if row:
                row.findings = {
                    **(row.findings or {}),
                    "error": "Check failed. Review Calendar authorization and retry.",
                }
                db.commit()


@app.task(name="planwise.telegram")
def telegram_send(key):
    from src.task.models import utcnow
    from src.telegram.service import dispatch

    with session() as db:
        dispatch(db, key, utcnow())


@app.task(name="planwise.focus")
def refresh_focus():
    from src.task.models import utcnow
    from src.telegram import client, menus

    if client.bot_id():
        with session() as db:
            menus.refresh_timers(db, utcnow())
