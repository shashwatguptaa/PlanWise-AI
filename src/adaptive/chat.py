"""Only direct user messages may authorize a revision or a WhatsApp send."""

import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from src.adaptive import delivery, monitor, revisions
from src.adaptive.engine import Request, Window
from src.adaptive.models import Revision
from src.agents import activity_text, documents, reminders
from src.chat import language, parser
from src.planning.service import require
from src.scheduler import router as schedules
from src.scheduler.service import naive
from src.task import controller as tasks
from src.task.models import TaskModel
from src.telegram import service as telegram


def show(chat, data):
    chat.pending = {"kind": "revision", "id": data["id"]}
    return {
        "reply": f"Review revision #{data['id']} with {data['changed']} changed or new bookings. Reply 'confirm revision' to save locally or 'reject'. Google Calendar and WhatsApp require separate approval.",
        "data": data,
    }


def channel_preview(db, chat, owner, items, channel):
    if channel == "telegram":
        require(items, "No sessions to notify")
        account = telegram.connected(db, owner)
        chat.pending = {
            "kind": "telegram",
            "items": items,
            "target": telegram.target(account),
        }
        for item in items:
            item["alerts"] = [
                (
                    datetime.fromisoformat(item["start"]) - timedelta(minutes=m)
                ).isoformat()
                for m in item["lead_minutes"]
            ]
        action = (
            "Reply 'confirm Telegram', change the lead or 'cancel'."
            if account and account.enabled
            else "Link Telegram and enable reminders, then request a new preview."
        )
        return {
            "reply": "Telegram only. No Calendar events or WhatsApp messages. "
            + action,
            "data": {"items": items, "linked": bool(account)},
        }

    require(items, "No sessions to notify")
    chat.pending = {
        "kind": "whatsapp",
        "items": items,
        "target": delivery.target(owner),
    }
    for item in items:
        item["alerts"] = [
            (datetime.fromisoformat(item["start"]) - timedelta(minutes=m)).isoformat()
            for m in item["lead_minutes"]
        ]
    status = delivery.status(owner)
    text = (
        "Reply 'confirm WhatsApp' to authorize sending these reminders or 'cancel'."
        if status["configured"]
        else "WhatsApp needs a configured sender, approved template and verified recipient. Configure them and preview again."
    )
    return {
        "reply": "WhatsApp only. No Google events will be created. " + text,
        "data": {**status, "items": items},
    }


def class_items(series, now):
    items = []
    for item in series:
        start = datetime.fromisoformat(item["start"]["dateTime"]).astimezone(
            ZoneInfo(item["start"]["timeZone"])
        )
        lead = item["reminders"]["overrides"][0]["minutes"]
        for i in range(int(item["recurrence"][0].split("=")[-1])):
            when = start + timedelta(weeks=i)
            if (
                "EXDATE:" + when.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
                in item["recurrence"]
            ):
                continue
            if naive(when) - timedelta(minutes=lead) <= naive(now):
                continue
            items.append(
                {
                    "title": " - ".join(
                        filter(None, [item["summary"], item["location"]])
                    ),
                    "start": when.isoformat(),
                    "lead_minutes": [lead],
                }
            )
    return items


def handle(db, user, chat, body, now, check):
    owner = user.id
    pending = chat.pending or {}
    kind = pending.get("kind")
    cmd = body.message.lower().strip(" .!?")
    clock = naive(now)
    review = re.fullmatch(r"(?:show|compare|review) revision #?(\d+)", cmd)
    if review:
        data = revisions.view(revisions.read(db, owner, int(review[1])))
        if data["state"] == "draft":
            return show(chat, data)
        return {"reply": "Before and after times for this revision.", "data": data}
    if (
        body._telegram
        and kind in (None, "reminder_details", "reminder")
        and re.search(activity_text.BOTH_CHANNELS, cmd)
        and activity_text.matches(cmd)
    ):
        return None
    telegram_requested = bool(re.search(r"\btelegram\b", cmd))
    if telegram_requested and re.search(r"\bwhats\s*app\b", cmd):
        return {"reply": "Choose Telegram or WhatsApp separately for each preview."}
    channel = (
        "telegram"
        if telegram_requested or kind in ("telegram", "tg_grid", "tg_details")
        else "whatsapp"
    )
    label = "Telegram" if channel == "telegram" else "WhatsApp"
    sender = telegram if channel == "telegram" else delivery
    details_kind, grid_kind = (
        ("tg_details", "tg_grid")
        if channel == "telegram"
        else ("wa_details", "wa_grid")
    )

    def prepare_channel(chat, owner, items):
        return channel_preview(db, chat, owner, items, channel)

    if cmd in ("confirm whatsapp", "confirm telegram"):
        if cmd != f"confirm {channel}":
            return {"reply": "Confirm only the channel shown in the preview."}
        if kind != channel:
            return {"reply": f"Request a {label} preview first."}
        check()
        result = sender.queue(db, owner, pending["items"], clock, pending["target"])
        chat.pending = None
        return {
            "reply": f"{label} reminders recorded. No Calendar events created.",
            "data": result,
        }
    if kind in ("telegram", "whatsapp") and cmd == "at start":
        return prepare_channel(
            chat, owner, [{**item, "lead_minutes": [0]} for item in pending["items"]]
        )
    if kind in ("telegram", "whatsapp") and re.fullmatch(activity_text.LEADS, cmd):
        leads = activity_text.extract(cmd, now, {})["leads"]
        return prepare_channel(
            chat, owner, [{**item, "lead_minutes": leads} for item in pending["items"]]
        )
    if kind in ("telegram", "whatsapp") and cmd in ("cancel", "no", "reject"):
        chat.pending = None
        return {"reply": f"{label} preview cancelled. No reminders queued."}
    if kind in ("telegram", "whatsapp") and cmd not in ("cancel", "reject", "no"):
        return {"reply": f"Use 'confirm {label}' or 'cancel'. Nothing has been sent."}
    if (
        kind in (details_kind, grid_kind)
        or re.search(r"\b(?:whats\s*app|telegram)\b", cmd)
        and not re.search(
            r"\b(?:no|without|never|don't|not|disable|cancel|stop)\s+(?:use\s+)?(?:whats\s*app|telegram)",
            cmd,
        )
    ):
        if cmd in ("cancel", "no", "reject"):
            chat.pending = None
            return {"reply": "Reminder preview cancelled."}
        doc = (chat.memory or {}).get("document", {})
        if kind in ("timetable", grid_kind, "timetable_details") or (
            chat.id is None and doc.get("type") == "timetable"
        ):
            if kind != "timetable" or re.search("before|early|prior", cmd):
                result = documents.handle(
                    db, user, chat, body, now, check, lambda draft: {}
                )
                if not result or (chat.pending or {}).get("kind") != "timetable":
                    chat.pending = {"kind": grid_kind}
                    return result or {
                        "reply": f"Please supply the semester dates for {label} reminders."
                    }
            items = class_items(chat.pending["series"], now)
            data = prepare_channel(chat, owner, items)
            data["reply"] = (
                f"{len(items)} individual future alerts. Past alerts are excluded. No calendar time is reserved. "
                + data["reply"]
            )
            return data
        if kind in ("publish", "revision_saved") or re.search(r"\bsession #?\d+", cmd):
            if kind == "publish":
                rows = schedules.get(db, owner, pending["id"]).plan["sessions"]
                ids = [r["session_id"] for r in rows]
            elif kind == "revision_saved":
                rows = revisions.read(db, owner, pending["id"]).details["sessions"]
                ids = [r["session_id"] for r in rows if r["changed"]]
            else:
                ids = [int(re.search(r"\bsession #?(\d+)", cmd)[1])]
            f = activity_text.extract(
                " ".join(re.findall(activity_text.LEADS, cmd)), now, {}
            )
            return prepare_channel(
                chat, owner, delivery.preview(db, owner, ids, f.get("leads", [None])[0])
            )
        require(
            kind
            not in ("schedule", "goal", "revision", "timetable", "timetable_details"),
            f"Confirm local work before choosing {label} for sessions.",
        )
        if kind == "reminder_details":
            pending = {**pending, "kind": details_kind}
            kind = details_kind
        if kind == "reminder":
            require("id" not in pending, "Cancel the event edit first.")
            info = pending["preview"]
        else:
            raw = re.sub(
                r"\b(?:(?:via|on|by|through|using|over|send (?:a )?)\s+)?(?:whats\s*app|telegram)(?: only)?\b",
                "",
                body.message,
                flags=re.IGNORECASE,
            )
            raw = re.sub(
                r"\b(?:do not|don't|without|no)\s+(?:sync(?:ing)? (?:to )?)?(?:google )?calendar\b",
                "",
                raw,
                flags=re.IGNORECASE,
            )
            result = reminders.prepare(
                db,
                owner,
                chat,
                language.normalize(raw.strip()),
                now,
                pending
                if kind == details_kind
                else (
                    {"fields": documents.poster(doc, cmd, now)}
                    if doc.get("type") == "poster"
                    and (chat.id is None or "poster" in cmd)
                    else {}
                ),
                title_key=parser.Provider().GROQ_API_KEY.strip()
                if body.mode != "offline"
                else "",
            )
            if chat.pending["kind"] == "reminder_details":
                chat.pending = {**chat.pending, "kind": details_kind}
                return result
            info = result["data"]
            if (
                body._telegram
                and channel == "telegram"
                and info["type"] == "event"
                and not info["blocking"]
            ):
                chat.pending = {
                    **chat.pending,
                    "fields": {**chat.pending["fields"], "channel": "telegram"},
                }
                return result
        require(
            info["type"] == "event", f"{label}-only reminders require a specific time."
        )
        return prepare_channel(
            chat, owner, [{k: info[k] for k in ("title", "start", "lead_minutes")}]
        )
    if cmd == "confirm revision":
        if kind != "revision":
            return {"reply": "Request a revision preview first."}
        check()
        data = revisions.confirm(db, owner, pending["id"], clock)
        chat.pending = {"kind": "revision_saved", "id": data["id"]}
        return {
            "reply": "Revision saved locally. Say 'publish revision' to update Google, 'Telegram only' or 'WhatsApp only' for reminders or 'cancel' to finish. Previously published events stay unchanged until synced.",
            "data": data,
        }
    if cmd == "publish revision":
        if kind != "revision_saved":
            return {"reply": "Confirm a revision first."}
        check()
        data = revisions.publish(db, user, pending["id"])
        return {
            "reply": "Review Calendar results. Retry failed sessions after resolving conflicts.",
            "data": data,
        }
    if kind == "revision" and cmd in ("cancel", "reject", "no"):
        check()
        revisions.reject(db, owner, pending["id"])
        chat.pending = None
        return {"reply": "Revision rejected. No sessions moved."}
    if cmd in (
        "show schedule history",
        "schedule history",
        "what changed yesterday",
        "what did you change yesterday",
        "compare my current and previous schedules",
        "show my previous schedule",
    ):
        rows = (
            db.query(Revision)
            .filter_by(owner=owner)
            .order_by(Revision.id.desc())
            .limit(20)
            .all()
        )
        if "yesterday" in cmd:
            rows = [
                r
                for r in rows
                if r.created.replace(tzinfo=UTC).astimezone(now.tzinfo).date()
                == now.date() - timedelta(days=1)
            ]
        return {
            "reply": "Revision history with before and after times.",
            "data": [revisions.view(r) for r in rows],
        }
    if re.fullmatch(
        r"undo (?:the )?(?:last rescheduling|last revision|revision #?\d+)", cmd
    ):
        key = re.search(r"\d+", cmd)
        row = (
            db.query(Revision)
            .filter_by(owner=owner, state="confirmed")
            .order_by(Revision.id.desc())
            .first()
        )
        require(key or row, "No confirmed revision to restore")
        return show(
            chat, revisions.undo(db, owner, int(key[0]) if key else row.id, clock)
        )
    if cmd in (
        "show conflicts",
        "check conflicts",
        "show deadline risks",
        "check deadline risks",
        "reconcile calendar",
    ):
        return {
            "reply": "Review conflicts, external changes and workload.",
            "data": monitor.inspect_plan(db, owner, clock, reconcile=True),
        }
    if not re.search(
        r"\b(?:reschedule|replan|adjust my schedule|unavailable|move all my flexible tasks|bring forward|use freed time|missed session|prioritize task)\b",
        cmd,
    ):
        return None
    if (
        cmd == "replan syllabus"
        or "postpon" in cmd
        and (chat.memory or {}).get("document")
    ):
        return None
    date_match = re.search(activity_text.DAY, cmd, re.IGNORECASE)
    request = Request(
        reason=body.message[:300],
        advance=bool(re.search("bring forward|freed time|earlier", cmd)),
    )
    for i, weekday in enumerate(
        ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    ):
        if re.search(rf"(?:keep|leave|exclude) {weekday}s? (?:free|off)", cmd):
            request.exclude_days.append(i)
    if "this week" in cmd:
        request.days = 7 - now.weekday()
    if date_match and ("unavailable" in cmd or "meeting" in cmd or "busy" in cmd):
        day = parser.parse_day(date_match[0], now.date())
        clocks = re.findall(activity_text.CLOCK, cmd, re.IGNORECASE)
        if len(clocks) not in (0, 2):
            return {"reply": "Include both start and end times or specify a full day."}
        start, end = (
            [
                datetime.combine(
                    day, time.fromisoformat(parser.parse_clock(c)), now.tzinfo
                )
                for c in clocks
            ]
            if clocks
            else (
                datetime.combine(day, time.min, now.tzinfo),
                datetime.combine(day + timedelta(days=1), time.min, now.tzinfo),
            )
        )
        request.unavailable = Window(start=start, end=end)
        request.days = max(request.days, (day - now.date()).days + 1)
        require(request.days <= 30, "Choose a date within 30 days")
    elif "unavailable" in cmd or "meeting" in cmd:
        return {
            "reply": "Include a date and time range, e.g. 'unavailable tomorrow 11 AM to 3 PM'."
        }
    sid = re.search(r"missed session #?(\d+)", cmd)
    if sid:
        request.missed = [int(sid[1])]
    task = re.search(r"task #?(\d+)", cmd)
    left = re.search(r"(\d+)\s*(hours?|minutes?) (?:left|remaining)", cmd)
    named = (
        [
            t
            for t in db.query(TaskModel).filter(
                TaskModel.user_id == owner,
                TaskModel.status.not_in(["completed", "cancelled"]),
            )
            if len(t.title) > 2
            and re.search(r"\b" + re.escape(t.title.lower()) + r"\b", cmd)
        ]
        if not task
        else []
    )
    if task or len(named) == 1:
        task_id = int(task[1]) if task else named[0].id
        request.task_ids = [task_id]
        if re.search(r"\b(?:deadline|due)\b", cmd):
            times = re.findall(activity_text.CLOCK, cmd, re.IGNORECASE)
            if not date_match or len(times) != 1:
                return {
                    "reply": "Include a deadline date and time, e.g. 'reschedule task #3 due tomorrow 6 PM'."
                }
            request.deadlines = {
                task_id: datetime.combine(
                    parser.parse_day(date_match[0], now.date()),
                    time.fromisoformat(parser.parse_clock(times[0])),
                    now.tzinfo,
                )
            }
        completed = re.search(r"completed (\d+|one|two|an?) (hours?|minutes?)", cmd)
        if completed and not left:
            minutes = activity_text.duration(completed[1] + " " + completed[2])
            row = tasks.get(db, owner, task_id)
            require(
                row.remaining_duration and row.remaining_duration > minutes,
                "Specify minutes left or mark the task complete.",
            )
            request.remaining = {task_id: row.remaining_duration - minutes}
        if left:
            request.remaining = {
                task_id: int(left[1]) * (60 if left[2].startswith("hour") else 1)
            }
    elif left or "completed " in cmd or "urgent" in cmd or "deadline" in cmd:
        matches = [
            t
            for t in db.query(TaskModel).filter(
                TaskModel.user_id == owner,
                TaskModel.status.not_in(["completed", "cancelled"]),
            )
            if t.title.lower() in cmd
        ]
        if len(matches) == 1:
            return {
                "reply": f"Confirm the amount still outstanding using 'reschedule task #{matches[0].id} with 90 minutes left', replacing 90 with the actual minutes."
            }
        return {
            "reply": "Include the task number, e.g. 'reschedule task #4 with 90 minutes left'."
        }
    return show(chat, revisions.preview(db, owner, request, clock))
