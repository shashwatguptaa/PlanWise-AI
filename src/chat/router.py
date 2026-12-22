import re
import subprocess
import sys
import threading
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from src.agents.workflow import run
from src.calendar import exports
from src.chat import guardrails, parser, usage
from src.chat.models import Conversation, Turn
from src.planning.availability import availability, preferences
from src.planning.router import DB, User
from src.scheduler import router as schedules
from src.task import controller as tasks
from src.task.dtos import TaskPatch, TaskSchema
from src.task.models import TaskModel, utcnow
from src.user import access

router = APIRouter(prefix="/chat", tags=["Assistant"])


class Message(BaseModel):
    _telegram: bool = PrivateAttr(default=False)
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = Field(None, gt=0)
    mode: Literal["auto", "offline", "groq"] = "auto"


@router.get("/status")
def status():
    return {
        "groq_configured": bool(parser.Provider().GROQ_API_KEY.strip()),
        "model": parser.MODEL,
        "offline_available": True,
    }


def conversation(db, owner, key):
    row = db.query(Conversation).filter_by(owner=owner, id=key).first()
    if not row:
        raise HTTPException(404, "Conversation not found")
    return row


@router.get("/conversations/{key}/calendar.ics")
def export_preview(key: int, db: DB, user: User):
    chat = conversation(db, user.id, key)
    return exports.download(user.id, exports.preview_items(db, user.id, chat.pending))


@router.get("/conversations")
def conversations(db: DB, user: User):
    return [
        {
            "id": c.id,
            "updated_at": c.updated_at.replace(tzinfo=UTC),
            "awaiting_reply": bool(c.pending),
        }
        for c in db.query(Conversation)
        .filter_by(owner=user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(100)
    ]


@router.get("/conversations/{key}")
def history(key: int, db: DB, user: User):
    conversation(db, user.id, key)
    return db.query(Turn).filter_by(conversation_id=key).order_by(Turn.id).all()


@router.delete("/conversations/{key}", status_code=204)
def forget(key: int, db: DB, user: User):
    db.delete(conversation(db, user.id, key))
    db.commit()


def identify(db, owner, intent):
    if intent.get("task_id"):
        return tasks.get(db, owner, intent["task_id"])
    if intent.get("title"):
        matches = (
            db.query(TaskModel)
            .filter_by(user_id=owner, title=intent["title"])
            .limit(2)
            .all()
        )
        if len(matches) == 1:
            return matches[0]
    return None


def preview(db, owner, chat, intent, now):
    action = intent["action"]
    task = None
    if action != "create":
        task = identify(db, owner, intent)
        if not task:
            return "Which task? Include its numeric ID in the request.", None
    if action == "create" and not intent.get("title"):
        return "Please include a task title.", None
    data = {}
    if action in ("create", "update"):
        if action == "create":
            data["title"] = intent["title"]
        if intent.get("minutes") is not None:
            data["estimated_duration"] = intent["minutes"]
        if intent.get("priority"):
            data["priority"] = intent["priority"]
        if intent.get("day") and not intent.get("clock"):
            chat.pending = {"kind": "clock", "intent": intent}
            return (
                f"What time on {intent['day']} is the deadline? Reply with a time such as 6 PM.",
                intent,
            )
        if intent.get("clock"):
            if not intent.get("day"):
                return "Include the deadline date and time in your request.", None
            due = datetime.combine(
                date.fromisoformat(intent["day"]),
                time.fromisoformat(intent["clock"]),
                now.tzinfo,
            )
            if (
                due.astimezone(UTC) <= now.astimezone(UTC)
                or due.astimezone(UTC).astimezone(now.tzinfo) != due
            ):
                return "Choose a valid future deadline in your local time.", None
            data["due_date"] = due.isoformat()
        if not data:
            return "Specify a new priority, estimate or deadline.", None
    elif action == "complete":
        data["is_completed"] = True
    schema = TaskSchema if action == "create" else TaskPatch
    data = schema.model_validate(data).model_dump(mode="json", exclude_unset=True)
    draft = {
        "action": action,
        "task_id": task.id if task else None,
        "title": task.title if task else data["title"],
        "changes": data,
    }
    chat.pending = {
        "kind": "confirm",
        "draft": draft,
        "previous": tasks.view(task) if task else None,
    }
    from fastapi.encoders import jsonable_encoder

    chat.pending = jsonable_encoder(chat.pending)
    return (
        f"{action.capitalize()} '{draft['title']}'? Review the details and reply confirm or cancel.",
        draft,
    )


def confirm(db, owner, pending):
    from fastapi.encoders import jsonable_encoder

    draft = pending["draft"]
    action = draft["action"]
    if action == "create":
        task = TaskModel(user_id=owner, source="chat")
        data = TaskSchema.model_validate(draft["changes"])
    else:
        task = tasks.get(db, owner, draft["task_id"])
        if jsonable_encoder(tasks.view(task)) != pending["previous"]:
            raise HTTPException(409, "Task changed. Cancel and repeat the request.")
        if action == "delete":
            db.delete(task)
            return "Task deleted.", {"task_id": draft["task_id"]}
        data = TaskPatch.model_validate(draft["changes"])
    result = tasks.apply(db, owner, task, data.model_dump(exclude_unset=True))
    tasks.check_graph(db, owner)
    return f"Saved task #{task.id}: {task.title}", result


def execute(db, user, chat, intent, now):
    action = intent["action"]
    if action == "clarify":
        return intent.get("question") or "Please rephrase your request.", None
    if action in ("create", "update", "delete", "complete"):
        return preview(db, user.id, chat, intent, now)
    if action in ("list", "overdue"):
        query = db.query(TaskModel).filter(
            TaskModel.user_id == user.id,
            TaskModel.status.not_in(["completed", "cancelled"]),
        )
        if action == "overdue":
            query = query.filter(TaskModel.due_date < utcnow())
        items = [tasks.view(t) for t in query.order_by(TaskModel.id).limit(100)]
        return (
            f"Showing {len(items)} {action if action == 'overdue' else 'open'} tasks.",
            items,
        )
    day = date.fromisoformat(intent["day"]) if intent.get("day") else now.date()
    if abs((day - now.date()).days) > 730:
        raise ValueError("date outside range")
    if action == "availability":
        slots = availability(db, user.id, day, preferences(db, user.id), utcnow())
        return (
            f"{len(slots['slots'])} free windows on {day}, with {slots['remaining_capacity']} minutes left in your daily budget.",
            slots,
        )
    days = intent.get("days") or (7 if action == "plan" else 1)
    if not 1 <= days <= 30:
        raise ValueError("invalid window")
    if action == "agenda":
        rows = schedules.agenda(db, user, day, days)
        for row in rows:
            row["title"] = tasks.get(db, user.id, row["task_id"]).title
        return f"{len(rows)} sessions starting from {day}.", rows
    raise HTTPException(422, "Unrecognized planning command")


@router.post("/message")
def message(body: Message, db: DB, user: User):
    return respond(body, db, user)


def respond(body, db, user, document=None):
    """Use the returned conversation_id for follow-ups. Auto uses Groq when configured."""
    owner = user.id
    text = body.message
    guardrails.check_text(text)
    if document:
        guardrails.check_text(document["text"])
        guardrails.check_text(document["name"])
    now = (
        utcnow()
        .replace(tzinfo=UTC)
        .astimezone(ZoneInfo(preferences(db, owner).timezone))
    )
    chat = (
        conversation(db, owner, body.conversation_id)
        if body.conversation_id
        else Conversation(owner=owner)
    )
    if not document and access.followup(chat.pending, text):
        return process_turn(body, db, user, chat, now, document)
    with access.request_slot(db, user):
        return process_turn(body, db, user, chat, now, document)


def process_turn(body, db, user, chat, now, document):
    with usage.track() as stats:
        result = _process_turn(body, db, user, chat, now, document)
        if stats["hits"] and not stats["calls"]:
            result["source"] = "cache"
        elif stats["calls"] and not stats["fallbacks"]:
            result["source"] = "groq"
        return result


def _process_turn(body, db, user, chat, now, document):
    text = body.message
    owner = user.id
    if document:
        chat.memory = {"document": document}
    try:
        from src.analytics import chat as analytics

        result = None if document else analytics.respond(db, owner, chat, text, now)
        if result is None:
            token = guardrails.account.set(owner)
            try:
                result = run(db, user, chat, body, now, execute, confirm)
            finally:
                guardrails.account.reset(token)
        source, reply, data = result["source"], result["reply"], result.get("data")
    except (ValueError, ValidationError, OverflowError) as exc:
        raise HTTPException(
            422, "Check the date, duration and task details and try again."
        ) from exc
    if (
        chat.pending
        and chat.pending.get("kind") == "reminder"
        and data == chat.pending.get("preview")
    ):
        chat.memory = {
            **(chat.memory or {}),
            "subject": data["title"],
            "subject_day": None,
        }
    chat.updated_at = utcnow()
    db.add(chat)
    db.flush()
    result = {
        "conversation_id": chat.id,
        "source": source,
        "reply": reply,
        "awaiting": chat.pending["kind"] if chat.pending else None,
        "data": data,
    }
    if (
        body._telegram
        and result["awaiting"] == "reminder"
        and "id" not in chat.pending
        and data == chat.pending.get("preview")
        and data["type"] == "event"
    ):
        from src.telegram import reminder_options

        reminder_options.prepare(db, owner, chat, result, now)
    else:
        exports.choices(db, owner, result, chat.pending)
    db.add(Turn(conversation_id=chat.id, message=text, reply=result["reply"]))
    db.commit()
    return result


readers = threading.BoundedSemaphore(2)


@router.post("/upload")
def upload(
    db: DB,
    user: User,
    file: UploadFile,
    message: str = Form("show document", min_length=1, max_length=2000),
    kind: Literal["auto", "poster", "syllabus", "timetable"] = Form("auto"),
    mode: Literal["offline", "groq"] = Form("offline"),
):
    """Start a conversation per attachment. Only explicit Groq mode shares extracted text externally."""
    access.check(user)
    name = Path(file.filename or "").name[:255]
    ext = Path(name).suffix.lower()[1:]
    if ext not in {"png", "jpg", "jpeg", "pdf", "docx", "xlsx"}:
        raise HTTPException(415, "Use PNG, JPEG, PDF, DOCX or XLSX")
    raw = file.file.read(10 * 1024 * 1024 + 1)
    if len(raw) > 10 * 1024 * 1024:
        raise HTTPException(413, "Maximum upload is 10 MiB")
    if not readers.acquire(blocking=False):
        raise HTTPException(429, "Readers busy. Try again shortly.")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("extraction.py")), ext],
            input=raw,
            capture_output=True,
            timeout=90,
            check=True,
        )
        text = result.stdout.decode("utf8").strip(" \r\n")
        if not text:
            raise HTTPException(422, "No readable text found")
    except subprocess.SubprocessError as exc:
        raise HTTPException(
            422,
            "Unreadable, locked or oversized document. Try a clearer or smaller file.",
        ) from exc
    finally:
        readers.release()
    from src.agents import timetable

    if kind == "auto":
        if (
            re.search(r"timetable|classes|class schedule", message, re.IGNORECASE)
            or len(re.findall(timetable.DAY, text, re.IGNORECASE)) >= 2
            and re.search(timetable.SPAN, text, re.IGNORECASE)
        ):
            kind = "timetable"
        elif re.search(
            r"syllabus|study plan|exam|cover this", message, re.IGNORECASE
        ) or re.search(r"(?im)^\s*(unit|module|chapter)\b", text):
            kind = "syllabus"
        else:
            kind = "poster"
    if not message.strip():
        raise HTTPException(422, "Include a message")
    reply = respond(
        Message(message=message, mode=mode),
        db,
        user,
        {"name": name, "text": text, "type": kind},
    )
    return {**reply, "document": {"name": name, "type": kind, "characters": len(text)}}
