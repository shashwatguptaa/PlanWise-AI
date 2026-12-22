import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from src.calendar import confirmation, google
from src.calendar.models import Connection, Pending, TasksConnection
from src.planning.router import DB, User
from src.task.controller import lock
from src.task.models import utcnow
from src.user.controller import consume
from src.user.models import Credential
from src.utils.settings import settings

router = APIRouter(prefix="/integrations/google", tags=["Google Calendar"])
COOKIE = "planwise_oauth"


def telegram_link(db, user, reconnect=False):
    if not google.configured():
        return "Google Calendar setup is still in progress."
    connected = db.get(Connection, user.id) is not None
    if connected != reconnect:
        return "Connection changed. Send /calendar to start again."
    code = secrets.token_hex(8).upper()
    clear_codes(db, user.id)
    db.add(
        Credential(
            user_id=user.id,
            purpose="reconnect" if reconnect else "calendar",
            digest=digest(code),
            expires=utcnow() + timedelta(minutes=10),
        )
    )
    db.commit()
    url = settings.GOOGLE_REDIRECT_URI.rsplit("/", 1)[0] + "/link"
    if reconnect:
        return (
            f"Reconnect Google Calendar\n\nChoose the same Google account to keep event links.\n{url}\n\n"
            f"Private code \u00b7 {code}\nExpires in 10 minutes. Never share this code."
        )
    return (
        f"📅 Connect Google Calendar\n\nOpen in your browser\n{url}\n\n"
        f"Private code · {code}\nExpires in 10 minutes. Never share this code.\n\n"
        "Connection is optional. Without it, use Add to Google Calendar or download an .ics file. After connecting, return here and confirm your preview to publish."
    )


@router.get("/link", response_class=HTMLResponse, include_in_schema=False)
def link_page():
    return confirmation.page(
        "Connect Google Calendar",
        "Send /calendar in your private PlanWise chat. Enter only a code you requested yourself.",
        form=True,
    )


def browser_page(request):
    return "text/html" in request.headers.get("accept", "")


@router.post("/link", include_in_schema=False)
def link_browser(request: Request, response: Response, db: DB, code: str = Form("")):
    try:
        if len(code.strip()) != 16:
            raise HTTPException(401, "Invalid or expired code")
        return start_link(request, response, db, code)
    except HTTPException as exc:
        if not browser_page(request):
            raise
        return confirmation.page(
            "Try a fresh link",
            "Send /calendar in Telegram and open the latest link in your browser. Use the new code within 10 minutes.",
            exc.status_code,
        )


def start_link(request, response, db, code):
    origin = settings.GOOGLE_REDIRECT_URI.split("/integrations/")[0]
    if request.headers.get("origin") != origin:
        raise HTTPException(403, "Open the Calendar link from PlanWise.")
    token = code.strip().upper()
    reconnect = (
        db.query(Credential)
        .filter_by(digest=digest(token), purpose="reconnect")
        .first()
        is not None
    )
    user = consume(db, token, "reconnect" if reconnect else "calendar")
    result = begin(db, user, response, False, reconnect)
    response.status_code = 303
    response.headers["Location"] = result["authorization_url"]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@router.get("/status")
def status(db: DB, user: User):
    return {
        "configured": google.configured(),
        "connected": db.get(Connection, user.id) is not None,
    }


@router.post("/connect")
def connect(db: DB, user: User, response: Response):
    return begin(db, user, response, False)


@router.post("/reconnect")
def reconnect_calendar(db: DB, user: User, response: Response):
    return begin(db, user, response, False, True)


@router.post("/tasks/connect")
def connect_tasks(db: DB, user: User, response: Response):
    """Explicit opt-in for the default Google Tasks list only."""
    return begin(db, user, response, True)


@router.get("/tasks/status")
def tasks_status(db: DB, user: User):
    return {"connected": db.get(TasksConnection, user.id) is not None}


@router.delete("/tasks/disconnect", status_code=204)
def disconnect_tasks(db: DB, user: User):
    """Forget the separate local Tasks credentials without revoking Calendar grants."""
    lock(db, user.id)
    db.query(TasksConnection).filter_by(user_id=user.id).delete()
    db.query(Pending).filter_by(user_id=user.id).delete()
    db.commit()


def clear_codes(db, owner):
    db.query(Credential).filter(
        Credential.user_id == owner, Credential.purpose.in_(("calendar", "reconnect"))
    ).delete(synchronize_session=False)


def begin(db, user, response, tasks_only, reconnect=False):
    google.check_config()
    lock(db, user.id)
    current = db.get(TasksConnection if tasks_only else Connection, user.id)
    if reconnect and not current:
        raise HTTPException(409, "Connect Google Calendar first")
    if current and not reconnect:
        raise HTTPException(409, "This integration is already connected")
    state, browser, verifier = [secrets.token_urlsafe(48) for _ in range(3)]
    if tasks_only:
        state = "tasks." + state
    elif reconnect:
        state = "renew." + digest(current.refresh) + "." + state
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    db.merge(
        Pending(
            user_id=user.id,
            state=digest(state),
            browser=digest(browser),
            verifier=google.seal(verifier),
            expires=utcnow() + timedelta(minutes=10),
        )
    )
    db.commit()
    response.set_cookie(
        COOKIE,
        browser,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=settings.GOOGLE_REDIRECT_URI.startswith("https:"),
        path="/integrations/google",
    )
    response.headers["Cache-Control"] = "no-store"
    return {
        "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?"
        + urlencode(
            {
                "client_id": settings.GOOGLE_CLIENT_ID,
                "redirect_uri": settings.GOOGLE_REDIRECT_URI,
                "scope": google.TASKS_SCOPE if tasks_only else "openid " + google.SCOPE,
                "response_type": "code",
                "state": state,
                "access_type": "offline",
                "prompt": "consent",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    }


RECEIPT = "planwise_calendar_done"


def completed(request, state):
    receipt = request.cookies.get(RECEIPT, "")
    if not receipt or not state:
        return False
    try:
        return (
            google.cipher().decrypt(receipt.encode(), ttl=600) == digest(state).encode()
        )
    except InvalidToken:
        return False


@router.get("/callback", include_in_schema=False)
def callback(
    db: DB,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    state: str = "",
    code: str = "",
):
    html = browser_page(request) and not state.startswith("tasks.")
    if html and completed(request, state):
        return confirmation.page(
            "Already completed",
            "This Google Calendar sign-in already succeeded. Check /calendar in Telegram for your current status.",
        )
    try:
        owner, tasks_only, renew = finish(db, request, state, code)
    except HTTPException as exc:
        if not html:
            raise
        title = "Could not connect"
        detail = "Send /calendar in Telegram to try again."
        if exc.detail == "Google authorization cancelled":
            title = "Sign-in cancelled"
        elif exc.status_code == 400:
            title = "This link is no longer active"
            detail = "Check /calendar in Telegram first. If needed, request a new code and finish sign-in in the same browser within 10 minutes."
        elif exc.status_code in (403, 409):
            detail = str(exc.detail) + " Return to Telegram and use /calendar."
        return confirmation.page(title, detail, exc.status_code)

    if not tasks_only:
        background.add_task(confirmation.notify, owner, renew)
    target = response
    if html:
        target = confirmation.page(
            "Google Calendar reconnected" if renew else "Google Calendar connected",
            "Your existing event links are intact. You can close this tab."
            if renew
            else "You can now plan around busy times and add events from Telegram.",
        )
        target.set_cookie(
            RECEIPT,
            google.seal(digest(state)),
            max_age=600,
            httponly=True,
            secure=settings.GOOGLE_REDIRECT_URI.startswith("https:"),
            samesite="lax",
            path="/integrations/google/callback",
        )
    target.delete_cookie(COOKIE, path="/integrations/google")
    target.headers["Cache-Control"] = "no-store"
    if html:
        return target
    return {"connected": True, "message": "Return to PlanWise. You can close this tab."}


def finish(db, request, state, code):
    query = db.query(Pending).filter(
        Pending.state == digest(state),
        Pending.browser == digest(request.cookies.get(COOKIE, "")),
        Pending.expires > utcnow(),
    )
    pending = query.first()
    if not pending:
        raise HTTPException(
            400, "Invalid or expired authorization. Use the original browser."
        )
    owner, verifier = pending.user_id, google.reveal(pending.verifier)
    if query.delete(synchronize_session=False) != 1:
        raise HTTPException(400, "Authorization already used")
    db.commit()
    if not code:
        raise HTTPException(400, "Google authorization cancelled")
    tasks_only = state.startswith("tasks.")
    model = TasksConnection if tasks_only else Connection
    data = google.tokens(
        scope=google.TASKS_SCOPE if tasks_only else google.SCOPE,
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        redirect_uri=settings.GOOGLE_REDIRECT_URI,
    )
    if not data.get("refresh_token"):
        raise HTTPException(409, "Offline access required. Repeat authorization.")
    renew = state.startswith("renew.")
    subject = None if tasks_only else google_subject(data["access_token"])
    if renew:
        old = db.get(Connection, owner)
        if not old:
            raise HTTPException(409, "Calendar was disconnected")
        if old.subject_hash:
            matches = old.subject_hash == subject
        else:
            # Older tokens lack OpenID. Require proof from both primary calendars.
            candidate = Connection()
            google.cache(candidate, data)
            matches = primary_owner(old) == primary_owner(candidate)
        if not matches:
            raise HTTPException(
                409, "Choose the original Google account. Event links are unchanged."
            )
        db.rollback()  # Discard any legacy token refresh before checking for concurrent changes.
    lock(db, owner)
    conn = db.get(model, owner, populate_existing=True)
    if renew:
        if not conn or digest(conn.refresh) != state.split(".")[1]:
            raise HTTPException(409, "Connection changed. Start again from /calendar.")
        clear_codes(db, owner)
    elif conn:
        raise HTTPException(409, "Already connected")
    else:
        conn = model(user_id=owner)
    if not tasks_only:
        conn.subject_hash = subject
    google.cache(conn, data)
    db.add(conn)
    db.commit()
    return owner, tasks_only, renew


def google_subject(access):
    result = google.request(
        "GET",
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": "Bearer " + access},
    )
    subject = result.json().get("sub") if result.is_success else None
    if not isinstance(subject, str) or not subject:
        raise HTTPException(503, "Cannot verify the Google account. Please retry.")
    return digest(subject)


def primary_owner(conn):
    result = google.call(
        conn,
        "GET",
        params={
            "fields": "items(organizer(self,email))",
            "maxResults": 250,
        },
    )
    for event in result.json().get("items", []):
        organizer = event.get("organizer", {})
        if organizer.get("self") and organizer.get("email"):
            return organizer["email"].casefold()
    raise HTTPException(
        409, "Unable to verify the original calendar. Your links are unchanged."
    )


def remove_grants(db, owner):
    """Forget both Google integrations even if Google is unreachable."""
    clear_codes(db, owner)
    db.query(Pending).filter_by(user_id=owner).delete()
    for model in (Connection, TasksConnection):
        conn = db.get(model, owner)
        if conn:
            revoke_token(conn)
            db.delete(conn)


def revoke_token(conn):
    try:
        return google.request(
            "POST",
            "https://oauth2.googleapis.com/revoke",
            data={"token": google.reveal(conn.refresh)},
        ).is_success
    except HTTPException:
        return False


@router.delete("/disconnect")
def disconnect(db: DB, user: User):
    """Remove local credentials and mappings. Existing Google events remain."""
    lock(db, user.id)
    db.query(Pending).filter_by(user_id=user.id).delete()
    clear_codes(db, user.id)
    conn = db.get(Connection, user.id)
    revoked = False
    if conn:
        revoked = revoke_token(conn)
        db.delete(conn)
    db.commit()
    return {"connected": False, "revocation_confirmed": revoked}
