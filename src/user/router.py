from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from src.user import access, dtos
from src.user import controller as service
from src.user.models import UserModel
from src.utils.db import get_db
from src.utils.helpers import is_authenticated
from src.utils.settings import settings

user_router = APIRouter(prefix="/user", tags=["Account"])
DB = Annotated[Session, Depends(get_db)]
User = Annotated[UserModel, Depends(is_authenticated)]


@user_router.post("/register", response_model=dtos.UserResponseSchema, status_code=201)
def register_user(body: dtos.UserSchema, bg: BackgroundTasks, db: DB):
    return service.register(body, db, bg)


@user_router.post("/login")
def login(body: dtos.LoginSchema, db: DB):
    user = db.query(UserModel).filter_by(username=body.username).first()
    if not user or not service.password_hash.verify(body.password, user.hash_password):
        raise HTTPException(401, "Invalid credentials")
    return service.tokens(db, user)


@user_router.post("/refresh")
def refresh(body: dtos.Code, db: DB):
    return service.tokens(db, service.consume(db, body.token, "refresh"))


@user_router.post("/logout", status_code=204)
def logout(user: User, db: DB):
    """Sign out on every device."""
    service.revoke(db, user)
    db.commit()


@user_router.get("/is_auth", response_model=dtos.UserResponseSchema)
@user_router.get("/me", response_model=dtos.UserResponseSchema)
def profile(user: User):
    return user


@user_router.patch("/me", response_model=dtos.UserResponseSchema)
def update_profile(body: dtos.Profile, user: User, db: DB):
    user.name = body.name
    db.commit()
    return user


@user_router.delete("/me", status_code=204)
def delete_account(body: dtos.DeleteAccount, user: User, db: DB):
    if not service.password_hash.verify(body.password, user.hash_password):
        raise HTTPException(403, "Incorrect password")
    db.delete(user)
    db.commit()


def require_mail():
    if not settings.SMTP_HOST or not settings.MAIL_FROM:
        raise HTTPException(503, "Configure SMTP_HOST and MAIL_FROM to enable email")


@user_router.post("/send-verification", status_code=202)
def resend(user: User, db: DB, bg: BackgroundTasks):
    require_mail()
    if not user.verified:
        service.queue_code(db, user, "verify", bg)
        db.commit()


@user_router.post("/verify", status_code=204)
def verify(body: dtos.Code, db: DB):
    service.consume(db, body.token, "verify").verified = True
    db.commit()


@user_router.post("/forgot-password", status_code=202)
def forgot(body: dtos.EmailRequest, db: DB, bg: BackgroundTasks):
    require_mail()
    user = db.query(UserModel).filter_by(email=body.email.lower()).first()
    if user:
        service.queue_code(db, user, "reset", bg)
        db.commit()
    return {"message": "If the account exists, a code has been requested."}


@user_router.post("/reset-password", status_code=204)
def reset(body: dtos.Reset, db: DB):
    user = service.consume(db, body.token, "reset")
    user.hash_password = service.password_hash.hash(body.password)
    service.revoke(db, user)
    db.commit()


@user_router.get("/access")
def assistant_access(user: User):
    return access.status(user)


@user_router.post("/access/verify")
def approve_access(body: dtos.ApprovalCode, db: DB, user: User):
    return access.verify(db, user, body.code)
