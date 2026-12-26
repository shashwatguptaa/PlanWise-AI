"""Private Telegram conversations. Use the same verified actions as the HTTP API."""

import io
import logging
import re
from datetime import timedelta
from difflib import get_close_matches
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException, UploadFile
from sqlalchemy.exc import IntegrityError

from src.adaptive import revisions
from src.adaptive.engine import Request, Window
from src.analytics import telegram as reports
from src.calendar import exports
from src.chat import guardrails, parser, usage
from src.chat import router as assistant
from src.planning import service as planning
from src.planning.availability import preferences
from src.planning.dtos import Finish, Pause
from src.task.models import utcnow
from src.telegram import (
    client,
    formatting,
    menus,
    onboarding,
    reminder_options,
    service,
)
from src.telegram import dashboard as ui
from src.telegram.models import Account, Alert, Cursor
from src.user import access
from src.user.models import UserModel
from src.utils.db import LocalSession
from src.utils.settings import settings

log = logging.getLogger(__name__)


def reply(db, a, result):
    a.conversation = result["conversation_id"]
    now = planning.utc(utcnow()).astimezone(ZoneInfo(preferences(db, a.owner).timezone))
    data = result.get("data")
    if (
        isinstance(data, list)
        and result["reply"].startswith("Showing ")
        and "open tasks" in result["reply"]
    ):
        db.commit()
        return ui.workspace(db, a, utcnow())
    if isinstance(data, dict) and data.get("analytics") is True:
        db.commit()
        return ui.Card(result["reply"], [[reports.STATS, ui.HOME]])
    if result.get("delivery"):
        conv = assistant.conversation(db, a.owner, a.conversation)
        buttons = reminder_options.buttons(conv.pending)
        return ui.Card(present(db, a, [result["reply"]]), buttons)
    if result.get("awaiting") in ("reminder_details", "tg_details", "wa_details"):
        if isinstance(data, dict) and data.get("advance_options"):
            conv = assistant.conversation(db, a.owner, a.conversation)
            token = exports.fingerprint(conv.pending)
            labels = {0: "At start", 60: "1 hour before"}
            rows = [
                [(labels.get(m, f"{m} minutes before"), f"copy:early_{m}:{token}")]
                for m in data["advance_options"]
            ]
            return ui.Card(present(db, a, [result["reply"]]), rows)
        if isinstance(data, dict) and data.get("choices"):
            conv = assistant.conversation(db, a.owner, a.conversation)
            token = exports.fingerprint(conv.pending)
            buttons = [
                (label, f"copy:{method}:{token}")
                for label, method in zip(data["choices"], ("am", "pm"), strict=True)
            ]
            return ui.Card(present(db, a, [result["reply"]]), [buttons])
        return present(db, a, [result["reply"]])
    if (
        result.get("awaiting") == "telegram"
        and a.enabled
        and isinstance(data, dict)
        and len(data.get("items", [])) == 1
    ):
        item = data["items"][0]
        if not item.get("session_id") and item.get("alerts"):
            conv = assistant.conversation(db, a.owner, a.conversation)
            token = exports.fingerprint(conv.pending)
            text = (
                reminder_options.summary(item, now)
                + "\nTelegram\n\n"
                + reminder_options.PROMPT
            )
            return ui.Card(
                present(db, a, [text]),
                [
                    [("Confirm Telegram", "copy:confirm:" + token)],
                    [("Cancel", "copy:cancel:" + token)],
                ],
            )
    if (
        result["reply"].startswith("Telegram reminders recorded")
        and len(data) == 1
        and data[0]["status"] == "pending"
    ):
        return present(
            db, a, ["✅ Reminder set · " + formatting.stamp(data[0]["due"], now)]
        )
    parts = formatting.blocks(result, now)
    if isinstance(data, dict) and "preserved_fixed" in data:
        rows = data["sessions"]
        moved = sum(r["changed"] and bool(r["before"]) for r in rows)
        added = sum(not r["before"] for r in rows)
        kept = len(data["preserved_fixed"]) + len(rows) - moved - added
        parts.insert(
            0,
            f"🔄 Revision #{data['id']}  ·  {moved} moved  ·  {added} new  ·  {kept} kept",
        )
        text = present(db, a, parts)
        buttons = [[("Why these changes?", f"ui:explain:{data['id']}"), ui.HOME]]
        if data["state"] == "draft" and len(formatting.pages(parts)) == 1:
            buttons.insert(
                0,
                [
                    ("Accept locally", f"ui:accept:{data['id']}"),
                    ("Reject", f"ui:reject:{data['id']}"),
                ],
            )
        return ui.Card(text, buttons)
    if options := result.get("calendar"):
        conv = assistant.conversation(db, a.owner, a.conversation)
        token = exports.fingerprint(conv.pending)
        buttons = []
        if options["telegram"]:
            buttons.append([("Preview Telegram reminders", "copy:telegram:" + token)])
        if options.get("google_url"):
            buttons.append([("Add to Google Calendar", options["google_url"])])
        file_key = (
            f"plan:{data['id']}" if result["awaiting"] == "publish" else "file:" + token
        )
        buttons.append([("Download calendar (.ics)", "copy:" + file_key)])
        if not options["connected"]:
            buttons.append([("Connect Google for sync", "calendar:connect")])
        if (
            result["awaiting"] == "publish"
            and len(data["sessions"]) > 1
            and not options["connected"]
        ):
            parts[0] += "\nFor one session, send /add followed by its session number."
        return ui.Card(present(db, a, parts), buttons)
    return present(db, a, parts)


def present(db, a, parts):
    pages = formatting.pages(parts)
    options = dict(a.options)
    if len(pages) > 1:
        options["pages"] = pages
    else:
        options.pop("pages", None)
    a.options = options
    db.commit()
    return page(pages, 1)


def page(pages, index):
    planning.require(
        isinstance(pages, list) and 1 <= index <= len(pages),
        "Page unavailable. Request the list again.",
    )
    text = pages[index - 1]
    if len(pages) > 1:
        text += f"\n\nPage {index}/{len(pages)}"
        if index < len(pages):
            text += f" · Next /page {index + 1}"
    return text


def timer(db, a, sid, action, now):
    body = Pause() if action == "pause" else Finish() if action == "complete" else None
    planning.transition(db, a.owner, sid, action, now, body)
    return ui.focus(db, a, now, sid)


def move(db, a, sid, now):
    r = planning.get(db, a.owner, sid)
    planning.require(
        r.status == "scheduled" and not r.locked and r.start > now,
        "Only unlocked future sessions can move.",
    )
    result = revisions.preview(
        db,
        a.owner,
        Request(
            reason=f"Move session #{sid}",
            unavailable=Window(
                start=planning.utc(r.start),
                end=planning.utc(r.end),
                label="Unavailable for original session",
            ),
        ),
        now,
    )
    from src.chat.models import Conversation

    # A fresh conversation avoids overwriting a pending action.
    conv = Conversation(owner=a.owner, pending={"kind": "revision", "id": result["id"]})
    db.add(conv)
    db.flush()
    return reply(
        db,
        a,
        {
            "conversation_id": conv.id,
            "reply": "Review this proposed move. The original slot will be marked unavailable. Reply 'confirm revision' to save locally or 'reject'.",
            "data": result,
        },
    )


def callback(db, a, value, now):
    action, _, key = value.partition(":")
    row = db.query(Alert).filter_by(key=key, owner=a.owner, status="sent").first()
    planning.require(
        row and service.valid(db, a, row), "This control is no longer active."
    )
    if action == "dismiss":
        row.status = "dismissed"
        db.commit()
        return "Reminder dismissed."
    if action == "snooze":
        due = now + timedelta(minutes=10)
        if row.session_id:
            s = planning.get(db, a.owner, row.session_id)
            planning.require(
                s.status == "scheduled" and s.end > due,
                "Session started or ends too soon for snooze.",
            )
        planning.require(
            row.due > now - timedelta(hours=12), "That reminder has expired."
        )
        service.put(db, a, row.payload, due, "snooze")
        row.status = "snoozed"
        db.commit()
        return "Reminder snoozed for 10 minutes. The booking time stays the same."
    planning.require(row.session_id, "This reminder has no work session.")
    if action == "move":
        return move(db, a, row.session_id, now)
    planning.require(
        action in ("start", "pause", "resume", "complete"), "Unknown timer action."
    )
    return timer(db, a, row.session_id, action, now)


def voice(info, owner):
    key = parser.Provider().GROQ_API_KEY.strip()
    planning.require(key, "Configure Groq for voice transcription.")
    guardrails.budget(owner)
    raw = client.download(info)
    usage.count(calls=1, voice=1)
    try:
        response = httpx.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": "Bearer " + key},
            data={"model": "whisper-large-v3-turbo"},
            files={"file": ("message.ogg", raw, "audio/ogg")},
            timeout=35,
        )
        if response.status_code == 429:
            usage.count(limited=1)
        response.raise_for_status()
        transcript = response.json()["text"].strip()
    except (httpx.HTTPError, KeyError, ValueError):
        raise HTTPException(502, "Could not transcribe the voice message.") from None
    guardrails.check_text(transcript)
    return (
        "Transcript (no action taken). Check it and send the corrected text as your request.\n\n"
        + transcript[:3000]
    )


def process(db, chat, msg, action, now):
    text = msg.get("text", "").strip()
    first_start = False
    if not action and text.startswith("/start "):
        if not service.link(db, chat, text.split(maxsplit=1)[1], now):
            return (
                "Invalid, expired or already used link. Request a new link in PlanWise."
            )
        text = "/start"
    a = db.query(Account).filter_by(bot=client.bot_id(), chat=str(chat)).first()
    if not a and not action and text == "/start":
        if chat == settings.TELEGRAM_ADMIN_ID:
            return "Owner account: sign in to PlanWise and use your private link."
        a = onboarding.register(db, chat, msg.get("from", {}), now)
        first_start = True
    if not a:
        return (
            "Sign in with /start or open your existing PlanWise account's private link."
        )
    if (
        msg.get("date")
        and not first_start
        and not action
        and msg["date"] < planning.utc(a.linked).timestamp() - 1
    ):
        return "Message predates this connection. Please resend."
    user = db.get(UserModel, a.owner)
    admin = onboarding.approve_owner(db, a, user)
    if action:
        text = ""
    if text == "/start":
        return onboarding.welcome(user, a.options.get("mode", "offline"))
    if not (
        msg.get("photo") or msg.get("document") or msg.get("voice")
    ) and re.fullmatch(r"(?:hi|hello|hey)(?: planwise)?[.!?]*", text, re.IGNORECASE):
        return "👋 Hello! What would you like to plan today?"
    if text in ("/privacy", "/delete") or (action and action.startswith("privacy:")):
        from src.telegram.privacy import controls

        key = action[8:] if action else ("delete" if text == "/delete" else "menu")
        return controls(db, a, user, now, key)
    if text == "/add" or text == "/export":
        return "Use /add SESSION_ID for a Google link or /export SCHEDULE_ID for a saved plan."
    if re.fullmatch(r"/add #?\d{1,10}", text):
        item = exports.session_items(db, a.owner, [int(text.split()[1].lstrip("#"))])[0]
        return ui.Card(
            "Review the time and alerts in Google before saving. Manual copies do not sync.",
            [[("Add to Google Calendar", exports.google_link(item))]],
        )
    if re.fullmatch(r"/export #?\d{1,10}", text):
        action = "copy:plan:" + text.split()[1].lstrip("#")
    if action and action.startswith("copy:"):
        _, method, key = action.split(":")
        if method == "plan" and key.isdecimal():
            items = exports.schedule(db, a.owner, int(key))
        else:
            conv = assistant.conversation(db, a.owner, a.conversation)
            planning.require(
                conv.pending and exports.fingerprint(conv.pending) == key,
                "This preview changed. Use the latest buttons.",
            )
            if method in ("keep", "change"):
                from src.task.controller import lock

                lock(db, a.owner)
                db.refresh(conv)
                pending = conv.pending or {}
                delivery = pending.get("delivery", {})
                planning.require(
                    delivery.get("review") and exports.fingerprint(pending) == key,
                    "This preview changed. Use the latest buttons.",
                )
                if method == "change":
                    fields = {
                        k: v
                        for k, v in pending["fields"].items()
                        if k not in ("clock", "end_clock", "choices")
                    }
                    conv.pending = {
                        "kind": "reminder_details",
                        "fields": fields,
                        "waiting": "clock",
                    }
                    return ui.Card(
                        present(
                            db,
                            a,
                            [
                                "What time should I remind you? You can also include a new date."
                            ],
                        )
                    )
                conv.pending = {**pending, "delivery": {**delivery, "review": False}}
                buttons = reminder_options.buttons(conv.pending)
                return ui.Card(present(db, a, [delivery["prompt"]]), buttons)
            if method.startswith("early_"):
                minutes = method[6:]
                planning.require(
                    conv.pending.get("waiting") == "advance"
                    and minutes in ("0", "5", "10", "15", "30", "60"),
                    "Use the latest reminder choices.",
                )
                req = assistant.Message(
                    message=minutes, conversation_id=a.conversation, mode="offline"
                )
                req._telegram = True
                return reply(db, a, assistant.respond(req, db, user))
            if method.startswith("send_"):
                commands = {
                    "send_telegram": "confirm telegram",
                    "send_google": "confirm reminder",
                    "send_both": "confirm both",
                    "send_cancel": "cancel",
                }
                planning.require(
                    method in commands and conv.pending.get("delivery"),
                    "Use the latest reminder buttons.",
                )
                req = assistant.Message(
                    message=commands[method],
                    conversation_id=a.conversation,
                    mode="offline",
                )
                req._telegram = True
                return ui.Card(reply(db, a, assistant.respond(req, db, user)), [])
            if method in ("am", "pm"):
                choices = conv.pending.get("fields", {}).get("choices", [])
                planning.require(len(choices) == 2, "Use the latest time choices.")
                req = assistant.Message(
                    message=choices[0 if method == "am" else 1],
                    conversation_id=a.conversation,
                    mode="offline",
                )
                req._telegram = True
                return reply(db, a, assistant.respond(req, db, user))
            if method in ("confirm", "cancel"):
                planning.require(
                    conv.pending["kind"] == "telegram",
                    "Use the latest reminder buttons.",
                )
                req = assistant.Message(
                    message="confirm telegram" if method == "confirm" else "cancel",
                    conversation_id=a.conversation,
                    mode="offline",
                )
                return reply(db, a, assistant.respond(req, db, user))
            if method == "telegram":
                req = assistant.Message(
                    message="Telegram only",
                    conversation_id=a.conversation,
                    mode="offline",
                )
                return reply(db, a, assistant.respond(req, db, user))
            planning.require(method == "file", "Unknown calendar action.")
            items = exports.preview_items(db, a.owner, conv.pending)
        content = exports.calendar_file(a.owner, items)
        db.rollback()
        client.calendar_file(chat, content)
        return None
    if text == "/calendar" or action in ("calendar:renew", "calendar:connect"):
        from src.calendar.oauth import Connection, telegram_link

        if action != "calendar:renew" and db.get(Connection, user.id):
            if a.conversation:
                conv = assistant.conversation(db, a.owner, a.conversation)
                pending = conv.pending or {}
                if pending.get("delivery", {}).get("manual"):
                    result = {"conversation_id": conv.id, "data": pending["preview"]}
                    local = planning.utc(now).astimezone(
                        ZoneInfo(preferences(db, a.owner).timezone)
                    )
                    reminder_options.prepare(db, a.owner, conv, result, local)
                    result["reply"] = (
                        "Google Calendar is connected.\n\n" + result["reply"]
                    )
                    return reply(db, a, result)
            return ui.Card(
                "Google Calendar is connected.\nReconnect with the same Google account to keep your event links.",
                [
                    [("Reconnect Google Calendar", "calendar:renew")],
                    [("Disconnect Google", "privacy:google")],
                    [ui.HOME],
                ],
            )
        return telegram_link(db, user, reconnect=action == "calendar:renew")
    if text == "/help" or action == "nav:help":
        return onboarding.help_card("")
    if action and action.startswith("help:"):
        return onboarding.help_card(action[5:])
    if text == "/delivery" or action == "nav:delivery":
        return onboarding.delivery(db, a, now)
    if text == "/usage" or action == "admin:usage":
        return (
            usage.report()
            if admin
            else "Usage is only available to the PlanWise owner."
        )
    if text == "/access" or action == "nav:access":
        return onboarding.access_card(user, admin)
    if action and action.startswith("admin:"):
        if not admin:
            return "Only the PlanWise owner can manage approvals."
        return onboarding.admin_card(db, action)
    if not action and text.split(maxsplit=1)[:1] == ["/code"]:
        if not admin:
            return "This command is only available to the PlanWise owner."
        username = text.partition(" ")[2].strip()
        if not username or len(username) > 64 or "\n" in username:
            return "Use /code followed by the exact PlanWise username."
        return onboarding.issue(db, username)
    if not action and text.split(maxsplit=1)[:1] == ["/verify"]:
        code = text.partition(" ")[2].strip()
        if not code.upper().startswith("PW-"):
            return "Use /verify with the private PW- code, not a username. Check /access for details."
        access.verify(db, user, code)
        return "Access approved. The trial limit has been removed."
    if action and action.startswith("stats:"):
        return reports.card(db, a, now, action[6:])
    if not action and text in {"/" + cmd for cmd in reports.COMMANDS}:
        return reports.card(db, a, now, text[1:])
    if action and action.startswith("ui:"):
        key = action[3:]
        if re.fullmatch(
            r"(start|pause|resume|complete|move|accept|reject):\d{1,10}", key
        ):
            verb, number = key.split(":")
            sid = int(number)
            if verb == "move":
                return move(db, a, sid, now)
            if verb in ("accept", "reject"):
                from src.chat.models import Conversation

                conv = db.get(Conversation, a.conversation) if a.conversation else None
                planning.require(
                    conv
                    and conv.owner == a.owner
                    and conv.pending == {"kind": "revision", "id": sid},
                    "This preview is stale. Review the revision again.",
                )
                text = "confirm revision" if verb == "accept" else "reject"
            else:
                return timer(db, a, sid, verb, now)
        elif re.fullmatch(r"extend:\d{1,10}:\d{1,12}", key):
            _, sid, end = key.split(":")
            return menus.extend(db, a, int(sid), int(end), now)
        elif key == "tomorrowplan":
            text = "plan tomorrow"
        elif key == "plan":
            text = "plan my day"
        else:
            return menus.menu(db, a, user, now, key)
    elif action:
        return callback(db, a, action, now)
    shortcuts = {
        "/home": "home",
        "good morning": "home",
        "/today": "day:0",
        "/tomorrow": "day:1",
        "/week": "week",
        "/chart": "chart",
        "/tasks": "tasks",
        "/settings": "settings",
    }
    if text.lower() in shortcuts:
        return menus.menu(db, a, user, now, shortcuts[text.lower()])
    if text == "/focus":
        from src.planning.availability import sessions
        from src.planning.models import WorkSession

        row = (
            sessions(db, a.owner)
            .filter(WorkSession.status.in_(["running", "paused"]))
            .order_by(WorkSession.running_since.desc())
            .first()
        )
        planning.require(row, "No active timer. Choose a session from /today.")
        return ui.focus(db, a, now, row.id)
    if text == "/test":
        when = now.replace(microsecond=0) + timedelta(minutes=1)
        item = {
            "title": "PlanWise delivery test",
            "start": planning.utc(when).isoformat(),
            "lead_minutes": [0],
        }
        service.queue(db, a.owner, [item], now)
        db.commit()
        due = ui.local(db, a, when)
        return ui.Card(
            f"🔔 Test queued · Telegram only\nDue {due:%I:%M %p} ({due.tzinfo}) · allow 15 seconds for processing.",
            [[("Check delivery", "nav:delivery")]],
        )
    if text == "/stop":
        a.options = {k: v for k, v in a.options.items() if k != "live"}
        a.enabled = False
        db.query(Alert).filter_by(owner=a.owner, status="pending").update(
            {"status": "cancelled"}
        )
        db.commit()
        return "Telegram reminders disabled. Enable them again in PlanWise preferences."
    if text == "/unlink":
        service.unlink(db, a.owner)
        return "Telegram disconnected."
    if text == "/new":
        a.conversation = None
        a.options = {k: v for k, v in a.options.items() if k != "pages"}
        db.commit()
        return "Fresh conversation started."
    if re.fullmatch(r"/task #?\d{1,10}", text):
        return ui.detail(db, a, now, int(text.split()[1].lstrip("#")))
    if text in ("/tasks", "/overdue"):
        action = "overdue" if text == "/overdue" else "list"
        msg, items = assistant.execute(
            db, user, None, {"action": action}, planning.utc(now)
        )
        return reply(
            db, a, {"conversation_id": a.conversation, "reply": msg, "data": items}
        )
    if re.fullmatch(r"/page \d{1,5}", text):
        return page(a.options.get("pages", ""), int(text.split()[1]))
    match = re.fullmatch(r"/timer (start|pause|resume|complete) (\d{1,10})", text)
    if match:
        return timer(db, a, int(match[2]), match[1], now)
    if re.fullmatch(r"/move \d{1,10}", text):
        return move(db, a, int(text.split()[1]), now)
    if msg.get("voice"):
        planning.require(
            a.options.get("voice"),
            "Voice is off. Opt in via PlanWise preferences to send audio to Groq.",
        )
        with access.request_slot(db, user), usage.track():
            return voice(msg["voice"], a.owner)
    mode = a.options.get("mode", "offline")
    if msg.get("photo") or msg.get("document"):
        if mode == "auto":
            mode = "offline"
        access.check(user)
        info = msg["photo"][-1] if msg.get("photo") else msg["document"]
        name = "photo.jpg" if msg.get("photo") else info.get("file_name", "upload")
        caption = (msg.get("caption") or "").strip() or "review attachment"
        if mode == "groq" and len(caption) > 2000:
            return "Shorten your caption first."
        data = client.download(info)
        file = UploadFile(io.BytesIO(data), filename=name)
        return reply(db, a, assistant.upload(db, user, file, caption, "auto", mode))
    if text.startswith("/"):
        commands = (
            list(shortcuts)
            + ["/" + c for c in reports.COMMANDS]
            + [
                "/start",
                "/access",
                "/calendar",
                "/privacy",
                "/delete",
                "/code",
                "/verify",
                "/help",
                "/test",
                "/delivery",
                "/stop",
                "/unlink",
                "/new",
                "/focus",
                "/overdue",
                "/task",
                "/page",
                "/timer",
                "/move",
            ]
        )
        match = get_close_matches(text.split()[0].lower(), commands, n=1, cutoff=0.7)
        if match:
            return f"Did you mean {match[0]}? See /help for examples."
    if not text or len(text) > 2000 or text.startswith("/"):
        return "Use /help or send a message up to 2,000 characters."
    req = assistant.Message(message=text, conversation_id=a.conversation, mode=mode)
    req._telegram = True
    return reply(db, a, assistant.respond(req, db, user))


def route(update):
    cb = update.get("callback_query", {})
    msg = cb.get("message") or update.get("message", {})
    sender = cb.get("from") or msg.get("from", {})
    chat = msg.get("chat", {})
    if (
        chat.get("type") != "private"
        or sender.get("is_bot")
        or not sender.get("id")
        or sender["id"] != chat.get("id")
        or msg.get("forward_origin")
    ):
        return
    if cb:
        client.api("answerCallbackQuery", callback_query_id=cb["id"])
        if not cb.get("data"):
            return
    try:
        with LocalSession() as db:
            text = process(db, chat["id"], msg, cb.get("data"), utcnow())
            if isinstance(text, ui.Card):
                menus.display(
                    db, chat["id"], text, msg.get("message_id") if cb else None
                )
                return
    except HTTPException as exc:
        text = str(exc.detail)
    except (ValueError, IntegrityError):
        text = "Could not use those details. Check the request or try /new."
    if text is not None:
        client.send(chat["id"], text)


def poll(stop):
    """One local long-poller. Persist a claim before processing to avoid replaying approvals."""
    if settings.TELEGRAM_ADMIN_ID and client.bot_id():
        with LocalSession() as db:
            owner = (
                db.query(Account)
                .filter_by(bot=client.bot_id(), chat=str(settings.TELEGRAM_ADMIN_ID))
                .first()
            )
            if owner:
                onboarding.approve_owner(db, owner, db.get(UserModel, owner.owner))
    while not stop.is_set():
        try:
            token, _ = client.config()
            if not token:
                stop.wait(4)
                continue
            bot = token.split(":")[0]
            with LocalSession() as db:
                cursor = db.get(Cursor, bot)
                offset = cursor.position if cursor else 0
            updates = client.api(
                "getUpdates",
                token=token,
                offset=offset,
                timeout=12,
                limit=10,
                allowed_updates=["message", "callback_query"],
            )
            if token != client.config()[0]:
                continue
            with LocalSession() as db:
                cursor = db.get(Cursor, bot)
                if not cursor:
                    db.add(Cursor(bot=bot, position=0, checked=utcnow()))
                else:
                    cursor.checked = utcnow()
                db.commit()
            for update in updates:
                if stop.is_set():
                    return
                with LocalSession() as db:
                    claimed = (
                        db.query(Cursor)
                        .filter(
                            Cursor.bot == bot, Cursor.position <= update["update_id"]
                        )
                        .update({"position": update["update_id"] + 1})
                    )
                    db.commit()
                if claimed:
                    route(update)
        except Exception as exc:  # noqa: BLE001 - isolate malformed updates without logging secrets
            log.warning(
                "Telegram processing failed (%s). Retrying.", type(exc).__name__
            )
            stop.wait(5)
