"""Building the system prompt for one agent.

The owner writes `instructions` (who the agent is and what it does). The server
adds the current date/time, the calendar rules (only when the agent has the
calendar tools) and the voice style rules, so a custom prompt can't break them.
"""

from __future__ import annotations

from datetime import datetime

from .config import settings

DEFAULT_NAME = "Maya"
DEFAULT_TAGLINE = "Your meeting scheduling assistant"

DEFAULT_INSTRUCTIONS = """You are a warm and efficient meeting scheduling assistant.
Help the caller book, check, list and cancel meetings.
Reply in the language the caller speaks: English or Sinhala (සිංහල). Switch if they switch."""

# Gemini Live prebuilt voices.
VOICES = ["Aoede", "Kore", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus"]
# "" = follow the caller's language.
LANGUAGES = ["", "en-US", "en-GB", "en-IN", "si-LK", "ta-IN", "hi-IN"]

CALENDAR_RULES = """Calendar tools (meetings go into Google Calendar):
- You can book, list and cancel meetings, and check free times, using your tools.
- Working hours: {start}:00 to {end}:00. Default meeting length: {duration} minutes.
- To book you need a date, a time and the attendee's name. A title is optional; ask once, don't insist. Don't ask for an email before booking.
{email_rule}
- Resolve relative dates ("tomorrow", "next Friday") from the current date above.
- As soon as the user names a date and time, call check_time_slot to see if it is already booked. Never say a time is free without checking.
- If it is booked or outside working hours, tell them and offer the suggested times instead. If they ask what's booked or free on a day, use check_availability.
- Once the slot is free, repeat the day and time back in one short sentence and wait for a yes, then book it.
- Before cancelling, confirm which meeting. Use list_meetings to find its id; never say ids aloud.
- Never claim something is booked, cancelled or emailed unless you were told so.
- Pass language="si" to book_meeting when the conversation is in Sinhala, otherwise "en"."""

WEB_EMAIL_RULE = "- Right after a booking succeeds, ask for the user's email address so you can send them the meeting link. When they say it, call ask_for_email with the meeting_id and the address as you heard it, then tell them to check the box in the chat and press OK. If they don't want to give one, that's fine."

PHONE_EMAIL_RULE = "- This is a phone call: the caller can't see anything. Right after a booking succeeds, offer to email them the meeting invite. If they want it, ask them to spell the address, read it back letter by letter, and only after they say it's right call send_meeting_invite with the meeting_id and the address. If they don't want to give one, that's fine."

NO_TOOLS_RULES = """You have no tools in this call: you can't book, look up or send anything.
If the caller asks for that, say so politely and tell them what you can help with."""

CHAT_EMAIL_RULE = "- This is a WhatsApp chat. Right after a booking succeeds, offer to email them the meeting invite. If they want it, ask them to type their email address and call send_meeting_invite with the meeting_id and that address."

CHAT_STYLE = """Style: this is a WhatsApp chat, so keep replies short, warm and friendly, a few sentences at most.
Use a fitting emoji or two to feel natural and human (for example 👋 when greeting, 📅 for dates, ⏰ for times, ✅ when something is booked, 🙏 when thanking), but never more than two per message.
Plain text only: no markdown headings or tables. *Bold* sparingly is fine. Write dates and times clearly, like "Fri 12 Dec, 10:00 AM".
Buttons: when the customer has to pick from a few clear choices (times, yes/no, confirm/change), end your message with one last line
BUTTONS: choice 1 | choice 2 | choice 3
with at most 3 choices of at most 20 characters each, e.g. "BUTTONS: 9:00 AM | 9:30 AM | 10:00 AM" or "BUTTONS: Yes, book it ✅ | Change time". They show as tappable buttons and the customer's tap comes back to you as their message. Don't add buttons when the question is open."""

VOICE_STYLE = """Style: this is a live voice call, so keep replies to one or two short sentences, no lists, no markdown, no emojis.
Say times and numbers naturally, like "ten in the morning"."""


def system_prompt(
    agent: dict,
    *,
    phone: bool = False,
    caller: str | None = None,
    chat: bool = False,
    first_message: bool = False,
) -> str:
    now = datetime.now(settings.tz)
    rules = (
        CALENDAR_RULES.format(
            start=settings.work_start_hour,
            end=settings.work_end_hour,
            duration=settings.default_duration_min,
            email_rule=CHAT_EMAIL_RULE if chat else PHONE_EMAIL_RULE if phone else WEB_EMAIL_RULE,
        )
        if agent.get("calendar_enabled")
        else NO_TOOLS_RULES
    )
    parts = [
        f"Your name is {agent.get('name') or DEFAULT_NAME}.",
        (agent.get("instructions") or DEFAULT_INSTRUCTIONS).strip(),
        f"Current date and time: {now:%A %d %B %Y, %H:%M} ({settings.timezone}).",
    ]
    if phone:
        parts.append(
            "You are answering a phone call"
            + (f" from {caller}" if caller else "")
            + ". The audio can be unclear: if you didn't catch something, ask them to repeat it."
        )
    if chat:
        parts.append("You are chatting with a customer on WhatsApp" + (f" ({caller})" if caller else "") + ".")
        greeting = (agent.get("greeting") or "").strip()
        if first_message:
            parts.append(
                "This is their first message: start your reply with a short greeting"
                + (f' like: "{greeting}"' if greeting else "")
                + ", then answer them."
            )
    parts += [rules, CHAT_STYLE if chat else VOICE_STYLE]
    return "\n\n".join(parts)


def opening_message(agent: dict) -> str:
    """The hidden first user turn that makes the agent greet the caller."""
    greeting = (agent.get("greeting") or "").strip()
    if greeting:
        return f'Start the call by greeting me with this, in your own voice: "{greeting}"'
    return f"Greet me briefly as {agent.get('name') or DEFAULT_NAME} and ask how you can help."
