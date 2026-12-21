import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request, Response

from src.calendar import google
from src.calendar.models import Connection, Pending, TasksConnection
from src.planning.router import DB, User
from src.task.controller import lock
from src.task.models import utcnow
from src.utils.settings import settings

router = APIRouter(prefix="/integrations/google", tags=["Google Calendar"])
COOKIE = "planwise_oauth"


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


@router.delete("/disconnect")
def disconnect(db: DB, user: User):
    """Remove local credentials and mappings. Existing Google events remain."""
    lock(db, user.id)
    db.query(Pending).filter_by(user_id=user.id).delete()
    conn = db.get(Connection, user.id)
    revoked = False
    if conn:
        try:
            revoked = google.request(
                "POST",
                "https://oauth2.googleapis.com/revoke",
                data={"token": google.reveal(conn.refresh)},
            ).is_success
        except HTTPException:
            pass
        db.delete(conn)
    db.commit()
    return {"connected": False, "revocation_confirmed": revoked}
