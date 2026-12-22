import hashlib
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from src.planning.availability import MINUTE, bounds, preferences
from src.planning.models import WorkSession
from src.planning.service import get, require, utc
from src.scheduler.service import naive
from src.task import controller as tasks
from src.task.models import TaskModel
from src.telegram import client
from src.telegram.models import Account, Alert


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def connected(db, owner):
    a = db.get(Account, owner)
    return a if a and a.chat and a.bot == client.bot_id() else None


def target(a):
    return digest(f"{a.bot}:{a.owner}:{a.chat}:{a.linked}") if a else ""


def link(db, chat, code, now):
    claimed = db.query(Account).filter(
        Account.bot == client.bot_id(),
        Account.code == digest(code),
        Account.expires > now,
        Account.chat.is_(None),
    )
    try:
        if claimed.update(
            {"chat": str(chat), "code": None, "expires": None, "linked": now},
            synchronize_session=False,
        ):
            db.commit()
            return True
    except IntegrityError:
        pass
    db.rollback()
    return False


def unlink(db, owner):
    from src.calendar.models import Pending
    from src.user.models import Credential

    tasks.lock(db, owner)
    db.query(Credential).filter_by(user_id=owner, purpose="calendar").delete()
    db.query(Pending).filter_by(user_id=owner).delete()
    db.query(Alert).filter_by(owner=owner).delete()
    db.query(Account).filter_by(owner=owner).delete()
    db.commit()


def put(db, a, item, due, kind="reminder"):
    sid = item.get("session_id")
    code = digest(f"{target(a)}:{sid}:{item['title']}:{item['start']}:{due}:{kind}")
    row = db.query(Alert).filter_by(owner=a.owner, fingerprint=code).first()
    if not row:
        row = Alert(
            owner=a.owner,
            session_id=sid,
            key=secrets.token_urlsafe(16),
            fingerprint=code,
            due=due,
            payload={**item, "type": kind, "target": target(a)},
        )
        db.add(row)
        db.flush()
    elif row.status == "cancelled":
        row.status = "pending"
        row.key = secrets.token_urlsafe(16)
    return row


def queue(db, owner, items, now, expected=None):
    tasks.lock(db, owner)
    a = connected(db, owner)
    require(a and a.enabled, "Link Telegram and enable reminders first.")
    require(
        expected is None or expected == target(a),
        "Telegram link changed. Request a fresh preview.",
    )
    result = []
    for item in items:
        start = naive(datetime.fromisoformat(item["start"]))
        sid = item.get("session_id")
        if sid:
            row = get(db, owner, sid)
            require(
                row.status == "scheduled"
                and row.start == start
                and tasks.get(db, owner, row.task_id).title == item["title"],
                "Session changed. Review first.",
            )
        for lead in item["lead_minutes"]:
            due = start - MINUTE * lead
            require(
                due > now,
                "A reminder time has passed. Ask for less advance notice or say 'at start'.",
            )
            notice = put(db, a, item, due)
            result.append({"id": notice.id, "status": notice.status, "due": utc(due)})
    return result


def buttons(alert):
    key = alert.key
    result = [[("Snooze 10 min", f"snooze:{key}"), ("Dismiss", f"dismiss:{key}")]]
    if alert.session_id:
        result.append([("Start", f"start:{key}"), ("Reschedule", f"move:{key}")])
        result.append([("Session details", f"ui:session:{alert.session_id}")])
    return result


def valid(db, a, row):
    if not a or row.payload["target"] != target(a):
        return False
    if row.session_id:
        s = db.get(WorkSession, row.session_id)
        if not s or s.start != naive(datetime.fromisoformat(row.payload["start"])):
            return False
        t = db.get(TaskModel, s.task_id)
        return bool(
            t
            and t.user_id == a.owner
            and t.title == row.payload["title"]
            and t.status not in ("completed", "cancelled")
            and s.status in ("scheduled", "running", "paused")
        )
    return True


def dispatch(db, key, now):
    count = (
        db.query(Alert)
        .filter(Alert.id == key, Alert.status == "pending", Alert.due <= now)
        .update({"status": "sending"})
    )
    if not count:
        db.rollback()
        return
    row = db.get(Alert, key)
    a = connected(db, row.owner)
    item = row.payload
    if (
        not valid(db, a, row)
        or not a.enabled
        or now > row.due + timedelta(minutes=5)
        or (row.session_id and get(db, row.owner, row.session_id).status != "scheduled")
    ):
        row.status = "skipped"
        db.commit()
        return
    summary = item["type"] in ("daily", "weekly", "evening", "monthly")
    if summary and not a.options.get(item["type"]):
        row.status = "cancelled"
        db.commit()
        return
    chat = a.chat
    text = item["title"]
    if not summary:
        zone = ZoneInfo(preferences(db, row.owner).timezone)
        start = datetime.fromisoformat(item["start"]).astimezone(zone)
        text = f"⏰ PlanWise reminder\n{text}\n\n{start:%a, %d %b · %I:%M %p}"
        if row.session_id:
            session = get(db, row.owner, row.session_id)
            end = utc(session.end).astimezone(zone)
            text += f" – {end:%I:%M %p}"
        if now - row.due >= timedelta(seconds=30):
            due = utc(row.due).astimezone(zone)
            sent = utc(now).astimezone(zone)
            text += f"\nScheduled alert · {due:%I:%M %p}\nDispatch · {sent:%I:%M %p}"
        if a.options.get("style") == "detailed" or (
            row.session_id and a.options.get("style") != "minimal"
        ):
            text += f"\n{zone}"
        if row.session_id and a.options.get("style") == "detailed":
            text += f" · Session #{row.session_id}"
    controls = buttons(row)
    if summary:
        controls = [[("Timeline", "ui:day:0"), ("Home", "ui:home")]]
        controls.append([("My stats", "stats:stats"), ("Review tasks", "ui:tasks")])
        if item["type"] == "evening":
            controls.append(
                [("Plan tomorrow", "ui:tomorrowplan"), ("Leave unchanged", "ui:home")]
            )
        if item["type"] == "weekly":
            controls.append([("View chart", "ui:chart")])
    db.commit()
    try:
        client.send(chat, text, controls)
        row.status = "sent"
    except HTTPException as exc:
        row.status = "failed" if exc.status_code == 429 else "unknown"
    db.commit()


def report(db, owner, now, kind):
    from src.analytics.chat import review
    from src.analytics.service import DAY, Report

    r = Report(db, owner, now)
    if kind == "monthly":
        return "Monthly review\n" + review(r.compare("monthly", r.today - DAY))
    if kind == "weekly":
        return "Weekly review\n" + review(r.compare("weekly"))
    if kind == "evening":
        return "Evening review\n" + review(r.compare("daily"))
    zone = r.zone
    first, last = bounds(r.today, r.prefs)
    rows = [s for s in r.rows if first <= s.start < last]
    lines = [
        f"{utc(s.start).astimezone(zone):%H:%M}  #{s.id}  {tasks.get(db, owner, s.task_id).title} ({s.status})"
        for s in rows
        if s.status != "cancelled"
    ]
    return "Today in PlanWise\n" + ("\n".join(lines) or "No sessions scheduled.")


def summaries(db, now):
    for a in db.query(Account).filter(
        Account.chat.is_not(None),
        Account.enabled.is_(True),
        Account.bot == client.bot_id(),
    ):
        if not any(a.options.get(k) for k in ("daily", "weekly", "evening", "monthly")):
            continue
        zone = ZoneInfo(preferences(db, a.owner).timezone)
        local = utc(now).astimezone(zone)
        for kind in ("daily", "weekly", "evening", "monthly"):
            if kind == "monthly" and local.day != 1:
                continue
            if not a.options.get(kind) or kind == "weekly" and local.weekday() != 0:
                continue
            when = local.replace(
                hour=a.options.get("evening_hour", 21)
                if kind == "evening"
                else a.options.get("hour", 8),
                minute=0,
                second=0,
                microsecond=0,
            )
            if timedelta(0) <= local - when < timedelta(minutes=5) and a.options.get(
                kind + "_date"
            ) != str(local.date()):
                put(
                    db,
                    a,
                    {
                        "start": when.isoformat(),
                        "title": report(db, a.owner, now, kind),
                    },
                    naive(when),
                    kind,
                )
                a.options = {**a.options, kind + "_date": str(local.date())}
    db.commit()
