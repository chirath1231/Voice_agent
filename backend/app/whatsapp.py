"""WhatsApp chat through Twilio.

A user who has connected a Twilio number (telephony.py) can turn on WhatsApp
for it. Customers then message that number on WhatsApp and one of the user's
agents chats back in text, with the same instructions and calendar tools it
uses on calls. WhatsApp always uses the same number as calls (users.twilio.phone_number),
which must be a registered WhatsApp sender in Twilio (Console -> Messaging ->
Senders -> WhatsApp senders); its webhook is set to /api/twilio/whatsapp.

WhatsApp voice calls: Twilio sends them to a TwiML Application selected on the
sender (Voice Endpoint Configuration). We keep one, CALLS_APP_NAME, pointed at the
normal call webhook (/api/twilio/voice), so WhatsApp calls are answered by the
same Gemini Live voice agent as phone calls.

  users.whatsapp  {number, agent_id, sender_sid, webhook_error, calls_app_sid,
                   calls_error, connected_at}
  whatsapp_chats  {owner_id, customer, history [{role, text}], updated_at}
                  (dropped after 24 h without messages, like WhatsApp's own session window)

  GET    /api/integrations/whatsapp        status
  POST   /api/integrations/whatsapp        turn on {number?, agent_id}
  PATCH  /api/integrations/whatsapp        {agent_id}
  POST   /api/integrations/whatsapp/sync   point the sender's webhook here again
  DELETE /api/integrations/whatsapp        turn off

  POST   /api/twilio/whatsapp              Twilio's incoming-message webhook (public, signed)
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from loguru import logger
from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from . import db
from .auth import current_user
from .config import settings
from .integrations import calendar_for_owner
from .prompts import system_prompt
from .telephony import (
    API,
    TwilioError,
    _api,
    _owned_agent_id,
    credentials,
    normalize_number,
    public_url_ok,
    valid_signature,
    voice_url,
)
from .tools import PHONE_TOOLS, current_agent_id, current_calendar

router = APIRouter(prefix="/api")

WEBHOOK_PATH = "/api/twilio/whatsapp"
CALLS_APP_NAME = "Voice agent - WhatsApp calls"
SENDERS_API = "https://messaging.twilio.com/v2/Channels/Senders"
HISTORY_LIMIT = 30  # messages kept per chat
MAX_TOOL_ROUNDS = 6
WHATSAPP_MAX_CHARS = 1600
# Tried after GEMINI_CHAT_MODEL when it is overloaded (503), rate-limited (429),
# unavailable (404) or too slow. (The 2.5 models are closed to new API keys.)
FALLBACK_MODELS = ["gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite"]
MODEL_TIMEOUT_SECS = 25
FAILED_REPLY = "Sorry, something went wrong on my side. Please try again in a moment."


def webhook_url() -> str:
    return f"{settings.public_base_url}{WEBHOOK_PATH}"


# ---------- Twilio: sender webhook and sending messages ----------


async def point_sender_here(sid: str, token: str, number: str) -> str:
    """Set the WhatsApp sender's incoming-message webhook to this server. Returns its SID."""
    if not public_url_ok():
        raise TwilioError("PUBLIC_BASE_URL is not set to this server's public https address")
    try:
        async with httpx.AsyncClient(timeout=20, auth=(sid, token)) as http:
            r = await http.get(SENDERS_API, params={"Channel": "whatsapp", "PageSize": 100})
            if r.status_code == 401:
                raise TwilioError("Twilio rejected the Account SID or Auth Token")
            r.raise_for_status()
            sender = next(
                (s for s in r.json().get("senders", []) if normalize_number(s.get("sender_id", "")) == number),
                None,
            )
            if not sender:
                raise TwilioError(
                    f"{number} is not a WhatsApp sender on this Twilio account yet. Register it in Twilio "
                    "Console -> Messaging -> Senders -> WhatsApp senders, then press Re-link"
                )
            r = await http.post(
                f"{SENDERS_API}/{sender['sid']}",
                json={"webhook": {"callback_url": webhook_url(), "callback_method": "POST"}},
            )
            r.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise TwilioError(f"Twilio error {e.response.status_code}: {e.response.text[:200]}") from e
    except httpx.HTTPError as e:
        raise TwilioError(f"Could not reach Twilio: {e}") from e
    return sender["sid"]


async def send_whatsapp(sid: str, token: str, from_number: str, to_number: str, text: str) -> None:
    chunks = [text[i : i + WHATSAPP_MAX_CHARS] for i in range(0, len(text), WHATSAPP_MAX_CHARS)] or [""]
    async with httpx.AsyncClient(timeout=20, auth=(sid, token)) as http:
        for chunk in chunks:
            r = await http.post(
                f"{API}/Accounts/{sid}/Messages.json",
                data={"From": f"whatsapp:{from_number}", "To": f"whatsapp:{to_number}", "Body": chunk},
            )
            if r.status_code >= 400:
                raise TwilioError(f"Twilio error {r.status_code}: {r.text[:200]}")


# ---------- interactive messages: typing indicator and quick-reply buttons ----------

TYPING_API = "https://messaging.twilio.com/v3/Indicators/Typing.json"
CONTENT_API = "https://content.twilio.com/v1/Content"
# The agent asks for buttons by ending its reply with a line "BUTTONS: Yes | No".
BUTTONS_LINE = re.compile(r"\n?[ \t]*\[?BUTTONS:\s*(.+?)\]?\s*$", re.IGNORECASE)
MAX_BUTTONS = 3  # WhatsApp's limit for in-session messages
MAX_BUTTON_TITLE = 20
MAX_BUTTONS_BODY = 1024
# Quick-reply templates with 1-3 buttons, made once per Twilio account: {(account_sid, n): HX...}
_button_templates: dict[tuple[str, int], str] = {}


def split_buttons(reply: str) -> tuple[str, list[str]]:
    """'Pick a time\nBUTTONS: 9:00 AM | 9:30 AM' -> ('Pick a time', ['9:00 AM', '9:30 AM'])."""
    m = BUTTONS_LINE.search(reply)
    if not m:
        return reply.strip(), []
    titles = [t.strip().strip('"*')[:MAX_BUTTON_TITLE].strip() for t in m.group(1).split("|")]
    titles = list(dict.fromkeys(t for t in titles if t))[:MAX_BUTTONS]
    return reply[: m.start()].strip(), titles


async def show_typing(sid: str, token: str, message_sid: str) -> None:
    """Mark the customer's message read (blue ticks) and show "typing…" (Twilio beta; lasts up to 25 s)."""
    try:
        async with httpx.AsyncClient(timeout=10, auth=(sid, token)) as http:
            r = await http.post(TYPING_API, json={"messageId": message_sid, "channel": "whatsapp"})
        if r.status_code >= 400:
            logger.debug(f"WhatsApp typing indicator refused: {r.status_code} {r.text[:150]}")
    except httpx.HTTPError as e:
        logger.debug(f"WhatsApp typing indicator failed: {e}")


async def _keep_typing(sid: str, token: str, message_sid: str) -> None:
    while True:
        await show_typing(sid, token, message_sid)
        await asyncio.sleep(20)


async def _button_template(http: httpx.AsyncClient, sid: str, n: int) -> str:
    """The quick-reply template with n buttons: body {{1}}, button titles {{2}}..{{n+1}}."""
    key = (sid, n)
    if key in _button_templates:
        return _button_templates[key]
    name = f"voice_agent_quick_reply_{n}"
    url = CONTENT_API
    params: dict | None = {"PageSize": 200}
    while url:  # reuse one made earlier (e.g. before a restart)
        r = await http.get(url, params=params)
        r.raise_for_status()
        page = r.json()
        for c in page.get("contents", []):
            if c.get("friendly_name") == name:
                _button_templates[key] = c["sid"]
                return c["sid"]
        url, params = (page.get("meta") or {}).get("next_page_url"), None
    actions = [{"title": f"{{{{{i + 2}}}}}", "id": f"button_{i + 1}"} for i in range(n)]
    r = await http.post(
        CONTENT_API,
        json={
            "friendly_name": name,
            "language": "en",
            "variables": {"1": "How can I help?", **{str(i + 2): f"Option {i + 1}" for i in range(n)}},
            "types": {
                "twilio/quick-reply": {"body": "{{1}}", "actions": actions},
                "twilio/text": {"body": "{{1}}"},
            },
        },
    )
    r.raise_for_status()
    _button_templates[key] = r.json()["sid"]
    logger.info(f"Created WhatsApp quick-reply template {name}")
    return _button_templates[key]


async def send_reply(sid: str, token: str, from_number: str, to_number: str, reply: str) -> None:
    """Send the agent's reply; a trailing BUTTONS: line becomes tappable quick-reply buttons."""
    text, buttons = split_buttons(reply)
    if buttons and len(text) <= MAX_BUTTONS_BODY:
        try:
            async with httpx.AsyncClient(timeout=20, auth=(sid, token)) as http:
                content_sid = await _button_template(http, sid, len(buttons))
                variables = {"1": text or "Choose one:", **{str(i + 2): b for i, b in enumerate(buttons)}}
                r = await http.post(
                    f"{API}/Accounts/{sid}/Messages.json",
                    data={
                        "From": f"whatsapp:{from_number}",
                        "To": f"whatsapp:{to_number}",
                        "ContentSid": content_sid,
                        "ContentVariables": json.dumps(variables),
                    },
                )
                r.raise_for_status()
            return
        except httpx.HTTPError as e:
            detail = e.response.text[:200] if isinstance(e, httpx.HTTPStatusError) else str(e)
            logger.warning(f"WhatsApp buttons not sent, sending plain text instead: {detail}")
    if buttons:  # no buttons possible: list the options instead
        text = text + "\n\n" + "\n".join(f"▫️ {b}" for b in buttons)
    await send_whatsapp(sid, token, from_number, to_number, text)


async def ensure_calls_app(sid: str, token: str) -> str:
    """Create or update the TwiML Application that sends WhatsApp calls to our voice webhook."""
    if not public_url_ok():
        raise TwilioError("PUBLIC_BASE_URL is not set to this server's public https address")
    found = await _api("GET", sid, token, "/Applications.json", params={"FriendlyName": CALLS_APP_NAME})
    apps = found.get("applications") or []
    data = {"FriendlyName": CALLS_APP_NAME, "VoiceUrl": voice_url(), "VoiceMethod": "POST"}
    path = f"/Applications/{apps[0]['sid']}.json" if apps else "/Applications.json"
    return (await _api("POST", sid, token, path, data=data))["sid"]


async def _sync_user(user: dict) -> str | None:
    """Keep WhatsApp on the user's call number and point its sender's webhook here."""
    twilio = user.get("twilio") or {}
    number = twilio.get("phone_number") or ""
    sid, token = credentials(twilio)
    error, sender_sid = None, None
    if not number:
        error = "Connect a Twilio phone number first"
    else:
        try:
            sender_sid = await point_sender_here(sid, token, number)
        except TwilioError as e:
            error = str(e)
            logger.warning(f"WhatsApp webhook for {number} not set: {e}")
    calls_app_sid, calls_error = None, None
    if number:
        try:
            calls_app_sid = await ensure_calls_app(sid, token)
        except TwilioError as e:
            calls_error = str(e)
            logger.warning(f"WhatsApp calls app not set up: {e}")
    try:
        await db.users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {
                    "whatsapp.number": number,
                    "whatsapp.webhook_error": error,
                    "whatsapp.sender_sid": sender_sid,
                    "whatsapp.calls_app_sid": calls_app_sid,
                    "whatsapp.calls_error": calls_error,
                }
            },
        )
    except DuplicateKeyError:
        error = "That WhatsApp number is already in use by another account"
        await db.users.update_one({"_id": user["_id"]}, {"$set": {"whatsapp.webhook_error": error}})
    if user.get("whatsapp") is not None:
        user["whatsapp"].update(
            number=number,
            webhook_error=error,
            sender_sid=sender_sid,
            calls_app_sid=calls_app_sid,
            calls_error=calls_error,
        )
    return error


async def startup_sync() -> None:
    """PUBLIC_BASE_URL changes when an ngrok tunnel restarts: re-point every sender."""
    if not public_url_ok():
        return
    try:
        async for user in db.users.find({"whatsapp.number": {"$exists": True}}):
            await _sync_user(user)
    except Exception as e:  # noqa: BLE001 - never block startup on Twilio
        logger.error(f"WhatsApp startup sync failed: {e}")


# ---------- the chat itself (Gemini, text) ----------

_client: genai.Client | None = None


def _gemini() -> genai.Client:
    global _client
    if _client is None:
        # One attempt per model: when one is busy we move on to the next
        # instead of letting the SDK retry it for minutes.
        _client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )
    return _client


async def _generate(contents: list[types.Content], config: types.GenerateContentConfig):
    """generate_content on the chat model, falling back to other models while Google is busy."""
    models = list(dict.fromkeys([settings.chat_model, *FALLBACK_MODELS]))
    for i, model in enumerate(models):
        try:
            return await asyncio.wait_for(
                _gemini().aio.models.generate_content(model=model, contents=contents, config=config),
                MODEL_TIMEOUT_SECS,
            )
        except (genai_errors.APIError, TimeoutError) as e:
            code = getattr(e, "code", "timeout")
            if code not in (404, 429, 500, 503, 504, "timeout") or i == len(models) - 1:
                raise
            logger.warning(f"Gemini {model} unavailable ({code}), trying {models[i + 1]}")


# ---------- voice notes, photos and files ----------

MAX_MEDIA = 3
MAX_MEDIA_BYTES = 15 * 1024 * 1024
TRANSCRIBE_PROMPT = (
    "Transcribe this WhatsApp voice message exactly as spoken, in its original language "
    "(English, Sinhala or a mix; write Sinhala in Sinhala script). Output only the transcript. "
    "If nothing intelligible is said, output exactly: (inaudible)"
)


async def download_media(sid: str, token: str, url: str) -> bytes:
    """Twilio media URLs need the account's credentials and redirect to storage."""
    async with httpx.AsyncClient(timeout=30, auth=(sid, token), follow_redirects=True) as http:
        r = await http.get(url)
        r.raise_for_status()
    if len(r.content) > MAX_MEDIA_BYTES:
        raise ValueError("file too large")
    return r.content


async def transcribe(audio: bytes, mime: str) -> str:
    resp = await _generate(
        [
            types.Content(
                role="user",
                parts=[types.Part.from_bytes(data=audio, mime_type=mime), types.Part.from_text(text=TRANSCRIBE_PROMPT)],
            )
        ],
        types.GenerateContentConfig(),
    )
    return (resp.text or "").strip()


async def read_media(sid: str, token: str, text: str, media: list[tuple[str, str]]) -> tuple[str, list[types.Part]]:
    """Turn a message's attachments into text for the agent (voice notes are transcribed,
    so the chat history keeps what was said) and parts it can look at (photos, PDFs)."""
    notes: list[str] = []
    parts: list[types.Part] = []
    for url, mime in media:
        mime = (mime or "").split(";")[0].strip().lower()
        try:
            if mime.startswith("audio/"):
                said = await transcribe(await download_media(sid, token, url), mime)
                if not said or said == "(inaudible)":
                    notes.append("(The customer sent a voice message that couldn't be understood. Ask them to say it again or type it.)")
                else:
                    notes.append(f"🎤 (voice message) {said}")
            elif mime.startswith("image/") or mime == "application/pdf":
                parts.append(types.Part.from_bytes(data=await download_media(sid, token, url), mime_type=mime))
                notes.append("(The customer sent a photo.)" if mime.startswith("image/") else "(The customer sent a PDF.)")
            else:
                notes.append(f"(The customer sent a {mime or 'file'} you can't open. Ask them to type or send a voice message instead.)")
        except Exception as e:  # noqa: BLE001 - one bad attachment shouldn't drop the message
            logger.warning(f"WhatsApp media {mime} could not be read: {e}")
            notes.append("(The customer sent an attachment that couldn't be opened. Ask them to type their message.)")
    return "\n".join([*notes, text] if text else notes), parts


class _NoFrames:
    """Stands in for the Pipecat LLM service the tools push UI frames to."""

    async def push_frame(self, *_args, **_kwargs) -> None:
        pass


async def _run_tool(wrapper: DirectFunctionWrapper, args: dict) -> dict:
    result: dict = {}

    async def result_callback(value, *_, **__):
        result["value"] = value

    params = SimpleNamespace(
        function_name=wrapper.name,
        tool_call_id="",
        arguments=args,
        llm=_NoFrames(),
        result_callback=result_callback,
    )
    try:
        await wrapper.invoke(args, params)
    except Exception as e:  # noqa: BLE001 - tell the model, don't crash the chat
        logger.exception(f"WhatsApp tool {wrapper.name} failed")
        return {"error": f"The tool failed: {e}"}
    value = result.get("value")
    return value if isinstance(value, dict) else {"result": value}


async def agent_reply(
    agent: dict, customer: str, history: list[dict], text: str, attachments: list[types.Part] | None = None
) -> str:
    """The agent's answer to `text`, given the earlier messages of this chat."""
    current_agent_id.set(str(agent["_id"]))
    cal = await calendar_for_owner(agent["owner_id"]) if agent.get("calendar_enabled") else None
    current_calendar.set(cal)
    agent = {**agent, "calendar_enabled": cal is not None}

    wrappers = {f.__name__: DirectFunctionWrapper(f) for f in PHONE_TOOLS} if cal else {}
    tools = (
        [
            types.Tool(
                function_declarations=[
                    types.FunctionDeclaration(
                        name=w.name,
                        description=w.description,
                        parameters_json_schema={
                            "type": "object",
                            "properties": w.properties,
                            "required": w.required,
                        },
                    )
                    for w in wrappers.values()
                ]
            )
        ]
        if wrappers
        else None
    )
    config = types.GenerateContentConfig(
        system_instruction=system_prompt(agent, caller=customer, chat=True, first_message=not history),
        tools=tools,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    contents: list[types.Content] = [
        types.Content(role=m["role"], parts=[types.Part.from_text(text=m["text"])]) for m in history
    ]
    contents.append(types.Content(role="user", parts=[*(attachments or []), types.Part.from_text(text=text)]))

    for _ in range(MAX_TOOL_ROUNDS):
        resp = await _generate(contents, config)
        calls = resp.function_calls or []
        if not calls:
            parts = (resp.candidates[0].content.parts or []) if resp.candidates and resp.candidates[0].content else []
            return "".join(p.text for p in parts if p.text and not p.thought).strip()
        contents.append(resp.candidates[0].content)
        responses = []
        for call in calls:
            wrapper = wrappers.get(call.name or "")
            out = await _run_tool(wrapper, dict(call.args or {})) if wrapper else {"error": "Unknown tool"}
            logger.info(f"WhatsApp tool {call.name} -> {out}")
            responses.append(types.Part.from_function_response(name=call.name or "", response=out))
        contents.append(types.Content(role="user", parts=responses))
    return "Sorry, I couldn't finish that. Could you try again?"


# One reply at a time per chat, so quick messages are answered in order.
_locks: dict[tuple[str, str], asyncio.Lock] = {}
_tasks: set[asyncio.Task] = set()


async def handle_message(
    owner: dict, agent: dict, customer: str, text: str, message_sid: str = "", media: list | None = None
) -> None:
    key = (str(owner["_id"]), customer)
    lock = _locks.setdefault(key, asyncio.Lock())
    sid, token = credentials(owner["twilio"])
    typing = asyncio.create_task(_keep_typing(sid, token, message_sid)) if message_sid else None
    try:
        await _answer(owner, agent, customer, text, lock, sid, token, media or [])
    finally:
        if typing:
            typing.cancel()
    if not lock.locked():
        _locks.pop(key, None)


async def _answer(
    owner: dict, agent: dict, customer: str, text: str, lock: asyncio.Lock, sid: str, token: str, media: list
) -> None:
    async with lock:
        chat = await db.whatsapp_chats.find_one({"owner_id": owner["_id"], "customer": customer}) or {}
        history = chat.get("history", []) if chat.get("agent_id") == agent["_id"] else []
        history = [m for m in history if m["text"] != FAILED_REPLY]
        parts: list[types.Part] = []
        if media:
            text, parts = await read_media(sid, token, text, media)
        try:
            reply = await agent_reply(agent, customer, history, text, parts)
        except Exception as e:  # noqa: BLE001
            logger.error(f"WhatsApp reply to {customer} failed: {e}")
            reply = FAILED_REPLY
        if not reply:
            return
        if reply != FAILED_REPLY:
            history = (history + [{"role": "user", "text": text}, {"role": "model", "text": reply}])[-HISTORY_LIMIT:]
            await db.whatsapp_chats.update_one(
                {"owner_id": owner["_id"], "customer": customer},
                {"$set": {"agent_id": agent["_id"], "history": history, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
        try:
            await send_reply(sid, token, owner["whatsapp"]["number"], customer, reply)
        except (TwilioError, httpx.HTTPError) as e:
            logger.error(f"WhatsApp send to {customer} failed: {e}")


async def answering_agent(user: dict) -> dict | None:
    agent_id = (user.get("whatsapp") or {}).get("agent_id")
    if agent_id:
        try:
            agent = await db.agents.find_one({"_id": ObjectId(agent_id), "owner_id": user["_id"], "active": True})
        except InvalidId:
            agent = None
        if agent:
            return agent
    return await db.agents.find_one({"owner_id": user["_id"], "active": True}, sort=[("created_at", -1)])


@router.post(WEBHOOK_PATH.removeprefix("/api"))
async def whatsapp_webhook(request: Request):
    form = await request.form()
    params = {k: str(v) for k, v in form.items()}
    to = normalize_number(params.get("To", "").removeprefix("whatsapp:"))
    customer = normalize_number(params.get("From", "").removeprefix("whatsapp:"))
    owner = await db.users.find_one({"whatsapp.number": to}) if to else None
    if not owner or not (owner.get("twilio") or {}).get("phone_number"):
        logger.warning(f"WhatsApp message to {to or '?'}: no account owns this number")
        return _empty()

    sid, token = credentials(owner["twilio"])
    signed_url = webhook_url() + (f"?{request.url.query}" if request.url.query else "")
    if params.get("AccountSid") != sid or not valid_signature(
        token, signed_url, params, request.headers.get("X-Twilio-Signature", "")
    ):
        logger.warning(f"WhatsApp message to {to}: bad signature or account, rejected")
        raise HTTPException(403, "Invalid Twilio signature")

    text = params.get("Body", "").strip()
    media = [
        (params[f"MediaUrl{i}"], params.get(f"MediaContentType{i}", ""))
        for i in range(min(int(params.get("NumMedia", "0") or 0), MAX_MEDIA))
        if params.get(f"MediaUrl{i}")
    ]
    agent = await answering_agent(owner)
    if not (text or media) or not customer or not agent:
        return _empty()

    logger.info(f"WhatsApp {params.get('MessageSid')} from {customer} to {to} -> agent '{agent['name']}'")
    # Answer Twilio now (it waits at most 15 s) and reply through the REST API.
    task = asyncio.create_task(handle_message(owner, agent, customer, text, params.get("MessageSid", ""), media))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return _empty()


def _empty() -> Response:
    return Response('<?xml version="1.0" encoding="UTF-8"?><Response/>', media_type="text/xml")


# ---------- routes for the signed-in user ----------


def _status(user: dict) -> dict:
    twilio = user.get("twilio") or {}
    wa = user.get("whatsapp") or {}
    return {
        "twilio_connected": bool(twilio.get("phone_number")),
        "twilio_number": twilio.get("phone_number"),
        "enabled": bool(wa.get("number")),
        "number": wa.get("number"),
        "agent_id": wa.get("agent_id"),
        "webhook_error": wa.get("webhook_error"),
        "public_url_ok": public_url_ok(),
        "webhook_url": webhook_url() if public_url_ok() else None,
        "calls_app_name": CALLS_APP_NAME if wa.get("calls_app_sid") else None,
        "calls_app_sid": wa.get("calls_app_sid"),
        "calls_error": wa.get("calls_error"),
        "connected_at": wa["connected_at"].isoformat() if wa.get("connected_at") else None,
    }


@router.get("/integrations/whatsapp")
async def whatsapp_status(user: dict = Depends(current_user)):
    return _status(user)


class EnableBody(BaseModel):
    agent_id: str | None = None


@router.post("/integrations/whatsapp")
async def whatsapp_enable(body: EnableBody, user: dict = Depends(current_user)):
    twilio = user.get("twilio") or {}
    if not twilio.get("phone_number"):
        raise HTTPException(400, "Connect a Twilio phone number first")
    number = twilio["phone_number"]
    agent_id = await _owned_agent_id(body.agent_id, user)
    wa = {
        "number": number,
        "agent_id": agent_id,
        "sender_sid": None,
        "webhook_error": None,
        "connected_at": datetime.now(timezone.utc),
    }
    try:
        await db.users.update_one({"_id": user["_id"]}, {"$set": {"whatsapp": wa}})
    except DuplicateKeyError:
        raise HTTPException(409, "That WhatsApp number is already in use by another account") from None
    user = {**user, "whatsapp": wa}
    # A sender that isn't set up yet is not fatal: the card explains what to do.
    await _sync_user(user)
    logger.info(f"User {user['email']} turned on WhatsApp for {number}")
    return _status(user)


class AgentPick(BaseModel):
    agent_id: str | None = None


@router.patch("/integrations/whatsapp")
async def whatsapp_pick_agent(body: AgentPick, user: dict = Depends(current_user)):
    if not (user.get("whatsapp") or {}).get("number"):
        raise HTTPException(404, "WhatsApp is not turned on")
    agent_id = await _owned_agent_id(body.agent_id, user)
    await db.users.update_one({"_id": user["_id"]}, {"$set": {"whatsapp.agent_id": agent_id}})
    user["whatsapp"]["agent_id"] = agent_id
    return _status(user)


@router.post("/integrations/whatsapp/sync")
async def whatsapp_sync(user: dict = Depends(current_user)):
    if not (user.get("whatsapp") or {}).get("number"):
        raise HTTPException(404, "WhatsApp is not turned on")
    error = await _sync_user(user)
    if error:
        raise HTTPException(400, error)
    return _status(user)


@router.delete("/integrations/whatsapp", status_code=204)
async def whatsapp_disable(user: dict = Depends(current_user)):
    await db.users.update_one({"_id": user["_id"]}, {"$unset": {"whatsapp": ""}})
    await db.whatsapp_chats.delete_many({"owner_id": user["_id"]})


def start_background_sync() -> None:
    task = asyncio.create_task(startup_sync())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
