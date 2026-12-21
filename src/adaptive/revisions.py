from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from src.adaptive.engine import Request, parse, solve
from src.adaptive.models import ExceptionWindow, Notice, Revision
from src.calendar import router as calendar
from src.calendar.models import Link
from src.planning.models import WorkSession
from src.planning.service import event, get, require, utc
from src.scheduler.service import naive
from src.task import controller as tasks
from src.telegram.models import Alert


def read(db, owner, key):
    row = db.query(Revision).filter_by(id=key, owner=owner).first()
    if not row:
        raise HTTPException(404, "Revision not found")
    return row


def view(row):
    return {
        "id": row.id,
        "state": row.state,
        "created": utc(row.created),
        **{k: v for k, v in row.details.items() if k != "fingerprint"},
    }


def save(db, owner, details, now):
    row = Revision(owner=owner, created=now, details=details)
    db.add(row)
    db.flush()
    return view(row)


def exception(db, owner, body):
    w = ExceptionWindow(
        owner=owner, start=naive(body.start), end=naive(body.end), label=body.label
    )
    db.add(w)
    db.flush()
    return w


def preview(db, owner, request, now):
    return save(db, owner, solve(db, owner, request, now), now)


def undo_inputs(db, owner, previous, now):
    require(previous.state == "confirmed", "Only a confirmed revision can be restored")
    data = previous.details
    require(not data.get("undo_of"), "Cannot undo a restoration")
    restore = {}
    removed = []
    for item in data["sessions"]:
        if not item["changed"]:
            continue
        sid = item["session_id"]
        r = get(db, owner, sid)
        require(
            r.status == "scheduled"
            and not r.locked
            and r.start > now
            and [r.start, r.end] == parse(item["after"]),
            "Session changed, locked or already started",
        )
        if item["before"]:
            restore[sid] = item["before"]
        else:
            require(not db.get(Link, sid), "Remove the linked Calendar copy first")
            removed.append(sid)
            r.status = "cancelled"
    if data.get("exception_id"):
        w = (
            db.query(ExceptionWindow)
            .filter_by(owner=owner, id=data["exception_id"])
            .first()
        )
        require(w is not None, "Exception already changed")
        db.delete(w)
    db.flush()
    return restore, removed


def undo(db, owner, key, now):
    previous = read(db, owner, key)
    req = Request(
        days=previous.details["request"]["days"], reason=f"Restore revision #{key}"
    )
    with db.begin_nested() as tx:
        restore, removed = undo_inputs(db, owner, previous, now)
        plan = solve(db, owner, req, now, restore=restore)
        plan.update(
            undo_of=key,
            cancel_sessions=removed,
            remove_exception=previous.details.get("exception_id"),
            note="Restores bookings only. Recorded progress, deadline changes and missed work are retained.",
        )
        tx.rollback()
    return save(db, owner, plan, now)


def confirm(db, owner, key, now):
    tasks.lock(db, owner)
    row = read(db, owner, key)
    if row.state == "confirmed":
        return view(row)
    require(row.state == "draft", "Revision already closed")
    data = row.details
    request = Request.model_validate(data["request"])
    if data.get("undo_of"):
        previous = read(db, owner, data["undo_of"])
        _, removed = undo_inputs(db, owner, previous, now)
        require(removed == data["cancel_sessions"], "Restoration changed")
        previous.state = "restored"
        for sid in removed:
            r = get(db, owner, sid)
            event(r, "cancelled", now, revision=key)
            r.finished_at = now
            db.query(Alert).filter_by(
                owner=owner, session_id=r.id, status="pending"
            ).update({"status": "cancelled"})
            db.query(Notice).filter_by(
                owner=owner, session_id=sid, status="pending"
            ).update({"status": "cancelled"})
    checked = solve(db, owner, request, now, reviewed=data)
    require(checked["sessions"] == data["sessions"], "Schedule changed. Preview again.")
    if request.unavailable:
        data["exception_id"] = exception(db, owner, request.unavailable).id
    for k, deadline in request.deadlines.items():
        tasks.apply(db, owner, tasks.get(db, owner, k), {"due_date": deadline})
    for k, n in request.remaining.items():
        tasks.apply(db, owner, tasks.get(db, owner, k), {"remaining_duration": n})
    for sid in request.missed:
        r = get(db, owner, sid)
        r.status = "missed"
        r.finished_at = now
        event(r, "missed", now, revision=key)
    for item in data["sessions"]:
        if not item["changed"]:
            continue
        k = item["task_id"]
        task = tasks.get(db, owner, k)
        start, end = parse(item["after"])
        if item["session_id"]:
            r = get(db, owner, item["session_id"])
            r.start, r.end = start, end
            event(r, "rescheduled", now, revision=key, snapshot=task)
            db.query(Alert).filter_by(
                owner=owner, session_id=r.id, status="pending"
            ).update({"status": "cancelled"})
            db.query(Notice).filter_by(
                owner=owner, session_id=r.id, status="pending"
            ).update({"status": "cancelled"})
        else:
            r = WorkSession(task_id=k, start=start, end=end)
            db.add(r)
            db.flush()
            item["session_id"] = r.id
            event(r, "scheduled", now, revision=key, snapshot=task)
        if task.status in ("pending", "missed"):
            tasks.apply(db, owner, task, {"status": "scheduled"})
        tasks.record(db, task, "revision", {"revision": key, "session": r.id})
    for sid in data.get("cancel_sessions", []):
        task = tasks.get(db, owner, get(db, owner, sid).task_id)
        if (
            task.status == "scheduled"
            and not db.query(WorkSession)
            .filter_by(task_id=task.id, status="scheduled")
            .first()
        ):
            tasks.apply(db, owner, task, {"status": "pending"})
    row.state = "confirmed"
    flag_modified(row, "details")
    db.flush()
    return view(row)


def reject(db, owner, key):
    tasks.lock(db, owner)
    row = read(db, owner, key)
    require(row.state == "draft", "Revision already closed")
    row.state = "rejected"
    return view(row)


def publish(db, user, key):
    """Patch only reviewed times. Recheck event identity and etags, including on retry."""
    row = read(db, user.id, key)
    require(row.state == "confirmed", "Confirm locally first")
    results = []
    for item in row.details["sessions"]:
        if not item["changed"]:
            continue
        sid = item["session_id"]
        try:
            tasks.lock(db, user.id)
            r = get(db, user.id, sid)
            require(
                r.status == "scheduled"
                and [r.start, r.end] == parse(item["after"])
                and tasks.get(db, user.id, r.task_id).title == item["title"],
                "Session changed",
            )
            link = db.get(Link, sid)
            if not link:
                require(not item["linked"], "Link removed. Review this session.")
                calendar.publish(sid, db, user)
            else:
                conn = calendar.connection(db, user.id)
                current = calendar.remote(conn, link)
                require(
                    current
                    and "dateTime" in current["start"]
                    and not current.get("recurrence"),
                    "Linked event changed",
                )
                when = [
                    calendar.google.instant(current[k], "UTC") for k in ("start", "end")
                ]
                if when != [r.start, r.end]:
                    require(
                        item["before"]
                        and when == parse(item["before"])
                        and link.etag
                        and link.etag == current["etag"],
                        "External edits detected. Reconcile first.",
                    )
                    calendar.validate(
                        db,
                        user.id,
                        r,
                        tasks.get(db, user.id, r.task_id),
                        link,
                        r.start,
                        r.end,
                    )
                    current = calendar.google.call(
                        conn,
                        "PATCH",
                        "/" + link.event_id,
                        etag=link.etag,
                        json=calendar.times(r.start, r.end),
                    ).json()
                link.etag = current["etag"]
                db.commit()
            results.append({"session_id": sid, "status": "synced"})
        except HTTPException as exc:
            db.rollback()
            results.append(
                {"session_id": sid, "status": "failed", "detail": exc.detail}
            )
    return results
