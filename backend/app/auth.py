"""Accounts: password hashing (scrypt), login tokens (JWT) and the
`current_user` dependency for routes that need a signed-in user."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId
from bson.errors import InvalidId
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from loguru import logger

from . import db
from .config import settings

_SECRET = settings.jwt_secret or secrets.token_urlsafe(48)
if not settings.jwt_secret:
    logger.warning("JWT_SECRET is not set: logins will be lost whenever the server restarts.")

# scrypt parameters (n=2**14, r=8, p=1: ~16 MB, the commonly recommended minimum)
_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        check = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(check.hex(), digest)


def make_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "iat": now, "exp": now + timedelta(hours=settings.jwt_expire_hours)}
    return jwt.encode(payload, _SECRET, algorithm="HS256")


def sign_state(user_id: str, purpose: str) -> str:
    """Short-lived signed value for OAuth `state`: proves the callback is for this user."""
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "purpose": purpose, "exp": now + timedelta(minutes=15)}
    return jwt.encode(payload, _SECRET, algorithm="HS256")


def verify_state(state: str, purpose: str) -> str | None:
    try:
        payload = jwt.decode(state, _SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return payload.get("sub") if payload.get("purpose") == purpose else None


def public_user(user: dict) -> dict:
    return {
        "id": str(user["_id"]),
        "email": user["email"],
        "name": user.get("name") or "",
        "is_admin": bool(user.get("is_admin")),
    }


_bearer = HTTPBearer(auto_error=False)


async def current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    if not creds:
        raise HTTPException(401, "Please sign in")
    try:
        payload = jwt.decode(creds.credentials, _SECRET, algorithms=["HS256"])
        user_id = ObjectId(payload["sub"])
    except (jwt.PyJWTError, KeyError, InvalidId):
        raise HTTPException(401, "Your session has expired. Please sign in again.") from None
    user = await db.users.find_one({"_id": user_id})
    if not user:
        raise HTTPException(401, "Account not found")
    return user
