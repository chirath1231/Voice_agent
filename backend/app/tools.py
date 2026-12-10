"""Functions the realtime model can call during the conversation.

Pipecat reads each function's signature and Google-style docstring to build
the tool schema sent to Gemini, so the docstrings below are part of the prompt.
Every calendar operation goes to Google Calendar through the MCP server
(see gcal.py).
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timedelta

from loguru import logger
from pipecat.processors.frameworks.rtvi import RTVIServerMessageFrame
from pipecat.services.llm_service import FunctionCallParams

from .config import settings
from .gcal import CalendarBase, CalendarError, SlotTakenError
from .mailer import valid_email

# Id of the voice agent (MongoDB) running this call. bot.run_bot sets it, and the
# tasks Pipecat starts inside the call inherit it, so every tool call is scoped
# to the meetings that agent booked.
current_agent_id: ContextVar[str | None] = ContextVar("current_agent_id", default=None)
# The calendar this call books into: the agent owner's own Google Calendar, or
# the server's shared one (see integrations.calendar_for_owner).
current_calendar: ContextVar[CalendarBase | None] = ContextVar("current_calendar", default=None)


class _CurrentCalendar:
    """Forwards to the calendar of the call in progress."""

    def __getattr__(self, name: str):
        cal = current_calendar.get()
        if cal is None:
            raise CalendarError("No calendar is connected for this agent")
        return getattr(cal, name)


calendar = _CurrentCalendar()


def _parse_local(value: str) -> datetime:
    """Parse an ISO date/time; naive values are taken as the business timezone."""
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=settings.tz)
    return dt.astimezone(settings.tz)


def _speakable(dt: datetime) -> str:
    return dt.strftime("%A %d %B %Y at %I:%M %p").replace(" 0", " ")


def _span(start: datetime, end: datetime) -> str:
    start, end = start.astimezone(settings.tz), end.astimezone(settings.tz)
    return f"{start:%H:%M}-{end:%H:%M}"


def _slot_problem(start: datetime, end: datetime) -> dict | None:
    """Why a slot can't be booked regardless of the calendar (past / outside hours), or None."""
    if start <= datetime.now(settings.tz):
        return {"error": "That time is in the past. Ask for a future time."}
    if start.hour < settings.work_start_hour or end > start.replace(
        hour=settings.work_end_hour, minute=0, second=0, microsecond=0
    ):
        return {
            "error": "Outside working hours.",
            "working_hours": f"{settings.work_start_hour}:00-{settings.work_end_hour}:00",
        }
    return None


def _calendar_down(e: CalendarError) -> dict:
    logger.error(f"Calendar error: {e}")
    return {
        "error": "The calendar is unavailable right now. Apologise and suggest trying again shortly.",
        "details": str(e),
    }


async def _notify(params: FunctionCallParams, data: dict) -> None:
    """Send an RTVI server message to the browser (handled in App.tsx)."""
    await params.llm.push_frame(RTVIServerMessageFrame(data=data))


async def get_current_time(params: FunctionCallParams):
    """Get the current date and time in the business timezone. Use it to resolve words like 'today', 'tomorrow' or 'next Monday'."""
    now = datetime.now(settings.tz)
    await params.result_callback(
        {"now": now.isoformat(), "spoken": _speakable(now), "timezone": settings.timezone}
    )


async def check_availability(params: FunctionCallParams, date: str, duration_minutes: int = 30):
    """List the times already booked and the free meeting start times on a given day, from the Google Calendar. Use it when the user asks what's free or what's booked on a day.

    Args:
        date: The day to check, as YYYY-MM-DD.
        duration_minutes: Length of the meeting in minutes. Defaults to 30.
    """
    try:
        day = _parse_local(date)
    except ValueError:
        await params.result_callback({"error": f"Could not understand the date '{date}'."})
        return
    open_ = day.replace(hour=settings.work_start_hour, minute=0, second=0, microsecond=0)
    close = day.replace(hour=settings.work_end_hour, minute=0, second=0, microsecond=0)
    try:
        slots = await calendar.free_slots(day, timedelta(minutes=duration_minutes))
        busy = await calendar.busy(open_, close)
    except CalendarError as e:
        await params.result_callback(_calendar_down(e))
        return
    await params.result_callback(
        {
            "date": day.date().isoformat(),
            "working_hours": f"{settings.work_start_hour}:00-{settings.work_end_hour}:00",
            "already_booked": [_span(b0, b1) for b0, b1 in busy],
            "free_start_times": [s.strftime("%H:%M") for s in slots],
        }
    )


async def check_time_slot(params: FunctionCallParams, start_at: str, duration_minutes: int = 30):
    """Check whether a specific date and time is free or already booked in the Google Calendar. Call this as soon as the user names a date and time, before reading it back to them or booking it.

    Args:
        start_at: Start date and time as ISO 8601 local time, e.g. 2026-12-03T10:00.
        duration_minutes: Length of the meeting in minutes. Defaults to 30.
    """
    try:
        start = _parse_local(start_at)
    except ValueError:
        await params.result_callback({"error": f"Could not understand the time '{start_at}'."})
        return
    end = start + timedelta(minutes=duration_minutes or settings.default_duration_min)
    problem = _slot_problem(start, end)
    if problem:
        await params.result_callback({"available": False, **problem})
        return
    try:
        conflict = await calendar.find_conflict(start, end)
        alternatives = (
            await calendar.free_slots(start, end - start, limit=3) if conflict else []
        )
    except CalendarError as e:
        await params.result_callback(_calendar_down(e))
        return
    if conflict:
        await params.result_callback(
            {
                "available": False,
                "reason": "Already booked on the calendar.",
                "booked": _span(*conflict),
                "suggested_times": [s.strftime("%H:%M") for s in alternatives],
            }
        )
        return
    await params.result_callback({"available": True, "when": _speakable(start)})


async def book_meeting(
    params: FunctionCallParams,
    start_at: str,
    attendee_name: str,
    title: str = "Meeting",
    duration_minutes: int = 30,
    attendee_email: str | None = None,
    language: str = "en",
):
    """Book a meeting in Google Calendar. Only call this after the user has confirmed the date, time and their name.

    Args:
        start_at: Start date and time as ISO 8601 local time, e.g. 2026-12-03T10:00.
        attendee_name: Name of the person the meeting is for.
        title: Short title for the meeting, e.g. "Project review".
        duration_minutes: Length of the meeting in minutes. Defaults to 30.
        attendee_email: Attendee email address, if the user gave one. They will get a calendar invite.
        language: Language the user is speaking: "en" for English or "si" for Sinhala.
    """
    try:
        start = _parse_local(start_at)
    except ValueError:
        await params.result_callback({"error": f"Could not understand the time '{start_at}'."})
        return

    end = start + timedelta(minutes=duration_minutes or settings.default_duration_min)
    problem = _slot_problem(start, end)
    if problem:
        await params.result_callback(problem)
        return

    try:
        meeting = await calendar.book(
            title=title.strip() or "Meeting",
            attendee_name=attendee_name.strip(),
            attendee_email=(attendee_email or "").strip() or None,
            start_at=start,
            end_at=end,
            language="si" if language == "si" else "en",
            agent_id=current_agent_id.get(),
        )
    except SlotTakenError:
        try:
            alternatives = await calendar.free_slots(start, end - start, limit=3)
        except CalendarError:
            alternatives = []
        await params.result_callback(
            {
                "error": "That slot is already booked on the calendar.",
                "suggested_times": [s.strftime("%H:%M") for s in alternatives],
            }
        )
        return
    except CalendarError as e:
        await params.result_callback(_calendar_down(e))
        return

    logger.info(f"Booked Google Calendar event {meeting.id}: {meeting.title} at {meeting.start_at}")
    await _notify(params, {"type": "meeting_booked", "meeting": meeting.to_dict()})
    await params.result_callback(
        {"booked": True, "meeting_id": meeting.id, "when": _speakable(meeting.start_at)}
    )


async def ask_for_email(params: FunctionCallParams, meeting_id: str, heard_email: str = ""):
    """Show an email box in the user's chat so they can check the address and press OK; the meeting link is then emailed to them. Call this right after book_meeting succeeds and the user has said their email address.

    Args:
        meeting_id: The meeting_id returned by book_meeting.
        heard_email: The email address as you understood it, written normally (e.g. "nimal.perera@gmail.com"). Empty if unsure.
    """
    await _notify(
        params,
        {"type": "email_request", "meeting_id": meeting_id, "email": heard_email.strip().replace(" ", "")},
    )
    await params.result_callback(
        {
            "shown": True,
            "next": "Ask the user to check the email in the box in the chat, correct it if needed and press OK. "
            "Then wait; you will be told when the link has been sent. Do not call this again for the same meeting "
            "unless the user asks to change the address.",
        }
    )


async def send_meeting_invite(params: FunctionCallParams, meeting_id: str, email: str):
    """Email the caller the meeting invite (time and Google Meet link). Phone calls only: call it after book_meeting succeeds and the caller has confirmed the spelled-out address.

    Args:
        meeting_id: The meeting_id returned by book_meeting.
        email: The confirmed email address, written normally (e.g. "nimal.perera@gmail.com").
    """
    address = email.strip().replace(" ", "").lower()
    if not valid_email(address):
        await params.result_callback({"error": f"'{address}' is not a valid email address. Ask them to spell it again."})
        return
    try:
        meeting = await calendar.get(meeting_id, current_agent_id.get())
        if meeting:
            meeting = await calendar.invite(meeting_id, address)
    except CalendarError as e:
        await params.result_callback(_calendar_down(e))
        return
    if not meeting:
        await params.result_callback({"error": f"No booked meeting with id {meeting_id}."})
        return
    logger.info(f"Phone call: invite for {meeting_id} sent to {address}")
    await params.result_callback({"sent": True, "email": address})


async def list_meetings(params: FunctionCallParams):
    """List upcoming meetings that were booked through this assistant."""
    try:
        meetings = await calendar.upcoming(current_agent_id.get())
    except CalendarError as e:
        await params.result_callback(_calendar_down(e))
        return
    await params.result_callback(
        {
            "meetings": [
                {
                    "meeting_id": m.id,
                    "title": m.title,
                    "attendee_name": m.attendee_name,
                    "when": _speakable(m.start_at),
                }
                for m in meetings
            ]
        }
    )


async def cancel_meeting(params: FunctionCallParams, meeting_id: str):
    """Cancel a booked meeting. Call list_meetings first to find the id, and confirm with the user before cancelling.

    Args:
        meeting_id: The meeting_id returned by list_meetings.
    """
    try:
        meeting = await calendar.cancel(meeting_id, current_agent_id.get())
    except CalendarError as e:
        await params.result_callback(_calendar_down(e))
        return
    if not meeting:
        await params.result_callback({"error": f"No booked meeting with id {meeting_id}."})
        return
    logger.info(f"Cancelled Google Calendar event {meeting.id}")
    await _notify(params, {"type": "meeting_cancelled", "meeting_id": meeting.id})
    await params.result_callback({"cancelled": True, "title": meeting.title})


TOOLS = [
    get_current_time,
    check_availability,
    check_time_slot,
    book_meeting,
    ask_for_email,
    list_meetings,
    cancel_meeting,
]

# Phone callers can't see the chat's email box: they confirm the address aloud.
PHONE_TOOLS = [send_meeting_invite if f is ask_for_email else f for f in TOOLS]
