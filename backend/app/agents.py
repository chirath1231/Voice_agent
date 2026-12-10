"""REST API for accounts and voice agents.

  POST   /api/auth/register          {email, password, name} -> {token, user}
  POST   /api/auth/login             {email, password}       -> {token, user}
  GET    /api/auth/me                                        -> user

  GET    /api/agents                 the signed-in user's agents
  POST   /api/agents                 create one
  GET    /api/agents/{id}
  PATCH  /api/agents/{id}            change any field
  DELETE /api/agents/{id}
  POST   /api/agents/{id}/new-link   new share link (the old one stops working)
  GET    /api/agents/meta            voices, languages, default prompt

  GET    /api/public/agents/{slug}   what a client's call page needs (no sign-in)
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError

from . import db
from .auth import current_user, hash_password, make_token, public_user, verify_password
from .config import settings
from .integrations import can_use_calendar
from .telephony import assign_server_number
from .prompts import (
    DEFAULT_INSTRUCTIONS,
    DEFAULT_NAME,
    DEFAULT_TAGLINE,
    LANGUAGES,
    VOICES,
)

router = APIRouter(prefix="/api")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def new_slug() -> str:
    return secrets.token_urlsafe(9)  # 12 URL-safe characters


# ---------- accounts ----------


class RegisterBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    name: str = Field(default="", max_length=100)


class LoginBody(BaseModel):
    email: EmailStr
    password: str


@router.post("/auth/register")
async def register(body: RegisterBody):
    email = body.email.lower()
    is_admin = (
        email in settings.calendar_admins
        if settings.calendar_admins
        else await db.users.count_documents({}, limit=1) == 0  # first user
    )
    user = {
        "email": email,
        "name": body.name.strip(),
        "password_hash": hash_password(body.password),
        "is_admin": is_admin,
        "created_at": _now(),
    }
    try:
        result = await db.users.insert_one(user)
    except DuplicateKeyError:
        raise HTTPException(409, "An account with this email already exists") from None
    user["_id"] = result.inserted_id
    if is_admin:
        await assign_server_number()  # the .env Twilio number, if any
    return {"token": make_token(str(user["_id"])), "user": public_user(user)}


@router.post("/auth/login")
async def login(body: LoginBody):
    user = await db.users.find_one({"email": body.email.lower()})
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(401, "Wrong email or password")
    return {"token": make_token(str(user["_id"])), "user": public_user(user)}


@router.get("/auth/me")
async def me(user: dict = Depends(current_user)):
    return public_user(user)


# ---------- agents ----------


class AgentFields(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    tagline: str | None = Field(default=None, max_length=120)
    instructions: str | None = Field(default=None, max_length=8000)
    greeting: str | None = Field(default=None, max_length=300)
    voice: str | None = None
    language: str | None = None
    calendar_enabled: bool | None = None
    active: bool | None = None


def _clean(body: AgentFields, user: dict) -> dict:
    data = body.model_dump(exclude_none=True)
    if "voice" in data and data["voice"] not in VOICES:
        raise HTTPException(422, f"Voice must be one of {', '.join(VOICES)}")
    if "language" in data and data["language"] not in LANGUAGES:
        raise HTTPException(422, "Unsupported language")
    if data.get("calendar_enabled") and not can_use_calendar(user):
        raise HTTPException(403, "Connect your Google Calendar on the Integrations page first")
    for key in ("name", "tagline", "instructions", "greeting"):
        if key in data:
            data[key] = data[key].strip()
    return data


def agent_out(agent: dict) -> dict:
    return {
        "id": str(agent["_id"]),
        "slug": agent["slug"],
        "name": agent["name"],
        "tagline": agent.get("tagline", ""),
        "instructions": agent.get("instructions", ""),
        "greeting": agent.get("greeting", ""),
        "voice": agent.get("voice", "Aoede"),
        "language": agent.get("language", ""),
        "calendar_enabled": bool(agent.get("calendar_enabled")),
        "active": bool(agent.get("active", True)),
        "created_at": agent["created_at"].isoformat(),
        "updated_at": agent["updated_at"].isoformat(),
    }


async def _owned(agent_id: str, user: dict) -> dict:
    try:
        oid = ObjectId(agent_id)
    except InvalidId:
        raise HTTPException(404, "Agent not found") from None
    agent = await db.agents.find_one({"_id": oid, "owner_id": user["_id"]})
    if not agent:
        raise HTTPException(404, "Agent not found")
    return agent


@router.get("/agents/meta")
async def agents_meta(user: dict = Depends(current_user)):
    return {
        "voices": VOICES,
        "languages": LANGUAGES,
        "defaults": {
            "name": DEFAULT_NAME,
            "tagline": DEFAULT_TAGLINE,
            "instructions": DEFAULT_INSTRUCTIONS,
        },
        "can_use_calendar": can_use_calendar(user),
    }


@router.get("/agents")
async def list_agents(user: dict = Depends(current_user)):
    cursor = db.agents.find({"owner_id": user["_id"]}).sort("created_at", -1)
    return [agent_out(a) async for a in cursor]


@router.post("/agents", status_code=201)
async def create_agent(body: AgentFields, user: dict = Depends(current_user)):
    data = _clean(body, user)
    now = _now()
    agent = {
        "owner_id": user["_id"],
        "slug": new_slug(),
        "name": DEFAULT_NAME,
        "tagline": DEFAULT_TAGLINE,
        "instructions": DEFAULT_INSTRUCTIONS,
        "greeting": "",
        "voice": "Aoede",
        "language": "",
        "calendar_enabled": False,
        "active": True,
        **data,
        "created_at": now,
        "updated_at": now,
    }
    result = await db.agents.insert_one(agent)
    agent["_id"] = result.inserted_id
    return agent_out(agent)


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str, user: dict = Depends(current_user)):
    return agent_out(await _owned(agent_id, user))


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: str, body: AgentFields, user: dict = Depends(current_user)):
    agent = await _owned(agent_id, user)
    data = _clean(body, user)
    if data:
        data["updated_at"] = _now()
        await db.agents.update_one({"_id": agent["_id"]}, {"$set": data})
        agent.update(data)
    return agent_out(agent)


@router.post("/agents/{agent_id}/new-link")
async def regenerate_link(agent_id: str, user: dict = Depends(current_user)):
    agent = await _owned(agent_id, user)
    agent["slug"] = new_slug()
    agent["updated_at"] = _now()
    await db.agents.update_one(
        {"_id": agent["_id"]}, {"$set": {"slug": agent["slug"], "updated_at": agent["updated_at"]}}
    )
    return agent_out(agent)


@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: str, user: dict = Depends(current_user)):
    agent = await _owned(agent_id, user)
    await db.agents.delete_one({"_id": agent["_id"]})


# ---------- public (the link shared with clients) ----------


async def find_active_agent(slug: str) -> dict | None:
    if not slug or len(slug) > 64:
        return None
    return await db.agents.find_one({"slug": slug, "active": True})


@router.get("/public/agents/{slug}")
async def public_agent(slug: str):
    agent = await find_active_agent(slug)
    if not agent:
        raise HTTPException(404, "This voice agent link is not available")
    return {
        "name": agent["name"],
        "tagline": agent.get("tagline", ""),
        "calendar_enabled": bool(agent.get("calendar_enabled")),
    }
