import hmac
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from src.user.models import UserModel
from src.utils.db import get_db
from src.utils.settings import settings


def session_marker(user):
    # Bind access tokens to this account even if SQLite later reuses its ID.
    value = f"{user.id}:{user.token_version}:{user.hash_password}"
    return hmac.digest(settings.SECRET_KEY.encode(), value.encode(), "sha256").hex()


def is_authenticated(
    auth: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
    db: Annotated[Session, Depends(get_db)],
):
    error = HTTPException(
        401, "Invalid or expired access token", headers={"WWW-Authenticate": "Bearer"}
    )
    if not auth:
        raise error
    try:
        data = jwt.decode(
            auth.credentials,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            options={"require": ["exp", "_id", "version"]},
        )
    except jwt.InvalidTokenError:
        raise error
    user = db.get(UserModel, data["_id"])
    if not user or not hmac.compare_digest(session_marker(user), data["version"]):
        raise error
    return user
