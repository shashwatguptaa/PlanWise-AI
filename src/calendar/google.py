import base64
import hashlib
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from src.calendar.models import Connection, TasksConnection
from src.task.models import utcnow
from src.utils.settings import settings

API = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
TASKS_API = "https://tasks.googleapis.com/tasks/v1/lists/@default/tasks"
SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"


def configured():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def check_config():
    if not configured():
        raise HTTPException(
            503, "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env and restart"
        )


def cipher():
    key = hashlib.sha256(
        ("planwise-calendar-v1:" + settings.SECRET_KEY).encode()
    ).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seal(value):
    return cipher().encrypt(value.encode()).decode()


def reveal(value):
    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken as error:
        raise HTTPException(409, "Calendar key changed. Reconnect Google.") from error


def request(method, url, **kwargs):
    try:
        return httpx.request(method, url, timeout=8, **kwargs)
    except httpx.RequestError as error:
        raise HTTPException(503, "Google unavailable. Retry later.") from error


def tokens(*, scope=SCOPE, **data):
    check_config()
    response = request(
        "POST",
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            **data,
        },
    )
    if response.status_code in (400, 401):
        raise HTTPException(
            409, "Google authorization expired or denied. Reconnect Google."
        )
    if not response.is_success:
        raise HTTPException(503, "Google authorization service unavailable")
    body = response.json()
    if scope not in body.get("scope", scope).split():
        raise HTTPException(403, "Requested Google permission was not granted")
    return body


def cache(conn, body):
    conn.access = seal(body["access_token"])
    conn.expires = utcnow() + timedelta(seconds=int(body["expires_in"]) - 60)
    if body.get("refresh_token"):
        conn.refresh = seal(body["refresh_token"])


def refresh(conn):
    cache(
        conn,
        tokens(
            scope=TASKS_SCOPE if isinstance(conn, TasksConnection) else SCOPE,
            grant_type="refresh_token",
            refresh_token=reveal(conn.refresh),
        ),
    )


def call(conn, method, path="", *, allowed=(), etag=None, **kwargs):
    if conn.expires <= utcnow():
        refresh(conn)
    for attempt in range(2):
        headers = {"Authorization": "Bearer " + reveal(conn.access)}
        if etag:
            headers["If-Match"] = etag
        base = TASKS_API if isinstance(conn, TasksConnection) else API
        response = request(method, base + path, headers=headers, **kwargs)
        if response.status_code == 401 and not attempt:
            refresh(conn)
            continue
        if response.is_success or response.status_code in allowed:
            return response
        if isinstance(conn, TasksConnection) and response.status_code in (401, 403):
            raise HTTPException(
                403, "Enable Google Tasks API and check Tasks authorization."
            )
        if response.status_code in (404, 409, 410, 412):
            raise HTTPException(409, "Calendar changed. Sync before retrying.")
        if response.status_code in (401, 403):
            raise HTTPException(
                403, "Google denied access. Check calendar permissions."
            )
        raise HTTPException(503, "Calendar request failed. Retry later.")
    raise HTTPException(503, "Google unavailable")


def stamp(dt):
    return dt.replace(tzinfo=UTC).isoformat()


def instant(part, zone):
    value = datetime.fromisoformat(part.get("dateTime") or part["date"])
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo(part.get("timeZone") or zone))
    return value.astimezone(UTC).replace(tzinfo=None)


def events(db, owner, first, last):
    conn = db.get(Connection, owner)
    if not conn:
        return []
    params = {
        "timeMin": stamp(first),
        "timeMax": stamp(last),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": 250,
    }
    result = []
    while True:
        page = call(conn, "GET", params=params).json()
        for item in page.get("items", []):
            if item.get("status") == "cancelled":
                continue
            declined = any(
                a.get("self") and a.get("responseStatus") == "declined"
                for a in item.get("attendees", [])
            )
            zone = page.get("timeZone", "UTC")
            result.append(
                {
                    "id": item["id"],
                    "summary": item.get("summary", "Busy"),
                    "start": instant(item["start"], zone),
                    "end": instant(item["end"], zone),
                    "busy": item.get("transparency") != "transparent" and not declined,
                    "all_day": "date" in item["start"],
                }
            )
        if not page.get("nextPageToken"):
            return result
        params["pageToken"] = page["nextPageToken"]
