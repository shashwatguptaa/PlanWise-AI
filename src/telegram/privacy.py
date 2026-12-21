"""Explicit account controls for verified private Telegram chats."""

import secrets
from datetime import timedelta

from src.calendar import oauth
from src.chat.models import Conversation
from src.task.controller import lock
from src.telegram import service
from src.telegram.dashboard import HOME, Card
from src.user.controller import erase_account

ACTIONS = {
    "history": "Clear all PlanWise conversations, saved document memory and pending chat previews? Your tasks and Telegram messages stay in place.",
    "google": "Disconnect Google Calendar and Google Tasks? PlanWise will forget Google credentials and event links. Existing Google events and tasks will remain.",
    "delete": "Permanently delete your PlanWise account, tasks, plans, chat history, document memory, integrations and queued reminders? This cannot be undone. Telegram messages, Google events and backups are separate.",
}


def controls(db, account, user, now, key):
    if key == "menu":
        return Card(
            "Privacy & data\n\nChoose what to remove. Each action requires confirmation.",
            [
                [("Clear saved chats", "privacy:history")],
                [("Disconnect Google", "privacy:google")],
                [("Delete account", "privacy:delete")],
                [HOME],
            ],
        )
    lock(db, user.id)
    db.refresh(account)
    options = dict(account.options)
    pending = options.pop("privacy", None)
    if key == "cancel":
        account.options = options
        db.commit()
        return "Cancelled. Your data is unchanged."
    if key in ACTIONS:
        if key == "delete" and not user.telegram_identity:
            return (
                "This account uses a PlanWise password. Use DELETE /user/me with your password "
                "in the private API, or contact support for a verified deletion request. "
                "Never send passwords in Telegram."
            )
        token = secrets.token_urlsafe(16)
        account.options = {
            **options,
            "privacy": {
                "action": key,
                "digest": service.digest(token),
                "expires": (now + timedelta(minutes=5)).isoformat(),
            },
        }
        db.commit()
        return Card(
            ACTIONS[key] + "\n\nConfirmation expires in 5 minutes.",
            [
                [("Cancel", "privacy:cancel")],
                [
                    (
                        "Confirm deletion" if key == "delete" else "Confirm",
                        "privacy:confirm:" + token,
                    )
                ],
            ],
        )
    if not (
        key.startswith("confirm:")
        and pending
        and pending["expires"] > now.isoformat()
        and secrets.compare_digest(
            pending["digest"], service.digest(key.removeprefix("confirm:"))
        )
    ):
        return "This confirmation is no longer valid. Open /privacy to start again."
    account.options = options
    if pending["action"] == "history":
        account.options = {k: v for k, v in options.items() if k != "pages"}
        account.conversation = None
        db.query(Conversation).filter_by(owner=user.id).delete(
            synchronize_session=False
        )
        db.commit()
        return "PlanWise conversations and saved document memory cleared."
    if pending["action"] == "google":
        oauth.remove_grants(db, user.id)
        db.commit()
        return "Google disconnected locally. Review permissions at https://myaccount.google.com/connections"
    if pending["action"] == "delete" and user.telegram_identity:
        erase_account(db, user)
        return "Your PlanWise account was deleted. You can clear this chat in Telegram."
    return "No changes made."
