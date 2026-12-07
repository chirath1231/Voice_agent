"""Per-user integrations: "Connect Google Calendar".

Each user signs in with Google in the browser (OAuth web flow). Their refresh
token is stored on their user document in MongoDB (`users.google`), and their
agents then book into *their* calendar through the Google Calendar REST API
(UserGoogleCalendar below). Users who haven't connected fall back to the
server's shared MCP calendar if they are an admin, or have no calendar tools.

  GET    /api/integrations                    status of each integration
  POST   /api/integrations/google/start       -> {url}: send the browser there
  GET    /api/integrations/google/callback    Google redirects here after sign-in
  DELETE /api/integrations/google             disconnect (revokes the token)
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from loguru import logger

from . import db
from .auth import current_user, sign_state, verify_state
from .config import settings
from .gcal import (
    AGENT_TAG,
    MAYA_TAG,
    UPCOMING_DAYS,
    CalendarBase,
    CalendarError,
    Language,
    Meeting,
    SlotTakenError,
    _parse,
    _to_meeting,
    calendar as shared_calendar,
)

router = APIRouter(prefix="/api/integrations")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/calendar/v3"
SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.freebusy",
]


# ---------- OAuth client ----------


def _client() -> tuple[str, str] | None:
    """(client_id, client_secret) from .env, or from the OAuth client JSON."""
    if settings.google_client_id and settings.google_client_secret:
        return settings.google_client_id, settings.google_client_secret
    path = settings.google_oauth_credentials
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            info = data.get("web") or data.get("installed") or {}
            if info.get("client_id") and info.get("client_secret"):
                return info["client_id"], info["client_secret"]
        except (OSError, ValueError):
            logger.warning(f"Could not read Google OAuth client from {path}")
    return None


def _redirect_uri() -> str:
    return settings.google_redirect_uri or f"{settings.frontend_url}/api/integrations/google/callback"


# ---------- routes ----------


@router.get("")
async def integrations(user: dict = Depends(current_user)):
    google = user.get("google") or {}
    return {
        "google": {
            "available": _client() is not None,
            "connected": bool(google.get("refresh_token")),
            "email": google.get("email"),
            "connected_at": google["connected_at"].isoformat() if google.get("connected_at") else None,
            "redirect_uri": _redirect_uri(),
            # Admins without their own connection still have the server's calendar.
            "shared_calendar": bool(user.get("is_admin")) and shared_calendar.connected,
        }
    }


@router.post("/google/start")
async def google_start(user: dict = Depends(current_user)):
    client = _client()
    if not client:
        raise HTTPException(503, "Google sign-in isn't set up on the server (no OAuth client)")
    params = {
        "client_id": client[0],
        "redirect_uri": _redirect_uri(),
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",  # we need a refresh token
        "prompt": "consent",  # ...every time, even on reconnect
        "include_granted_scopes": "true",
        "state": sign_state(str(user["_id"]), "google"),
    }
    if user.get("email"):
        params["login_hint"] = user["email"]
    return {"url": f"{AUTH_URL}?{urlencode(params)}"}


def _back(status: str, detail: str = "") -> RedirectResponse:
    query = urlencode({"google": status, **({"detail": detail} if detail else {})})
    return RedirectResponse(f"{settings.frontend_url}/integrations?{query}", status_code=302)


@router.get("/google/callback")
async def google_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return _back("error", "Google sign-in was cancelled" if error == "access_denied" else error)
    user_id = verify_state(state, "google")
    client = _client()
    if not user_id or not code or not client:
        return _back("error", "The sign-in link expired. Please try again.")
    try:
        async with httpx.AsyncClient(timeout=20) as http:
            r = await http.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": client[0],
                    "client_secret": client[1],
                    "redirect_uri": _redirect_uri(),
                    "grant_type": "authorization_code",
                },
            )
        tokens = r.json()
        if r.status_code != 200:
            raise ValueError(tokens.get("error_description") or tokens.get("error") or r.text)
    except (httpx.HTTPError, ValueError) as e:
        logger.error(f"Google token exchange failed: {e}")
        return _back("error", f"Google sign-in failed: {e}")

    granted = set(tokens.get("scope", "").split())
    if not {SCOPES[2], SCOPES[3]} <= granted:
        return _back("error", "Please allow access to your calendar (tick all the boxes on Google's screen).")
    if not tokens.get("refresh_token"):
        return _back("error", "Google didn't return a long-lived token. Please try again.")

    # The id_token came straight from Google over TLS, so reading it without
    # verifying the signature is fine here; we only want the email.
    email = None
    if tokens.get("id_token"):
        email = jwt.decode(tokens["id_token"], options={"verify_signature": False}).get("email")

    now = datetime.now(timezone.utc)
    await db.users.update_one(
        {"_id": ObjectId(user_id)},
        {
            "$set": {
                "google": {
                    "email": email,
                    "refresh_token": tokens["refresh_token"],
                    "access_token": tokens.get("access_token"),
                    "expires_at": now + timedelta(seconds=int(tokens.get("expires_in", 0)) - 60),
                    "scope": tokens.get("scope"),
                    "calendar_id": "primary",
                    "connected_at": now,
                }
            }
        },
    )
    logger.info(f"User {user_id} connected Google Calendar ({email})")
    return _back("connected")


@router.get("/google/events")
async def google_events(user: dict = Depends(current_user)):
    """Upcoming meetings the user's agents booked into their calendar."""
    cal = await calendar_for_owner(user["_id"])
    if not cal:
        raise HTTPException(404, "No calendar connected")
    try:
        meetings = await cal.upcoming()
    except CalendarError as e:
        raise HTTPException(503, str(e)) from e
    return [m.to_dict() for m in meetings[:50]]


@router.delete("/google", status_code=204)
async def google_disconnect(user: dict = Depends(current_user)):
    google = user.get("google") or {}
    if google.get("refresh_token"):
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                await http.post(REVOKE_URL, data={"token": google["refresh_token"]})
        except httpx.HTTPError as e:  # still forget it locally
            logger.warning(f"Revoking Google token failed: {e}")
    await db.users.update_one({"_id": user["_id"]}, {"$unset": {"google": ""}})
    if not user.get("is_admin"):
        # Without a calendar their agents can't keep the booking tools.
        await db.agents.update_many(
            {"owner_id": user["_id"], "calendar_enabled": True}, {"$set": {"calendar_enabled": False}}
        )


# ---------- which calendar an agent uses ----------


async def calendar_for_owner(owner_id: ObjectId) -> CalendarBase | None:
    """The owner's own Google Calendar if connected, else the shared one for admins."""
    user = await db.users.find_one({"_id": owner_id})
    if not user:
        return None
    if (user.get("google") or {}).get("refresh_token"):
        return UserGoogleCalendar(user)
    if user.get("is_admin"):
        return shared_calendar
    return None


def can_use_calendar(user: dict) -> bool:
    return bool((user.get("google") or {}).get("refresh_token")) or bool(user.get("is_admin"))


# ---------- the user's calendar via the REST API ----------

_book_locks: dict[str, asyncio.Lock] = {}


def _rfc3339(dt: datetime) -> str:
    return dt.astimezone(settings.tz).isoformat(timespec="seconds")


def _meet_request() -> dict:
    return {"createRequest": {"requestId": uuid.uuid4().hex, "conferenceSolutionKey": {"type": "hangoutsMeet"}}}


class UserGoogleCalendar(CalendarBase):
    def __init__(self, user: dict) -> None:
        self.user_id: ObjectId = user["_id"]
        self.google: dict = dict(user["google"])
        self.calendar_id: str = self.google.get("calendar_id") or "primary"
        self.lock = _book_locks.setdefault(str(self.user_id), asyncio.Lock())

    async def _token(self, http: httpx.AsyncClient) -> str:
        expires = self.google.get("expires_at")
        if expires and expires.tzinfo is None:  # in case the driver returns naive UTC
            expires = expires.replace(tzinfo=timezone.utc)
        if self.google.get("access_token") and expires and expires > datetime.now(timezone.utc):
            return self.google["access_token"]
        client = _client()
        if not client:
            raise CalendarError("Google sign-in isn't set up on the server")
        r = await http.post(
            TOKEN_URL,
            data={
                "client_id": client[0],
                "client_secret": client[1],
                "refresh_token": self.google["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        data = r.json()
        if r.status_code != 200:
            if data.get("error") == "invalid_grant":
                raise CalendarError(
                    "Google Calendar access was removed or expired. "
                    "The owner needs to reconnect it on the Integrations page."
                )
            raise CalendarError(f"Google token refresh failed: {data.get('error_description') or r.text}")
        self.google["access_token"] = data["access_token"]
        self.google["expires_at"] = datetime.now(timezone.utc) + timedelta(
            seconds=int(data.get("expires_in", 3600)) - 60
        )
        await db.users.update_one(
            {"_id": self.user_id},
            {"$set": {"google.access_token": self.google["access_token"], "google.expires_at": self.google["expires_at"]}},
        )
        return self.google["access_token"]

    async def _req(self, method: str, path: str, *, params: Any = None, body: dict | None = None) -> dict | None:
        """Call the Calendar API. Returns None on 404/410 (missing or deleted)."""
        try:
            async with httpx.AsyncClient(timeout=30) as http:
                token = await self._token(http)
                r = await http.request(
                    method,
                    f"{API}{path}",
                    params=params,
                    json=body,
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError as e:
            raise CalendarError(f"Could not reach Google Calendar: {e}") from e
        if r.status_code in (404, 410):
            return None
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = r.text
            raise CalendarError(f"Google Calendar error {r.status_code}: {msg}")
        return r.json() if r.content else {}

    def _events(self) -> str:
        return f"/calendars/{self.calendar_id}/events"

    # ---------- queries ----------

    async def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        data = await self._req(
            "POST",
            "/freeBusy",
            body={
                "timeMin": _rfc3339(start),
                "timeMax": _rfc3339(end),
                "timeZone": settings.timezone,
                "items": [{"id": self.calendar_id}],
            },
        ) or {}
        entry = (data.get("calendars") or {}).get(self.calendar_id) or {}
        if entry.get("errors"):
            raise CalendarError(f"Free/busy lookup failed: {entry['errors']}")
        return [(_parse(b["start"]), _parse(b["end"])) for b in entry.get("busy", [])]

    async def upcoming(self, agent_id: str | None = None) -> list[Meeting]:
        now = datetime.now(settings.tz)
        tags = [f"{MAYA_TAG}=1"] + ([f"{AGENT_TAG}={agent_id}"] if agent_id else [])
        params = [
            ("timeMin", _rfc3339(now)),
            ("timeMax", _rfc3339(now + timedelta(days=UPCOMING_DAYS))),
            ("singleEvents", "true"),
            ("orderBy", "startTime"),
            ("maxResults", "250"),
            *[("privateExtendedProperty", t) for t in tags],
        ]
        data = await self._req("GET", self._events(), params=params) or {}
        meetings = [m for e in data.get("items", []) if (m := _to_meeting(e))]
        return [m for m in meetings if m.status == "booked" and m.end_at > now]

    async def get(self, meeting_id: str, agent_id: str | None = None) -> Meeting | None:
        event = await self._req("GET", f"{self._events()}/{meeting_id}")
        if not event:
            return None
        props = ((event.get("extendedProperties") or {}).get("private")) or {}
        if props.get(MAYA_TAG) != "1" or (agent_id and props.get(AGENT_TAG) != agent_id):
            return None
        return _to_meeting(event)

    # ---------- mutations ----------

    async def book(
        self,
        *,
        title: str,
        attendee_name: str,
        attendee_email: str | None,
        start_at: datetime,
        end_at: datetime,
        language: Language,
        agent_id: str | None = None,
    ) -> Meeting:
        async with self.lock:
            conflict = await self.find_conflict(start_at, end_at)
            if conflict:
                raise SlotTakenError(*conflict)
            body: dict[str, Any] = {
                "summary": title,
                "description": f"Booked by your voice assistant for {attendee_name}.",
                "start": {"dateTime": _rfc3339(start_at), "timeZone": settings.timezone},
                "end": {"dateTime": _rfc3339(end_at), "timeZone": settings.timezone},
                "extendedProperties": {
                    "private": {
                        MAYA_TAG: "1",
                        "attendee_name": attendee_name,
                        "language": language,
                        **({AGENT_TAG: agent_id} if agent_id else {}),
                    }
                },
                "conferenceData": _meet_request(),
            }
            if attendee_email:
                body["attendees"] = [{"email": attendee_email, "displayName": attendee_name}]
            event = await self._req(
                "POST",
                self._events(),
                params={"conferenceDataVersion": 1, "sendUpdates": "all" if attendee_email else "none"},
                body=body,
            )
        meeting = _to_meeting(event or {})
        if not meeting:
            raise CalendarError("Google Calendar did not return the created event")
        meeting.attendee_name = attendee_name
        if not meeting.meet_link:  # Meet creation can finish a moment later
            await asyncio.sleep(1.5)
            fresh = await self.get(meeting.id)
            meeting.meet_link = fresh.meet_link if fresh else None
        return meeting

    async def invite(self, meeting_id: str, email: str) -> Meeting | None:
        meeting = await self.get(meeting_id)
        if not meeting or meeting.status == "cancelled":
            return None
        body: dict[str, Any] = {"attendees": [{"email": email}]}
        if not meeting.meet_link:
            body["conferenceData"] = _meet_request()
        event = await self._req(
            "PATCH",
            f"{self._events()}/{meeting_id}",
            params={"sendUpdates": "all", "conferenceDataVersion": 1},
            body=body,
        )
        updated = _to_meeting(event or {}) or meeting
        updated.attendee_name = updated.attendee_name or meeting.attendee_name
        updated.attendee_email = email
        updated.meet_link = updated.meet_link or meeting.meet_link
        return updated

    async def cancel(self, meeting_id: str, agent_id: str | None = None) -> Meeting | None:
        meeting = await self.get(meeting_id, agent_id)
        if not meeting or meeting.status == "cancelled":
            return None
        await self._req(
            "DELETE",
            f"{self._events()}/{meeting_id}",
            params={"sendUpdates": "all" if meeting.attendee_email else "none"},
        )
        meeting.status = "cancelled"
        return meeting

