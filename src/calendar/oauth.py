import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from src.calendar import google
from src.calendar.models import Connection, Pending, TasksConnection
from src.planning.router import DB, User
from src.task.controller import lock
from src.task.models import utcnow
from src.user.controller import consume
from src.user.models import Credential
from src.utils.settings import settings

router = APIRouter(prefix="/integrations/google", tags=["Google Calendar"])
COOKIE = "planwise_oauth"


def telegram_link(db, user):
    if not google.configured():
        return "Google Calendar setup is still in progress."
    if db.get(Connection, user.id):
        return "Google Calendar is connected."
    code = secrets.token_hex(8).upper()
    db.query(Credential).filter_by(user_id=user.id, purpose="calendar").delete()
    db.add(
        Credential(
            user_id=user.id,
            purpose="calendar",
            digest=digest(code),
            expires=utcnow() + timedelta(minutes=10),
        )
    )
    db.commit()
    url = settings.GOOGLE_REDIRECT_URI.rsplit("/", 1)[0] + "/link"
    return (
        f"📅 Connect Google Calendar\n\nOpen in your browser\n{url}\n\n"
        f"Private code · {code}\nExpires in 10 minutes. Never share this code."
    )


@router.get("/link", response_class=HTMLResponse, include_in_schema=False)
def link_page():
    return """<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Connect Google Calendar · PlanWise</title>
    <style>body{font:17px/1.55 system-ui;color:#122839;background:#f0f6f7;margin:0}
    main{max-width:26rem;margin:8vh auto;padding:2rem;background:white;border-radius:20px}
    input,button{font:inherit;padding:.8rem;width:100%;box-sizing:border-box;border-radius:9px;
    border:1px solid #789;margin:.5rem 0}button{background:#076454;color:white;cursor:pointer}
    strong{color:#076454}h1{line-height:1.15}</style><main><strong>PlanWise AI</strong>
    <h1>Connect Google Calendar</h1>
    <p>Send /calendar in your private PlanWise chat. Only use a code you requested yourself.</p>
    <form method="post"><label>One-time code<input name="code" required maxlength="16"
    autocomplete="off" pattern="[a-fA-F0-9]{16}"></label>
    <button>Continue to Google</button></form>
    <p>Google will ask for permission to view and edit events on calendars you own.</p></main></html>"""


@router.post("/link", include_in_schema=False)
def link_browser(
    request: Request, response: Response, db: DB, code: str = Form(max_length=16)
):
    origin = settings.GOOGLE_REDIRECT_URI.split("/integrations/")[0]
    if request.headers.get("origin") != origin:
        raise HTTPException(403, "Open the Calendar link from PlanWise.")
    user = consume(db, code.strip().upper(), "calendar")
    result = begin(db, user, response, False)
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


def begin(db, user, response, tasks_only):
    google.check_config()
    lock(db, user.id)
    if db.get(TasksConnection if tasks_only else Connection, user.id):
        raise HTTPException(409, "This integration is already connected")
    state, browser, verifier = [secrets.token_urlsafe(48) for _ in range(3)]
    if tasks_only:
        state = "tasks." + state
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
                "scope": google.TASKS_SCOPE if tasks_only else google.SCOPE,
                "response_type": "code",
                "state": state,
                "access_type": "offline",
                "prompt": "consent",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    }


@router.get("/callback", include_in_schema=False)
def callback(
    db: DB, request: Request, response: Response, state: str = "", code: str = ""
):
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
    lock(db, owner)
    if db.get(model, owner):
        raise HTTPException(409, "Already connected")
    conn = model(user_id=owner)
    google.cache(conn, data)
    db.add(conn)
    db.commit()
    response.delete_cookie(COOKIE, path="/integrations/google")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return {"connected": True, "message": "Return to PlanWise. You can close this tab."}


def remove_grants(db, owner):
    """Forget both Google integrations even if Google is unreachable."""
    db.query(Credential).filter_by(user_id=owner, purpose="calendar").delete()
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
    conn = db.get(Connection, user.id)
    revoked = False
    if conn:
        revoked = revoke_token(conn)
        db.delete(conn)
    db.commit()
    return {"connected": False, "revocation_confirmed": revoked}
