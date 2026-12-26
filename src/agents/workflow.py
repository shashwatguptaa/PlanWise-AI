"""LangGraph routes requests. Only exact user commands can enter approval nodes."""

import re
from copy import deepcopy
from typing import TypedDict

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph

from src.adaptive import chat as adaptive_chat
from src.agents import (
    activity_text,
    checklist,
    cleanup,
    documents,
    goals,
    publish,
    reminders,
)
from src.calendar.models import Connection
from src.chat import guardrails, language, parser, usage
from src.scheduler import options
from src.scheduler import router as schedules
from src.task.controller import lock


class State(TypedDict, total=False):
    route: str
    source: str
    goal_id: int
    ids: list[int]
    reply: str
    data: object


def run(db, user, chat, body, now, execute, confirm):
    text = language.normalize(body.message)
    command = text.lower().strip(" .!")
    pending = chat.pending or {}
    kind = pending.get("kind")
    if not kind:
        text = activity_text.short_event(text)
    key = parser.Provider().GROQ_API_KEY.strip() if body.mode != "offline" else ""
    graph = StateGraph(State)
    intent = {}
    selected = {}
    memory = chat.memory or {}

    def route(_):
        if (
            kind == "reminder"
            and pending.get("delivery")
            and command
            in (
                "confirm telegram",
                "confirm both",
                "confirm reminder",
                "confirm event",
                "confirm birthday",
                "yes",
                "approve",
                "confirm",
            )
        ):
            from src.telegram import reminder_options

            choice = {
                "confirm telegram": "telegram",
                "confirm both": "both",
                "confirm reminder": "google",
                "confirm event": "google",
            }.get(command)
            if not choice:
                return {
                    "route": "done",
                    "reply": "Choose a delivery option on the reminder above.",
                }
            check()
            return {
                "route": "done",
                **reminder_options.confirm(db, user.id, chat, choice, now),
            }
        change = adaptive_chat.handle(db, user, chat, body, now, check)
        if change is not None:
            return {"route": "done", **change}
        doc_result = documents.handle(db, user, chat, body, now, check, review)
        if doc_result is not None:
            return {"route": "done", **doc_result}
        if (
            kind == "confirm"
            and pending["draft"]["action"] == "delete"
            and command in ("yes", "approve")
        ):
            return {
                "route": "done",
                "reply": "To delete this task, review the preview and reply 'confirm' or 'cancel'.",
            }
        if command == "confirm google tasks":
            if kind != "checklist":
                return {
                    "route": "done",
                    "reply": "First request a Google Tasks preview.",
                }
            return {"route": "publish_checklist"}
        if checklist.requested(command):
            return {"route": "done", **checklist.preview(db, user.id, chat, text, now)}
        if command == "confirm delete":
            if kind != "delete_event":
                return {"route": "done", "reply": "Preview the event deletion first."}
            return {"route": "publish_reminder"}
        if command in (
            "show my events",
            "list my events",
            "show my reminders",
            "list reminders",
            "list birthdays",
        ):
            return {
                "route": "done",
                "reply": "Standalone Calendar activities saved by PlanWise.",
                "data": reminders.activities(db, user),
            }
        management = reminders.manage(db, user.id, chat, command, now)
        if management:
            return {"route": "done", **management}
        if command.startswith("confirm remove"):
            if kind != "unpublish":
                return {
                    "route": "done",
                    "reply": "Request an event preview first. Nothing removed.",
                }
            return {"route": "remove_events"}
        if kind == "unpublish" and re.fullmatch(r"only sessions? [0-9, ]+", command):
            return {"route": "done", **cleanup.narrow(chat, pending, command)}
        if kind == "unpublish" and command in ("confirm", "yes", "approve"):
            return {
                "route": "done",
                "reply": f"Nothing removed. Reply 'confirm remove {len(pending['rows'])}' after reviewing the event list.",
            }
        if cleanup.matches(command):
            return {"route": "done", **cleanup.preview(db, user.id, chat, command)}
        review_id = re.fullmatch(r"(?:review|show) (?:schedule|draft) #?(\d+)", command)
        if review_id:
            plan = schedules.response(schedules.get(db, user.id, int(review_id[1])))
            chat.pending = None
            prompt = "This proposal has no pending actions."
            if plan["sessions"] and plan["state"] in ("draft", "confirmed"):
                confirmed = plan["state"] == "confirmed"
                chat.pending = {
                    "kind": "publish" if confirmed else "schedule",
                    "id": plan["id"],
                }
                prompt = (
                    "Reply publish to send titles, objectives, times and reminders to Google Calendar."
                    if confirmed
                    else "Reply confirm schedule to save locally."
                )
            return {"route": "done", "reply": prompt, "data": plan}
        if command in ("cancel", "no", "reject", "reject schedule"):
            return {"route": "cancel"}
        if kind in ("preferences", "customize", "scope"):
            result = options.choice(db, user.id, chat, pending, command)
            if isinstance(result, dict):
                return {"route": "done", **result}
            selected["options"], selected["save"] = result
            return {
                "route": "save_goal" if "draft" in pending["request"] else "schedule"
            }
        if command in ("confirm reminder", "confirm event", "confirm birthday") or (
            kind == "reminder" and command in ("yes", "approve", "confirm")
        ):
            if kind != "reminder":
                return {"route": "done", "reply": "Preview a reminder first."}
            return {"route": "publish_reminder"}
        topic = re.fullmatch(
            r"i have (?:a |an |my )?(.{1,90} (?:submission|deadline)) (today|tomorrow)",
            text.strip(" .!?"),
            re.IGNORECASE,
        )
        if not kind and topic:
            title = language.clean(topic[1])
            day = parser.parse_day(topic[2], now.date()).isoformat()
            chat.memory = {**memory, "subject": title, "subject_day": day}
            return {
                "route": "done",
                "reply": f"{title} · {day}. To set an alert, say ‘Remind me about it at 8 PM’.",
            }
        if kind in ("reminder_details", "reminder") or activity_text.matches(text):
            return {"route": "preview_reminder"}
        if command in ("publish", "publish to google calendar", "publish schedule"):
            return {"route": "publish"}
        if command in (
            "confirm",
            "approve",
            "yes",
            "confirm schedule",
            "approve schedule",
            "confirm goal",
            "approve goal",
        ):
            expected = (
                "schedule"
                if command.endswith("schedule")
                else "goal"
                if command.endswith("goal")
                else kind
            )
            if expected == kind and kind in ("goal", "schedule", "confirm"):
                if kind == "goal":
                    return {
                        "route": "done",
                        **options.ask(db, user.id, chat, {"draft": pending["draft"]}),
                    }
                return {"route": "approve"}
            return {
                "route": "done",
                "reply": "No matching approval pending. Publishing requires the word publish.",
            }
        if kind == "goal" and re.fullmatch(
            r"(?:make |change )?(?:step|milestone) (\d+) (?:to )?(\d+) minutes?",
            command,
        ):
            return {"route": "revise"}
        if kind == "clock" and re.fullmatch(parser.TIME, text, re.IGNORECASE):
            intent.update(pending["intent"], clock=parser.parse_clock(text))
            return {"route": "tool"}
        if command in ("show goal progress", "goal progress", "how is my goal going"):
            if not memory.get("goal_id"):
                return {
                    "route": "done",
                    "reply": "No saved goal in this conversation yet.",
                }
            progress = goals.detail(memory["goal_id"], db, user)
            return {
                "route": "done",
                "reply": f"Completed {progress['completed']} of {progress['total']} milestones.",
                "data": progress,
            }
        follow = re.fullmatch(r"make (?:it|that) (low|medium|high|urgent)", command)
        if follow:
            if kind == "confirm" and pending["draft"]["action"] in ("create", "update"):
                draft = pending["draft"]
                changes = {**draft["changes"], "priority": follow[1]}
                updated = {**draft, "changes": changes}
                chat.pending = {**pending, "draft": updated}
                return {
                    "route": "done",
                    "reply": "Updated the preview. Reply confirm or cancel.",
                    "data": updated,
                }
            if not memory.get("task_id"):
                return {"route": "done", "reply": "Which task? Include the task ID."}
            intent.update(
                action="update", task_id=memory["task_id"], priority=follow[1]
            )
            return {"route": "tool"}
        if key and language.local_request(command):
            intent.update(parser.offline(text, now))
            return {"route": "tool", "source": "local"}
        if body.mode == "groq" and not key:
            raise HTTPException(503, "Set GROQ_API_KEY or choose offline mode")
        if re.match(
            r"^(goal:|break down |i want to (learn|master|prepare|build) |help me (learn|master|prepare) )",
            command,
        ):
            return {"route": "outline", "source": "groq" if key else "offline"}
        if key:
            try:
                intent.update(
                    guardrails.grounded(parser.groq(text, now, key), text, now)
                )
            except parser.Unavailable:
                usage.count(fallbacks=1)
                return {
                    "route": "done",
                    "source": "offline",
                    "reply": "AI is temporarily unavailable. Try a direct request like ‘Add task Read for 20 minutes’ or ‘Show my tasks’. Nothing was changed.",
                }
        else:
            intent.update(parser.offline(text, now))
        if intent["action"] in ("event", "quick_event", "birthday"):
            return {"route": "preview_reminder", "source": "groq"}
        return {
            "route": "outline" if intent["action"] == "goal" else "tool",
            "source": "groq" if key else "offline",
        }

    def check():
        lock(db, user.id)
        if chat.id:
            db.refresh(chat)
            if (chat.pending or {}) != pending:
                raise HTTPException(
                    409, "The conversation changed. Refresh before approving."
                )

    def review(draft):
        chat.pending = {"kind": "goal", "draft": draft}
        return {
            "reply": (draft["note"] + " " if draft.get("note") else "")
            + f"Review {len(draft['milestones'])} milestones totaling {draft['total_minutes']} minutes. Reply 'step 1 60 minutes' to revise, 'confirm goal' to choose planning preferences before saving, or 'cancel'.",
            "data": draft,
        }

    def outline(_):
        try:
            draft = goals.outline(text, now, key, user)
        except parser.Unavailable:
            usage.count(fallbacks=1)
            draft = goals.outline(text, now, "")
            draft["note"] = (
                "AI is temporarily unavailable. This is a basic offline outline."
            )
            return {**review(draft), "source": "offline"}
        return review(draft)

    def revise(_):
        i, minutes = map(int, re.findall(r"\d+", command))
        draft = pending["draft"]
        if not 1 <= i <= len(draft["milestones"]) or not 1 <= minutes <= 1440:
            raise HTTPException(422, "Choose an existing step and 1–1440 minutes")
        steps = [
            {**step, "minutes": minutes} if j == i else step
            for j, step in enumerate(draft["milestones"], 1)
        ]
        return review(
            {
                **draft,
                "milestones": steps,
                "total_minutes": sum(s["minutes"] for s in steps),
            }
        )

    def save_goal(_):
        check()
        draft = deepcopy(pending["request"]["draft"])
        if draft.get("revision"):
            goal_id, ids = documents.update_goal(db, user.id, memory["document"], draft)
        else:
            goal_id, ids = goals.create(db, user.id, draft, now)
            if draft.get("document"):
                for step, task_id in zip(draft["milestones"], ids, strict=True):
                    step["task_id"] = task_id
        chat.memory = {**memory, "goal_id": goal_id}
        if draft.get("document"):
            chat.memory = {
                **chat.memory,
                "document": {**memory["document"], "goal_id": goal_id, "draft": draft},
            }
        return {"goal_id": goal_id, "ids": ids}

    def schedule(state):
        request = pending["request"]
        if "draft" in request:
            inputs = {
                "start_date": now.date().isoformat(),
                "days": request["draft"]["days"],
                "exclude": request["draft"].get("exclude", []),
                "task_ids": state["ids"],
                "algorithm": "cp_sat",
                "interval_minutes": 5,
            }
        else:
            check()
            inputs = request.copy()
        if selected["save"]:
            options.persist(db, user.id, selected["options"])
        inputs["preferences"] = selected["options"]
        proposal = schedules.service.generate(
            db, user.id, inputs, schedules.utcnow(), commit=False
        )
        plan = schedules.response(proposal)
        chat.pending = (
            {"kind": "schedule", "id": proposal.id} if plan["sessions"] else None
        )
        prompt = (
            " Reply 'confirm schedule' to save these sessions locally or 'reject'."
            if plan["sessions"]
            else " Review the unscheduled reasons."
        )
        return {
            "reply": (
                f"Saved goal #{state['goal_id']} and its tasks. "
                if state.get("goal_id")
                else ""
            )
            + f"Draft #{proposal.id} covers {plan['planned_minutes']} minutes with {len(plan['unscheduled'])} unplaced tasks."
            + prompt,
            "data": {**plan, "goal_id": state.get("goal_id")},
        }

    def tool(_):
        if intent["action"] not in (
            "agenda",
            "list",
            "overdue",
            "availability",
            "clarify",
        ):
            chat.pending = None
        if intent["action"] == "plan":
            intent["interval_minutes"] = (
                15 if re.search(r"\b15[ -]minute|quarter[ -]hour", command) else 5
            )
            request = schedules.Request(
                start_date=intent.get("day") or now.date(),
                days=intent.get("days") or 7,
                task_ids=[intent["task_id"]] if intent.get("task_id") else None,
                interval_minutes=intent["interval_minutes"],
            )
            return options.ask(
                db,
                user.id,
                chat,
                request.model_dump(mode="json", exclude_none=True)
                | {"task_ids": request.task_ids},
            )
        reply, data = execute(db, user, chat, intent, now)
        return {"reply": reply, "data": data}

    def approve(_):
        check()
        if kind == "schedule":
            plan = schedules.confirm(pending["id"], db, user)
            chat.pending = {"kind": "publish", "id": plan["id"]}
            return {
                "reply": f"Saved {len(plan['sessions'])} sessions locally. Reply 'publish' to send their titles, objectives, times and reminder settings to Google Calendar, 'Telegram only' or 'WhatsApp only' to preview messages, or 'cancel' to keep them local.",
                "data": plan,
            }
        reply, data = confirm(db, user.id, pending)
        chat.memory = {
            **memory,
            "task_id": data.get("id"),
            "subject": data.get("title", ""),
            "subject_day": None,
        }
        chat.pending = None
        return {"reply": reply, "data": data}

    def send(_):
        if kind != "publish":
            return {
                "reply": "Confirm a schedule in this conversation before publishing."
            }
        check()
        if not db.get(Connection, user.id):
            return {
                "reply": "Nothing published.",
                "data": schedules.response(schedules.get(db, user.id, pending["id"])),
            }
        result = publish.publish(
            pending["id"], publish.Approval(approved=True), db, user
        )
        if not result["failed"]:
            chat.pending = None
        return {
            "reply": f"Processed {len(result['results'])} sessions. {result['failed']} failed."
            + (" Reply 'publish' to retry." if result["failed"] else ""),
            "data": result,
        }

    def preview_reminder(_):
        context = pending if kind in ("reminder_details", "reminder") else {}
        if intent:
            fields = {k: intent[k] for k in ("title", "day", "clock") if k in intent}
            fields.update(
                type="birthday" if intent["action"] == "birthday" else "event",
                blocking=intent["action"] == "event",
            )
            if "minutes" in intent:
                fields["duration"] = intent["minutes"]
            context = {"fields": fields}
        message = text
        if (
            not context
            and memory.get("subject_day")
            and re.search(r"\babout (?:it|that|this)\b", text, re.IGNORECASE)
            and not re.search(activity_text.DAY, text, re.IGNORECASE)
            and not re.search(r"\b(in|after)\s+", text, re.IGNORECASE)
        ):
            message += " " + memory["subject_day"]
        return reminders.prepare(
            db,
            user.id,
            chat,
            message,
            now,
            context,
            title_key=key if not intent else "",
        )

    def publish_checklist(_):
        check()
        return checklist.publish(db, user.id, chat, pending)

    def publish_reminder(_):
        check()
        if (
            kind == "reminder"
            and "id" not in pending
            and not db.get(Connection, user.id)
        ):
            return {"reply": "Nothing published.", "data": pending["preview"]}
        return reminders.publish(db, user.id, chat, pending, now)

    def remove_events(_):
        check()
        return cleanup.remove(db, user, chat, pending, command)

    def cancel(_):
        if kind == "schedule":
            check()
            if schedules.get(db, user.id, pending["id"]).state == "draft":
                schedules.reject(pending["id"], db, user)
        chat.pending = None
        return {
            "reply": "Cleared the pending request. Previously saved tasks and sessions are unchanged."
        }

    graph.add_node("route", route)
    graph.add_edge(START, "route")
    nodes = {
        "outline": outline,
        "revise": revise,
        "save_goal": save_goal,
        "schedule": schedule,
        "tool": tool,
        "approve": approve,
        "publish": send,
        "cancel": cancel,
        "remove_events": remove_events,
        "preview_reminder": preview_reminder,
        "publish_reminder": publish_reminder,
        "publish_checklist": publish_checklist,
    }
    for name, node in nodes.items():
        graph.add_node(name, node)
        graph.add_edge(name, "schedule" if name == "save_goal" else END)
    graph.add_conditional_edges(
        "route",
        lambda state: state["route"],
        {**{name: name for name in nodes}, "done": END},
    )
    return graph.compile().invoke({"source": "local"})
