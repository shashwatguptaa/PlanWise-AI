from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from src.adaptive import delivery, monitor, revisions, workers
from src.adaptive.engine import Request, Window
from src.adaptive.models import ExceptionWindow, Monitor, Notice, Revision
from src.planning.dtos import Input
from src.planning.router import DB, User
from src.planning.service import event, get, require, utc
from src.task.controller import lock
from src.task.models import utcnow

router = APIRouter(tags=["Adaptive scheduling"])


@router.post("/reschedule/preview")
def preview(body: Request, db: DB, user: User):
    data = revisions.preview(db, user.id, body, utcnow())
    db.commit()
    return data


@router.get("/reschedule/history")
def history(db: DB, user: User):
    return [
        revisions.view(r)
        for r in db.query(Revision)
        .filter_by(owner=user.id)
        .order_by(Revision.id.desc())
        .limit(50)
    ]


@router.get("/reschedule/{key}")
def detail(key: int, db: DB, user: User):
    return revisions.view(revisions.read(db, user.id, key))


@router.post("/reschedule/{key}/confirm")
def confirm(key: int, db: DB, user: User):
    result = revisions.confirm(db, user.id, key, utcnow())
    db.commit()
    return result


@router.post("/reschedule/{key}/reject")
def reject(key: int, db: DB, user: User):
    result = revisions.reject(db, user.id, key)
    db.commit()
    return result


@router.post("/reschedule/{key}/undo")
def undo(key: int, db: DB, user: User):
    result = revisions.undo(db, user.id, key, utcnow())
    db.commit()
    return result


@router.post("/reschedule/{key}/publish")
def publish(key: int, db: DB, user: User, approved: Literal["yes"]):
    return revisions.publish(db, user, key)


@router.post("/availability/exceptions")
def block(body: Window, db: DB, user: User):
    lock(db, user.id)
    w = revisions.exception(db, user.id, body)
    db.commit()
    return {"id": w.id, "start": utc(w.start), "end": utc(w.end), "label": w.label}


@router.get("/availability/exceptions")
def exceptions(db: DB, user: User):
    return [
        {"id": w.id, "start": utc(w.start), "end": utc(w.end), "label": w.label}
        for w in db.query(ExceptionWindow).filter_by(owner=user.id)
    ]


@router.delete("/availability/exceptions/{key}", status_code=204)
def remove(key: int, db: DB, user: User):
    lock(db, user.id)
    if not db.query(ExceptionWindow).filter_by(owner=user.id, id=key).delete():
        raise HTTPException(404, "Exception not found")
    db.commit()


@router.patch("/sessions/{key}/lock")
def protect(key: int, locked: bool, db: DB, user: User):
    lock(db, user.id)
    row = get(db, user.id, key)
    require(row.status == "scheduled", "Only scheduled sessions can be locked")
    row.locked = locked
    event(row, "locked" if locked else "unlocked", utcnow())
    db.commit()
    return {"session_id": key, "locked": locked}


@router.get("/schedules/risks")
def risks(db: DB, user: User, days: int = Query(7, ge=1, le=30)):
    result = monitor.inspect_plan(db, user.id, utcnow(), days)
    return {"risks": result["risks"], "note": result["note"]}


@router.get("/schedules/conflicts")
def conflicts(db: DB, user: User, days: int = Query(7, ge=1, le=30)):
    return monitor.inspect_plan(db, user.id, utcnow(), days)["conflicts"]


@router.post("/calendar/reconcile")
def reconcile(db: DB, user: User, days: int = Query(7, ge=1, le=30)):
    """Read-only comparison. Explicit import via /calendar/sync."""
    result = monitor.inspect_plan(db, user.id, utcnow(), days, reconcile=True)
    db.commit()
    return result


@router.put("/workers/monitor")
def enable(enabled: bool, db: DB, user: User):
    lock(db, user.id)
    if enabled and not db.get(Monitor, user.id):
        db.add(Monitor(owner=user.id))
    if not enabled:
        db.query(Monitor).filter_by(owner=user.id).delete()
    db.commit()
    return {"monitor": enabled}


@router.get("/workers/status")
def health(db: DB, user: User):
    row = db.get(Monitor, user.id)
    return {
        **workers.health(),
        "whatsapp": delivery.status(user.id),
        "monitor": bool(row),
        "checked": utc(row.checked) if row else None,
        "findings": row.findings if row else None,
    }


class WhatsApp(Input):
    session_ids: list[int] = Field(min_length=1, max_length=150)
    minutes_before: int | None = Field(None, ge=0, le=40320)
    consent: bool = False


@router.post("/notifications/whatsapp")
def whatsapp(body: WhatsApp, db: DB, user: User):
    """Preview unless consent=true. Does not publish to Calendar."""
    items = delivery.preview(db, user.id, body.session_ids, body.minutes_before)
    if not body.consent:
        return {"preview": items, **delivery.status(user.id)}
    result = delivery.queue(db, user.id, items, utcnow())
    db.commit()
    return result


@router.get("/notifications/whatsapp")
def notices(db: DB, user: User):
    return [
        {
            "id": r.id,
            "session_id": r.session_id,
            "due": utc(r.due),
            "status": r.status,
            "title": r.payload["title"],
        }
        for r in db.query(Notice)
        .filter_by(owner=user.id)
        .order_by(Notice.id.desc())
        .limit(200)
    ]


@router.delete("/notifications/whatsapp/{key}", status_code=204)
def cancel(key: int, db: DB, user: User):
    require(
        db.query(Notice)
        .filter_by(id=key, owner=user.id, status="pending")
        .update({"status": "cancelled"}),
        "No pending reminder found",
    )
    db.commit()
