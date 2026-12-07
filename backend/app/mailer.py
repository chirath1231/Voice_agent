"""Optional extra email with the meeting's Google Meet link, via Gmail or Resend.

The main invite comes from Google Calendar itself (see gcal.GoogleCalendar.invite);
this only sends when EMAIL_FROM and a Gmail App Password or Resend key are set.
"""

from __future__ import annotations

import asyncio
import html
import re
import smtplib
from email.message import EmailMessage
from email.utils import parseaddr

import httpx

from .config import settings
from .gcal import Meeting

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class EmailError(Exception):
    """The email could not be sent (missing config or Resend rejected it)."""


def valid_email(value: str) -> bool:
    return bool(EMAIL_RE.match(value.strip()))


def email_configured() -> bool:
    return bool((settings.gmail_app_password or settings.resend_api_key) and settings.email_from)


async def send_meeting_link(to: str, meeting: Meeting) -> None:
    use_gmail = bool(settings.gmail_app_password)
    link = meeting.meet_link or settings.meeting_link
    missing = [
        name
        for name, value in (
            ("GMAIL_APP_PASSWORD" if use_gmail else "RESEND_API_KEY",
             settings.gmail_app_password if use_gmail else settings.resend_api_key),
            ("EMAIL_FROM", settings.email_from),
            ("a Meet link (or MEETING_LINK)", link),
        )
        if not value
    ]
    if missing:
        raise EmailError(f"Not configured on the server: {', '.join(missing)}")

    start = meeting.start_at.astimezone(settings.tz)
    when = start.strftime("%A %d %B %Y, %I:%M %p").replace(" 0", " ") + f" ({settings.timezone})"
    name = meeting.attendee_name or "there"

    text = (
        f"Hi {name},\n\n"
        f"Your meeting \"{meeting.title}\" is booked for {when}.\n\n"
        f"Join on Google Meet: {link}\n\n"
        "A Google Calendar invite has been sent too, so it's in your calendar with reminders.\n\n"
        "See you then,\nMaya"
    )
    body = (
        f"<p>Hi {html.escape(name)},</p>"
        f"<p>Your meeting <strong>{html.escape(meeting.title)}</strong> is booked for "
        f"<strong>{html.escape(when)}</strong>.</p>"
        f'<p><a href="{html.escape(link, quote=True)}">Join on Google Meet</a><br>'
        f"{html.escape(link)}</p>"
        "<p>See you then,<br>Maya</p>"
    )

    subject = f"Your meeting link: {meeting.title}"
    if use_gmail:
        await asyncio.to_thread(_send_gmail, to.strip(), subject, text, body)
        return

    sender_domain = parseaddr(settings.email_from)[1].rpartition("@")[2].lower()
    if sender_domain in {"gmail.com", "googlemail.com"}:
        raise EmailError(
            "Resend can't send from a gmail.com address. Set GMAIL_APP_PASSWORD to send "
            "through Gmail, or use a sender on a domain verified in Resend."
        )

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            res = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                json={
                    "from": settings.email_from,
                    "to": [to.strip()],
                    "subject": subject,
                    "text": text,
                    "html": body,
                },
            )
    except httpx.HTTPError as e:
        raise EmailError(f"Could not reach Resend: {e}") from e

    if res.status_code >= 400:
        try:
            detail = res.json().get("message", res.text)
        except ValueError:
            detail = res.text
        raise EmailError(f"Resend rejected the email ({res.status_code}): {detail}")


def _send_gmail(to: str, subject: str, text: str, body: str) -> None:
    """Send through Gmail's SMTP server with an App Password (blocking; run in a thread)."""
    login = parseaddr(settings.email_from)[1]
    msg = EmailMessage()
    msg["From"] = settings.email_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
            smtp.login(login, settings.gmail_app_password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise EmailError(
            "Gmail refused the login. Check that EMAIL_FROM is your Gmail address and "
            "GMAIL_APP_PASSWORD is a valid App Password."
        ) from e
    except (smtplib.SMTPException, OSError) as e:
        raise EmailError(f"Gmail could not send the email: {e}") from e
