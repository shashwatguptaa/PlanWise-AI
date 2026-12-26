"""Private Telegram sign-in, navigation and access cards."""

import secrets
from datetime import timedelta

from src.planning.service import utc
from src.telegram import client, service
from src.telegram.dashboard import HOME, Card, local
from src.telegram.models import Account, Alert
from src.user import access
from src.user.controller import password_hash
from src.user.models import UserModel
from src.utils.settings import settings


def register(db, chat, sender, now):
    # Telegram handles can change. Bind only to the private sender and bot IDs.
    identity = service.digest(f"{client.bot_id()}:{chat}")
    user = db.query(UserModel).filter_by(telegram_identity=identity).first()
    if not user:
        user = UserModel(
            name=" ".join(sender.get("first_name", "").split())[:120] or "Planner",
            username="tg_" + secrets.token_hex(5),
            telegram_identity=identity,
            hash_password=password_hash.hash(secrets.token_urlsafe(32)),
        )
        db.add(user)
        db.flush()
    account = Account(
        owner=user.id,
        bot=client.bot_id(),
        chat=str(chat),
        linked=now,
        options={"mode": "auto"},
    )
    db.add(account)
    db.commit()
    return account


def approve_owner(db, account, user):
    owner = bool(
        settings.TELEGRAM_ADMIN_ID
        and account.bot == client.bot_id()
        and account.chat == str(settings.TELEGRAM_ADMIN_ID)
        and user.username == settings.TELEGRAM_ADMIN_USERNAME
    )
    if owner and not user.assistant_approved:
        user.assistant_approved = True
        db.commit()
    return owner


def welcome(user, mode):
    name = (user.name.split() or ["Planner"])[0][:30]
    return Card(
        f"👋 Welcome to PlanWise, {name}!\nYour Telegram account is linked.\n\n"
        "What would you like to plan?\nTry “Interview tomorrow”."
        + (
            "\n\nComplex text requests may go to Groq. Choose offline chat in /settings."
            if mode == "auto"
            else ""
        ),
        [
            [("📅 My day", "ui:day:0"), ("🎯 My goals", "stats:goals")],
            [("📋 My tasks", "ui:tasks"), ("📊 Analytics", "stats:stats")],
            [("⚙️ Settings", "ui:settings"), ("❓ Help", "nav:help")],
            [("My access", "nav:access"), ("Privacy & data", "privacy:menu")],
        ],
    )


HELP = {
    "Planning": "Today · /today  /tomorrow  /home\nTasks · /tasks  /overdue  /task 4\nGoals · /goals\nMove a session · /move 12\n\nSend a poster, timetable or syllabus with instructions.",
    "Focus": "Active session · /focus\n\nUse your session number\n/timer start 12\n/timer pause 12\n/timer resume 12\n/timer complete 12",
    "Reports": "Progress · /stats  /daily  /week  /month\nVisuals · /chart  /heatmap\nReview · /patterns  /workload  /insights  /log",
    "Reminders": "Try “Remind me to read tomorrow at 6 PM via Telegram 15 minutes before.”\n\n/test · Send a test in one minute\n/delivery · Recent reminders\n/stop · Silence reminders",
    "Account": "/privacy - Manage saved data\n/delete - Request account deletion\n/calendar · Optional Google sync\n/add 12 · Open session 12 in Google\n/export 3 · Download schedule 3 (.ics)\n/access · Trial and approval\n/verify CODE · Redeem a private code\n/settings · Preferences\n/new · New conversation\n/page 2 · Continue a long reply\n/unlink · Disconnect Telegram and remove queued alerts",
}


def help_card(topic):
    if topic in HELP:
        return Card(f"{topic}\n\n{HELP[topic]}", [[("All topics", "nav:help"), HOME]])
    buttons = [(name, "help:" + name) for name in HELP]
    return Card(
        "❓ PlanWise help\nChoose a topic or send a planning request.",
        [buttons[:2], buttons[2:4], [buttons[-1], HOME]],
    )


def access_card(user, owner):
    info = access.status(user)
    if owner:
        return Card(
            f"👑 PlanWise administrator\n{user.username} · Approved\n\nNo trial limit. Provider rate limits still apply.",
            [
                [("AI usage · /usage", "admin:usage")],
                [("Generate code", "admin:code"), ("Manage users", "admin:users")],
                [HOME],
            ],
        )
    label = (
        "Approved · No trial limit"
        if info["approved"]
        else (
            f"{info['remaining']} of {info['limit']} assistant requests left.\n\n"
            "Share your PlanWise username with the owner. Redeem the private code with /verify CODE."
        )
    )
    return Card(f"🔑 My access · {user.username}\n\n{label}", [[HOME]])


def admin_card(db, action):
    if action == "admin:code":
        return Card(
            "Generate an approval code\n\nSend /code USERNAME or choose a pending user. Codes expire after 24 hours.",
            [[("Pending users", "admin:users")]],
        )
    if action.startswith("admin:issue:"):
        user = db.get(UserModel, int(action.split(":")[-1]))
        if not user:
            return "Account unavailable."
        return issue(db, user.username)
    offset = int(action.split(":")[-1]) if action.startswith("admin:users:") else 0
    users = (
        db.query(UserModel)
        .filter_by(assistant_approved=False)
        .order_by(UserModel.id)
        .offset(offset)
        .limit(7)
        .all()
    )
    buttons = [[(f"Code for {u.username}", f"admin:issue:{u.id}")] for u in users[:6]]
    if len(users) > 6:
        buttons.append([("More", f"admin:users:{offset + 6}")])
    return Card(
        "Pending approvals\n\n"
        + (
            "Select a username to generate a private code."
            if users
            else "No pending users."
        ),
        buttons + [[("My access", "nav:access")]],
    )


def issue(db, username):
    code = access.issue(db, username)
    return f"One-time approval for {username} · expires in 24 hours.\nShare privately with that user only.\n\n/verify {code}"


def delivery(db, account, now):
    rows = (
        db.query(Alert)
        .filter_by(owner=account.owner)
        .order_by(Alert.id.desc())
        .limit(5)
    )
    zone = local(db, account, now).tzinfo
    lines = [f"🔔 Recent Telegram reminders · {zone}"]
    labels = {
        "sent": "✅ Accepted by Telegram",
        "failed": "❌ Failed",
        "unknown": "Delivery unconfirmed",
        "skipped": "Skipped · expired or no longer valid",
        "sending": "Sending",
        "pending": "Queued",
    }
    for row in rows:
        label = labels.get(row.status, row.status.title())
        if row.status == "pending" and now > row.due + timedelta(seconds=30):
            label = "Delayed · still queued"
        when = utc(row.due).astimezone(zone)
        lines.append(
            f"{when:%d %b · %H:%M}  {row.payload['title'].partition(chr(10))[0][:48]}\n{label}"
        )
    if len(lines) == 1:
        lines.append("No reminders yet. Try /test.")
    return Card("\n\n".join(lines), [[("Refresh", "nav:delivery"), HOME]])
