import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException
from pwdlib import PasswordHash
from sqlalchemy.exc import IntegrityError

from src.user.models import Credential, UserModel
from src.utils.helpers import session_marker
from src.utils.mail import send_email
from src.utils.settings import settings

password_hash = PasswordHash.recommended()


def now():
    return datetime.now(UTC).replace(tzinfo=None)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue(db, user, purpose):
    token = secrets.token_urlsafe(32)
    lifetime = timedelta(days=14) if purpose == "refresh" else timedelta(minutes=30)
    db.add(
        Credential(
            digest=digest(token),
            user_id=user.id,
            purpose=purpose,
            expires=now() + lifetime,
        )
    )
    return token


def consume(db, token, purpose):
    query = db.query(Credential).filter(
        Credential.digest == digest(token),
        Credential.purpose == purpose,
        Credential.expires > now(),
    )
    record = query.first()
    if not record or query.delete(synchronize_session=False) != 1:
        raise HTTPException(401, "Invalid or expired code")
    return db.get(UserModel, record.user_id)


def revoke(db, user):
    user.token_version = UserModel.token_version + 1
    db.query(Credential).filter(
        Credential.user_id == user.id, Credential.purpose != "assistant"
    ).delete(synchronize_session=False)


def queue_code(db, user, purpose, bg):
    if settings.SMTP_HOST and settings.MAIL_FROM and user.email:
        db.query(Credential).filter_by(user_id=user.id, purpose=purpose).delete()
        bg.add_task(send_email, user.email, purpose, issue(db, user, purpose))


def register(body, db, bg):
    user = UserModel(
        name=body.name,
        username=body.username,
        email=body.email.lower(),
        hash_password=password_hash.hash(body.password),
    )
    db.add(user)
    try:
        db.flush()
        queue_code(db, user, "verify", bg)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Username or email already registered")
    return user


def erase_account(db, user):
    from src.calendar.oauth import remove_grants

    remove_grants(db, user.id)
    db.delete(user)
    db.commit()


def tokens(db, user):
    access = jwt.encode(
        {
            "_id": user.id,
            "version": session_marker(user),
            "exp": datetime.now(UTC) + timedelta(minutes=settings.EXP_TIME),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    refresh = issue(db, user, "refresh")
    db.commit()
    return {"token": access, "refresh_token": refresh, "token_type": "bearer"}
