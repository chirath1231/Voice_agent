"""Google Calendar, reached through the Google Calendar MCP server.

The backend is an MCP *client*: it starts `@cocal/google-calendar-mcp` as a
child process (stdio) and calls its tools (`list-events`, `get-freebusy`,
`create-event`, `delete-event`, ...). Google sign-in and tokens are handled
entirely by that MCP server; see README.md for the one-time `auth` step.

Meetings booked by Maya are tagged with a private extended property
(`maya=1`) so the app lists and cancels only its own events, while
availability checks still see everything on the calendar.

Every booking gets a Google Meet link (`conferenceData.createRequest`). When
the attendee's email is added, Google emails them the invite with the Meet
link and the meeting time, and adds it to their calendar.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from loguru import logger
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

try:  # mcp 2.x
    from mcp.shared.exceptions import MCPError as McpError
except ImportError:  # mcp 1.x
    from mcp.shared.exceptions import McpError

from .config import settings

Language = Literal["en", "si"]

MAYA_TAG = "maya"
AGENT_TAG = "agent"  # id of the voice agent (MongoDB) that booked the event
CALL_TIMEOUT_S = 30
UPCOMING_DAYS = 60
EVENT_FIELDS = ["extendedProperties", "hangoutLink", "conferenceData"]


class CalendarError(Exception):
    """The calendar could not be reached or rejected the request."""


class SlotTakenError(Exception):
    def __init__(self, busy_start: datetime, busy_end: datetime):
        super().__init__(f"Calendar is busy from {busy_start} to {busy_end}")
        self.busy_start = busy_start
        self.busy_end = busy_end


@dataclass
class Meeting:
    id: str
    title: str
    attendee_name: str
    attendee_email: str | None
    start_at: datetime
    end_at: datetime
    language: Language
    status: Literal["booked", "cancelled"] = "booked"
    link: str | None = None  # the event in Google Calendar
    meet_link: str | None = None  # Google Meet video call

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "attendee_name": self.attendee_name,
            "attendee_email": self.attendee_email,
            # ISO 8601 with UTC offset; the frontend's `new Date(...)` parses it.
            "start_at": self.start_at.isoformat(),
            "end_at": self.end_at.isoformat(),
            "language": self.language,
            "status": self.status,
            "link": self.link,
            "meet_link": self.meet_link,
        }


# ---------- helpers ----------


def _local(dt: datetime) -> str:
    """Naive local time string; the MCP server applies `timeZone` to it."""
    return dt.astimezone(settings.tz).replace(tzinfo=None).isoformat(timespec="seconds")


def _parse(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=settings.tz)
    return dt.astimezone(settings.tz)


def _meet_link(event: dict) -> str | None:
    if event.get("hangoutLink"):
        return event["hangoutLink"]
    points = (event.get("conferenceData") or {}).get("entryPoints") or []
    return next((p.get("uri") for p in points if p.get("entryPointType") == "video"), None)


def _to_meeting(event: dict) -> Meeting | None:
    start = (event.get("start") or {}).get("dateTime")
    end = (event.get("end") or {}).get("dateTime")
    if not start or not end:  # all-day events aren't meetings Maya booked
        return None
    props = ((event.get("extendedProperties") or {}).get("private")) or {}
    attendees = event.get("attendees") or []
    email = next((a.get("email") for a in attendees if not a.get("self")), None)
    return Meeting(
        id=event["id"],
        title=event.get("summary") or "Meeting",
        attendee_name=props.get("attendee_name") or "",
        attendee_email=email or None,
        start_at=_parse(start),
        end_at=_parse(end),
        language="si" if props.get("language") == "si" else "en",
        status="cancelled" if event.get("status") == "cancelled" else "booked",
        link=event.get("htmlLink"),
        meet_link=_meet_link(event),
    )


# ---------- shared slot logic ----------


class CalendarBase:
    """What tools.py needs from a calendar. Subclasses provide busy(), upcoming(),
    book(), get(), invite() and cancel(); slot finding is shared."""

    async def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        raise NotImplementedError

    async def find_conflict(self, start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
        for b_start, b_end in await self.busy(start, end):
            if b_start < end and start < b_end:
                return b_start, b_end
        return None

    async def free_slots(self, day: datetime, duration: timedelta, limit: int = 6) -> list[datetime]:
        """Free start times on `day` within working hours, on 30-minute steps."""
        open_ = day.replace(hour=settings.work_start_hour, minute=0, second=0, microsecond=0)
        close = day.replace(hour=settings.work_end_hour, minute=0, second=0, microsecond=0)
        busy = await self.busy(open_, close)
        now = datetime.now(settings.tz)
        slots: list[datetime] = []
        t = open_
        while t + duration <= close and len(slots) < limit:
            if t > now and not any(b0 < t + duration and t < b1 for b0, b1 in busy):
                slots.append(t)
            t += timedelta(minutes=30)
        return slots


# ---------- MCP connection ----------


class GoogleCalendar(CalendarBase):
    """The server's shared calendar, through the MCP server."""

    def __init__(self) -> None:
        self._session: ClientSession | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._last_error = "not started"
        self._book_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._session is not None

    def _server_params(self) -> StdioServerParameters:
        parts = shlex.split(settings.gcal_mcp_command, posix=os.name != "nt")
        # Windows (non-POSIX) splitting keeps the quotes around quoted paths.
        parts = [p[1:-1] if len(p) > 1 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
        command = shutil.which(parts[0]) or parts[0]
        env = dict(os.environ)
        if settings.google_oauth_credentials:
            env["GOOGLE_OAUTH_CREDENTIALS"] = os.path.abspath(settings.google_oauth_credentials)
        return StdioServerParameters(command=command, args=parts[1:], env=env)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="google-calendar-mcp")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except (asyncio.TimeoutError, Exception):
                self._task.cancel()

    async def _run(self) -> None:
        """Keep one MCP session open; reconnect with backoff if it drops."""
        delay = 2
        while not self._stop.is_set():
            try:
                async with stdio_client(self._server_params()) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = {t.name for t in (await session.list_tools()).tools}
                        missing = {"list-events", "get-freebusy", "create-event", "delete-event"} - tools
                        if missing:
                            raise CalendarError(f"MCP server lacks tools: {sorted(missing)}")
                        self._session = session
                        self._ready.set()
                        delay = 2
                        logger.info("Connected to Google Calendar MCP server")
                        await self._stop.wait()
            except Exception as e:  # noqa: BLE001 - keep the app alive and retry
                while getattr(e, "exceptions", None):  # unwrap TaskGroup errors
                    e = e.exceptions[0]
                self._last_error = str(e) or type(e).__name__
                logger.error(f"Google Calendar MCP connection failed: {self._last_error}")
            finally:
                self._session = None
                self._ready.clear()
            if not self._stop.is_set():
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, 60)

    async def _call(self, tool: str, args: dict[str, Any]) -> dict:
        if not self._session:
            try:
                await asyncio.wait_for(self._ready.wait(), timeout=20)
            except asyncio.TimeoutError:
                raise CalendarError(f"Calendar not connected ({self._last_error})") from None
        session = self._session
        if session is None:
            raise CalendarError(f"Calendar not connected ({self._last_error})")
        try:
            result = await asyncio.wait_for(session.call_tool(tool, args), timeout=CALL_TIMEOUT_S)
        except McpError as e:
            raise CalendarError(_explain(e.error.message)) from e
        except asyncio.TimeoutError:
            raise CalendarError(f"Calendar did not answer within {CALL_TIMEOUT_S}s") from None
        text = "".join(getattr(c, "text", "") for c in result.content)
        # mcp 2.x: is_error, mcp 1.x: isError
        if getattr(result, "is_error", None) or getattr(result, "isError", False):
            raise CalendarError(_explain(text))
        try:
            return json.loads(text) if text else {}
        except json.JSONDecodeError:
            return {"text": text}

    # ---------- queries ----------

    async def upcoming(self, agent_id: str | None = None) -> list[Meeting]:
        """Maya-booked meetings that haven't ended yet, soonest first.
        With `agent_id`, only the ones that agent booked."""
        now = datetime.now(settings.tz)
        tags = [f"{MAYA_TAG}=1"] + ([f"{AGENT_TAG}={agent_id}"] if agent_id else [])
        data = await self._call(
            "list-events",
            {
                "calendarId": settings.google_calendar_id,
                "timeMin": _local(now),
                "timeMax": _local(now + timedelta(days=UPCOMING_DAYS)),
                "timeZone": settings.timezone,
                "privateExtendedProperty": tags,
                "fields": EVENT_FIELDS,
            },
        )
        meetings = [m for e in data.get("events", []) if (m := _to_meeting(e))]
        return sorted(
            (m for m in meetings if m.status == "booked" and m.end_at > now),
            key=lambda m: m.start_at,
        )

    async def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """Busy intervals on the calendar (all events, not only Maya's)."""
        cal = settings.google_calendar_id
        data = await self._call(
            "get-freebusy",
            {
                "calendars": [{"id": cal}],
                "timeMin": _local(start),
                "timeMax": _local(end),
                "timeZone": settings.timezone,
            },
        )
        entry = (data.get("calendars") or {}).get(cal) or {}
        if entry.get("errors"):
            raise CalendarError(f"Free/busy lookup failed: {entry['errors']}")
        return [(_parse(b["start"]), _parse(b["end"])) for b in entry.get("busy", [])]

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
        async with self._book_lock:
            conflict = await self.find_conflict(start_at, end_at)
            if conflict:
                raise SlotTakenError(*conflict)
            args: dict[str, Any] = {
                "calendarId": settings.google_calendar_id,
                "summary": title,
                "description": f"Booked by Maya (voice assistant) for {attendee_name}.",
                "start": _local(start_at),
                "end": _local(end_at),
                "timeZone": settings.timezone,
                "extendedProperties": {
                    "private": {
                        MAYA_TAG: "1",
                        "attendee_name": attendee_name,
                        "language": language,
                        **({AGENT_TAG: agent_id} if agent_id else {}),
                    }
                },
                "sendUpdates": "all" if attendee_email else "none",
                # Ask Google to create a Meet link for this event.
                "conferenceData": {
                    "createRequest": {
                        "requestId": uuid.uuid4().hex,
                        "conferenceSolutionKey": {"type": "hangoutsMeet"},
                    }
                },
            }
            if attendee_email:
                args["attendees"] = [{"email": attendee_email, "displayName": attendee_name}]
            data = await self._call("create-event", args)
        meeting = _to_meeting(data.get("event") or {})
        if not meeting:
            raise CalendarError("Calendar did not return the created event")
        meeting.attendee_name = attendee_name
        meeting.language = language
        if not meeting.meet_link:
            # Meet creation can finish a moment after the event is created.
            await asyncio.sleep(1.5)
            fresh = await self.get(meeting.id)
            meeting.meet_link = fresh.meet_link if fresh else None
            if not meeting.meet_link:
                logger.warning(f"Google did not return a Meet link for event {meeting.id}")
        return meeting

    async def get(self, meeting_id: str, agent_id: str | None = None) -> Meeting | None:
        """A Maya-booked event by id, or None if it isn't one or doesn't exist.
        With `agent_id`, also None if a different agent booked it."""
        try:
            data = await self._call(
                "get-event",
                {
                    "calendarId": settings.google_calendar_id,
                    "eventId": meeting_id,
                    "fields": EVENT_FIELDS,
                },
            )
        except CalendarError as e:
            if "not found" in str(e).lower() or "404" in str(e):
                return None
            raise
        event = data.get("event", data)
        props = ((event.get("extendedProperties") or {}).get("private")) or {}
        if props.get(MAYA_TAG) != "1":
            return None
        if agent_id and props.get(AGENT_TAG) != agent_id:
            return None
        return _to_meeting(event)

    async def invite(self, meeting_id: str, email: str) -> Meeting | None:
        """Add `email` as the attendee; Google emails them the invite (time + Meet link)."""
        meeting = await self.get(meeting_id)
        if not meeting or meeting.status == "cancelled":
            return None
        args: dict[str, Any] = {
            "calendarId": settings.google_calendar_id,
            "eventId": meeting_id,
            "attendees": [{"email": email}],
            "sendUpdates": "all",
        }
        if not meeting.meet_link:  # older events booked before Meet links were added
            args["conferenceData"] = {
                "createRequest": {
                    "requestId": uuid.uuid4().hex,
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
        data = await self._call("update-event", args)
        updated = _to_meeting(data.get("event", data)) or meeting
        updated.attendee_name = updated.attendee_name or meeting.attendee_name
        updated.attendee_email = email
        updated.meet_link = updated.meet_link or meeting.meet_link
        return updated

    async def cancel(self, meeting_id: str, agent_id: str | None = None) -> Meeting | None:
        """Delete a Maya-booked event. Returns None if it isn't one or is gone."""
        meeting = await self.get(meeting_id, agent_id)
        if not meeting or meeting.status == "cancelled":
            return None
        await self._call(
            "delete-event",
            {
                "calendarId": settings.google_calendar_id,
                "eventId": meeting_id,
                "sendUpdates": "all" if meeting.attendee_email else "none",
            },
        )
        meeting.status = "cancelled"
        return meeting


def _explain(message: str) -> str:
    low = message.lower()
    if any(k in low for k in ("authenticat", "account tokens", "invalid_grant", "needs-reauth")):
        return (
            "Google Calendar is not signed in (or the sign-in expired). "
            "Run the auth step from the backend README, then restart the server. "
            f"Details: {message}"
        )
    return message


# One shared calendar connection for the whole process.
calendar = GoogleCalendar()
