"""Browser feedback and optional Telegram confirmation for Calendar OAuth."""

import logging
from html import escape

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError

from src.telegram import client
from src.telegram.models import Account
from src.utils.db import LocalSession

BOT = "https://t.me/PlanWiseAssistantBot"
FORM = """<form method="post">
<label>One-time code<input name="code" required maxlength="16" autocomplete="off"
pattern="[a-fA-F0-9]{16}" placeholder="16 characters"></label>
<button>Continue to Google</button></form>
<p>Google will ask to identify your account and let PlanWise view and edit events on calendars you own.</p>"""


def page(title, detail, status=200, form=False):
    icon = "→" if form else ("✓" if status == 200 else "!")
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{escape(title)} · PlanWise AI</title>
<style>
:root{{color-scheme:light;--bg:#fbfaf3;--panel:white;--ink:#113f35;--sub:#48615a;--line:#d6ddd4}}
@media(prefers-color-scheme:dark){{
:root{{color-scheme:dark;--bg:#0d1c19;--panel:#142e27;--ink:#ecf6eb;--sub:#bbd0c9;--line:#38504a}}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui;display:grid;place-items:center;min-height:100svh;padding:18px}}
main{{width:min(100%,450px);padding:clamp(22px,6vw,42px);border:1px solid var(--line);border-radius:26px;background:var(--panel);box-shadow:0 18px 55px #103a3010}}
strong{{display:flex;align-items:center;gap:10px;font-size:19px}}
span{{display:grid;place-items:center;background:#ffab70;color:#113f35;width:36px;height:36px;border-radius:12px;font-size:23px}}
h1{{font:normal clamp(32px,6vw,43px)/1.08 Georgia;letter-spacing:-.04em;margin:32px 0 14px}}
p{{color:var(--sub);margin:0 0 24px}}
input,button,a{{display:block;font:inherit;width:100%;padding:13px;border-radius:14px;border:1px solid var(--line)}}
input{{margin:8px 0 16px;background:var(--bg);color:inherit}}
button,a{{background:#22664f;color:white;cursor:pointer;font-weight:600;text-decoration:none;text-align:center}}
button{{margin-bottom:18px}}a:hover,button:hover{{background:#28775b}}
</style></head><body><main><strong><span>{icon}</span>PlanWise AI</strong>
<h1>{escape(title)}</h1><p>{escape(detail)}</p>{FORM if form else ""}
<a href="{BOT}" rel="noreferrer">Return to Telegram ↗</a></main></body></html>""",
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def notify(owner, renewed):
    """Delivery failure must never undo a successful Google authorization."""
    try:
        with LocalSession() as db:
            account = db.get(Account, owner)
            if (
                not account
                or not account.enabled
                or not account.chat
                or account.bot != client.bot_id()
            ):
                return
            chat = account.chat
        title = "reconnected" if renewed else "connected"
        detail = (
            "Your event links are intact."
            if renewed
            else "You can now plan around busy times and add events."
        )
        client.api(
            "sendMessage",
            chat_id=chat,
            text=f"✅ Google Calendar {title}!\n\n{detail}\nUse /calendar to manage the connection.",
            reply_markup={
                "inline_keyboard": [
                    [
                        {
                            "text": "View Calendar",
                            "url": "https://calendar.google.com/",
                        },
                        {"text": "Home", "callback_data": "ui:home"},
                    ]
                ]
            },
        )
    except (HTTPException, SQLAlchemyError):
        logging.getLogger(__name__).warning(
            "Calendar confirmation could not be delivered"
        )
