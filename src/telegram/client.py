"""Bot HTTP requests. Never propagate Telegram URLs (they contain credentials)."""

import getpass
import logging
import os
import re
from pathlib import Path

import httpx
from dotenv import dotenv_values
from fastapi import HTTPException

CONFIG = Path(__file__).resolve().parents[2] / ".env.telegram"


class Redact(logging.Filter):
    def filter(self, record):
        if "api.telegram.org" in record.getMessage():
            record.msg = "Telegram API request"
            record.args = ()
        return True


logging.getLogger("httpx").addFilter(Redact())


def config():
    env = (
        os.environ
        if "TELEGRAM_TOKEN" in os.environ
        else dotenv_values(CONFIG, interpolate=False)
    )
    return env.get("TELEGRAM_TOKEN") or "", env.get("TELEGRAM_USERNAME") or ""


def bot_id():
    return config()[0].split(":")[0]


def api(method, *, token=None, **body):
    secret = token or config()[0]
    if not secret:
        raise HTTPException(409, "Run the Telegram configuration command first.")
    try:
        response = httpx.post(
            f"https://api.telegram.org/bot{secret}/{method}",
            json=body,
            timeout=25,
            trust_env=False,
        )
        result = response.json()
        if response.is_success and result.get("ok"):
            return result["result"]
        if (
            method == "editMessageText"
            and "message is not modified" in result.get("description", "").lower()
        ):
            return None
        if response.status_code == 429:
            raise HTTPException(429, "Telegram rate limited this request.")
    except (ValueError, httpx.HTTPError, AttributeError, KeyError):
        pass
    raise HTTPException(
        502,
        "Telegram unavailable. Verify the bot token, connectivity and polling configuration.",
    )


def download(info):
    limit = 10 * 1024 * 1024
    if info.get("file_size", 0) > limit:
        raise HTTPException(413, "Choose a file under 10 MiB.")
    path = api("getFile", file_id=info["file_id"]).get("file_path", "")
    if not re.fullmatch(r"[\w./-]+", path) or ".." in path:
        raise HTTPException(422, "Cannot read that Telegram file.")
    try:
        with httpx.stream(
            "GET",
            f"https://api.telegram.org/file/bot{config()[0]}/{path}",
            timeout=30,
            trust_env=False,
        ) as r:
            r.raise_for_status()
            raw = bytearray()
            for chunk in r.iter_bytes():
                raw.extend(chunk)
                if len(raw) > limit:
                    raise HTTPException(413, "Maximum size is 10 MiB.")
            return bytes(raw)
    except httpx.HTTPError:
        pass
    raise HTTPException(502, "Could not download attachment.")


def keyboard(buttons):
    return {
        "inline_keyboard": [
            [
                {"text": label, "url": value}
                if value.startswith("https://calendar.google.com/calendar/r/eventedit?")
                else {"text": label, "callback_data": value}
                for label, value in row
            ]
            for row in buttons
        ]
    }


def send(chat, text, buttons=None):
    extra = {"reply_markup": keyboard(buttons)} if buttons else {}
    return api("sendMessage", chat_id=chat, text=text[:4000], **extra)


def edit(chat, message_id, text, buttons):
    return api(
        "editMessageText",
        chat_id=chat,
        message_id=message_id,
        text=text[:4000],
        reply_markup=keyboard(buttons),
    )


def calendar_file(chat, content):
    try:
        response = httpx.post(
            f"https://api.telegram.org/bot{config()[0]}/sendDocument",
            data={
                "chat_id": str(chat),
                "caption": "Import once in your calendar app. Check alerts after import. This file will not update automatically. Publishing separately may duplicate events.",
            },
            files={"document": ("PlanWise.ics", content, "text/calendar")},
            timeout=25,
            trust_env=False,
        )
        if response.is_success and response.json().get("ok"):
            return
    except (ValueError, httpx.HTTPError):
        pass
    raise HTTPException(
        502,
        "Calendar file delivery could not be verified. Check the chat before retrying.",
    )


def photo(chat, png, caption):
    try:
        response = httpx.post(
            f"https://api.telegram.org/bot{config()[0]}/sendPhoto",
            data={"chat_id": str(chat), "caption": caption[:1000]},
            files={"photo": ("week.png", png, "image/png")},
            trust_env=False,
            timeout=25,
        )
        if response.is_success and response.json().get("ok"):
            return
    except (ValueError, httpx.HTTPError):
        pass
    raise HTTPException(502, "Chart unavailable. Use /week for the text report.")


def setup():
    token = getpass.getpass(
        "Paste the BotFather token (hidden) and press Enter: "
    ).strip()
    if not re.fullmatch(r"\d{5,20}:[A-Za-z0-9_-]{25,100}", token):
        raise SystemExit("Unexpected token format. Copy only the token from BotFather.")
    try:
        bot = api("getMe", token=token)
        if api("getWebhookInfo", token=token).get("url"):
            raise SystemExit(
                "This bot already has a webhook. Use a dedicated bot for PlanWise."
            )
    except HTTPException as exc:
        raise SystemExit(exc.detail) from None
    if not bot.get("is_bot") or not re.fullmatch(r"\w+", bot.get("username", "")):
        raise SystemExit("Cannot verify this bot.")
    old = bot_id()
    if old and old != str(bot["id"]):
        raise SystemExit(
            "A different bot is configured. Disconnect linked users before replacing the local configuration."
        )
    temp = CONFIG.with_suffix(".telegram.tmp")
    with os.fdopen(
        os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w"
    ) as f:
        f.write(f"TELEGRAM_TOKEN={token}\nTELEGRAM_USERNAME={bot['username']}\n")
    os.replace(temp, CONFIG)
    print(
        f"Verified @{bot['username']}. Sign in at http://127.0.0.1:8011/docs and run POST /integrations/telegram/connect."
    )


if __name__ == "__main__":
    setup()
