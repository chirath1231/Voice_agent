"""Phone calls through Twilio.

Each user can connect a Twilio phone number. When someone calls it, Twilio
asks our webhook what to do; we answer with TwiML that streams the call audio
to our WebSocket, where the user's chosen voice agent talks to the caller.

The server's own number (TWILIO_* in .env) belongs to the first admin account.
Every other user connects their own Twilio account and number, stored on their
user document:

  users.twilio  {account_sid, auth_token, phone_number, phone_sid, agent_id,
                 server_number (true = the .env number, its token stays in .env),
                 webhook_error, connected_at}

  GET    /api/integrations/twilio           status
  POST   /api/integrations/twilio/numbers   {account_sid, auth_token} -> numbers on that account
  POST   /api/integrations/twilio           connect {account_sid, auth_token, phone_number, agent_id}
  PATCH  /api/integrations/twilio           {agent_id}: which agent answers
  POST   /api/integrations/twilio/sync      point the number at this server again
  DELETE /api/integrations/twilio           disconnect

  POST   /api/twilio/voice                  Twilio's incoming-call webhook (public, signed). WhatsApp
                                            calls arrive here too (To/From "whatsapp:+..."), see whatsapp.py
  WS     /api/twilio/media                  Twilio Media Stream (the call audio)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import re
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr

import httpx
from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import Response
from loguru import logger
from pipecat.pipeline.worker import PipelineParams
from pipecat.runner.utils import parse_telephony_websocket
from pipecat.serializers.twilio import TwilioFrameSerializer
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from . import db
from .auth import current_user, sign_state, verify_state
from .config import settings

router = APIRouter(prefix="/api")

API = "https://api.twilio.com/2010-04-01"
VOICE_PATH = "/api/twilio/voice"
MEDIA_PATH = "/api/twilio/media"


class TwilioError(Exception):
    pass


# ---------- helpers ----------


def normalize_number(value: str) -> str:
    """'+94 77 123-4567' -> '+94771234567'."""
    digits = re.sub(r"\D", "", value or "")
    return f"+{digits}" if digits else ""


def server_number() -> str:
    if settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_phone_number:
        return normalize_number(settings.twilio_phone_number)
    return ""


def public_url_ok() -> bool:
    url = settings.public_base_url
    return url.startswith("https://") and "your-public" not in url


def voice_url() -> str:
    return f"{settings.public_base_url}{VOICE_PATH}"


def media_url() -> str:
    return "wss://" + settings.public_base_url.removeprefix("https://") + MEDIA_PATH


def credentials(twilio: dict) -> tuple[str, str]:
    """(account_sid, auth_token) for a user's twilio settings."""
    if twilio.get("server_number"):
        return settings.twilio_account_sid, settings.twilio_auth_token
    return twilio.get("account_sid", ""), twilio.get("auth_token", "")


def valid_signature(auth_token: str, url: str, params: dict[str, str], signature: str) -> bool:
    """Twilio's X-Twilio-Signature: HMAC-SHA1 of the URL plus the sorted POST params."""
    data = url + "".join(k + params[k] for k in sorted(params))
    digest = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature or "")


async def _api(method: str, sid: str, token: str, path: str, **kwargs) -> dict:
    try:
        async with httpx.AsyncClient(timeout=20, auth=(sid, token)) as http:
            r = await http.request(method, f"{API}/Accounts/{sid}{path}", **kwargs)
    except httpx.HTTPError as e:
        raise TwilioError(f"Could not reach Twilio: {e}") from e
    if r.status_code == 401:
        raise TwilioError("Twilio rejected the Account SID or Auth Token")
    if r.status_code >= 400:
        try:
            msg = r.json().get("message") or r.text
        except ValueError:
            msg = r.text
        raise TwilioError(f"Twilio error {r.status_code}: {msg}")
    return r.json()


async def list_numbers(sid: str, token: str) -> list[dict]:
    data = await _api("GET", sid, token, "/IncomingPhoneNumbers.json", params={"PageSize": 100})
    return [
        {
            "sid": n["sid"],
            "phone_number": n["phone_number"],
            "friendly_name": n.get("friendly_name") or n["phone_number"],
            "voice_url": n.get("voice_url") or "",
        }
        for n in data.get("incoming_phone_numbers", [])
        if (n.get("capabilities") or {}).get("voice", True)
    ]


async def point_number_here(sid: str, token: str, phone_number: str) -> str:
    """Set the number's "A call comes in" webhook to this server. Returns the number's SID."""
    if not public_url_ok():
        raise TwilioError("PUBLIC_BASE_URL is not set to this server's public https address")
    data = await _api(
        "GET", sid, token, "/IncomingPhoneNumbers.json", params={"PhoneNumber": phone_number}
    )
    numbers = data.get("incoming_phone_numbers") or []
    if not numbers:
        raise TwilioError(f"{phone_number} is not a number on this Twilio account")
    number_sid = numbers[0]["sid"]
    await _api(
        "POST",
        sid,
        token,
        f"/IncomingPhoneNumbers/{number_sid}.json",
        data={"VoiceUrl": voice_url(), "VoiceMethod": "POST"},
    )
    return number_sid


async def _sync_user(user: dict) -> str | None:
    """Point the user's number at this server; store and return any error."""
    twilio = user.get("twilio") or {}
    sid, token = credentials(twilio)
    error = None
    try:
        await point_number_here(sid, token, twilio["phone_number"])
    except TwilioError as e:
        error = str(e)
        logger.warning(f"Twilio webhook for {twilio.get('phone_number')} not updated: {e}")
    await db.users.update_one({"_id": user["_id"]}, {"$set": {"twilio.webhook_error": error}})
    return error


# ---------- the server's number and startup ----------


async def assign_server_number() -> None:
    """Give the .env number to the first admin account, unless someone already has it."""
    number = server_number()
    if not number or await db.users.find_one({"twilio.phone_number": number}):
        return
    # TWILIO_PHONE_NUMBER changed in .env: move the account holding the old one over.
    holder = await db.users.find_one({"twilio.server_number": True})
    if holder:
        try:
            await db.users.update_one(
                {"_id": holder["_id"]},
                {"$set": {"twilio.phone_number": number, "twilio.webhook_error": None}},
            )
        except DuplicateKeyError:
            return
        logger.info(f"Server Twilio number changed to {number} for {holder['email']}")
        return
    admin = await db.users.find_one(
        {"is_admin": True, "twilio": {"$exists": False}}, sort=[("created_at", 1)]
    )
    if not admin:
        return
    twilio = {
        "server_number": True,
        "phone_number": number,
        "agent_id": None,
        "connected_at": datetime.now(timezone.utc),
    }
    try:
        await db.users.update_one({"_id": admin["_id"]}, {"$set": {"twilio": twilio}})
    except DuplicateKeyError:
        return
    logger.info(f"Twilio number {number} assigned to {admin['email']}")
    await _sync_user({**admin, "twilio": twilio})


async def startup() -> None:
    """Assign the server's number and point every connected number at this server
    (PUBLIC_BASE_URL changes whenever an ngrok tunnel restarts)."""
    try:
        await assign_server_number()
        if not public_url_ok():
            if server_number() or await db.users.find_one({"twilio": {"$exists": True}}):
                logger.warning("PUBLIC_BASE_URL is not set: Twilio can't reach this server, phone calls won't work.")
            return
        async for user in db.users.find({"twilio.phone_number": {"$exists": True}}):
            await _sync_user(user)
    except Exception as e:  # noqa: BLE001 - never block startup on Twilio
        logger.error(f"Twilio startup sync failed: {e}")


# ---------- which agent answers ----------


async def answering_agent(user: dict) -> dict | None:
    """The agent picked for the number, else the user's newest active agent."""
    agent_id = (user.get("twilio") or {}).get("agent_id")
    if agent_id:
        try:
            agent = await db.agents.find_one(
                {"_id": ObjectId(agent_id), "owner_id": user["_id"], "active": True}
            )
        except InvalidId:
            agent = None
        if agent:
            return agent
    return await db.agents.find_one({"owner_id": user["_id"], "active": True}, sort=[("created_at", -1)])


async def _owned_agent_id(agent_id: str | None, user: dict) -> str | None:
    if not agent_id:
        return None
    try:
        found = await db.agents.find_one({"_id": ObjectId(agent_id), "owner_id": user["_id"]})
    except InvalidId:
        found = None
    if not found:
        raise HTTPException(404, "Agent not found")
    return agent_id


# ---------- routes for the signed-in user ----------


def _status(user: dict) -> dict:
    twilio = user.get("twilio") or {}
    sid = credentials(twilio)[0] if twilio else ""
    return {
        "connected": bool(twilio.get("phone_number")),
        "server_number": bool(twilio.get("server_number")),
        "phone_number": twilio.get("phone_number"),
        "account_sid": f"{sid[:6]}…{sid[-4:]}" if sid else None,
        "agent_id": twilio.get("agent_id"),
        "webhook_error": twilio.get("webhook_error"),
        "public_url_ok": public_url_ok(),
        "webhook_url": voice_url() if public_url_ok() else None,
        "connected_at": twilio["connected_at"].isoformat() if twilio.get("connected_at") else None,
    }


@router.get("/integrations/twilio")
async def twilio_status(user: dict = Depends(current_user)):
    return _status(user)


class Creds(BaseModel):
    account_sid: str = Field(pattern=r"^AC[0-9a-fA-F]{32}$")
    auth_token: str = Field(min_length=16, max_length=64)


class ConnectBody(Creds):
    phone_number: str = Field(min_length=4, max_length=20)
    agent_id: str | None = None


@router.post("/integrations/twilio/numbers")
async def twilio_numbers(body: Creds, user: dict = Depends(current_user)):
    try:
        return await list_numbers(body.account_sid, body.auth_token.strip())
    except TwilioError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/integrations/twilio")
async def twilio_connect(body: ConnectBody, user: dict = Depends(current_user)):
    number = normalize_number(body.phone_number)
    token = body.auth_token.strip()
    if number == server_number() and not (user.get("twilio") or {}).get("server_number"):
        raise HTTPException(409, "That number is already in use by another account")
    agent_id = await _owned_agent_id(body.agent_id, user)
    try:
        number_sid = await point_number_here(body.account_sid, token, number)
    except TwilioError as e:
        raise HTTPException(400, str(e)) from e
    twilio = {
        "account_sid": body.account_sid,
        "auth_token": token,
        "phone_number": number,
        "phone_sid": number_sid,
        "agent_id": agent_id,
        "server_number": False,
        "webhook_error": None,
        "connected_at": datetime.now(timezone.utc),
    }
    try:
        await db.users.update_one({"_id": user["_id"]}, {"$set": {"twilio": twilio}})
    except DuplicateKeyError:
        raise HTTPException(409, "That number is already connected to another account") from None
    logger.info(f"User {user['email']} connected Twilio number {number}")
    if user.get("whatsapp"):
        from .whatsapp import _sync_user as sync_whatsapp  # whatsapp imports this module

        await sync_whatsapp({**user, "twilio": twilio, "whatsapp": dict(user["whatsapp"])})
    return _status({**user, "twilio": twilio})


class AgentPick(BaseModel):
    agent_id: str | None = None


@router.patch("/integrations/twilio")
async def twilio_pick_agent(body: AgentPick, user: dict = Depends(current_user)):
    if not (user.get("twilio") or {}).get("phone_number"):
        raise HTTPException(404, "No phone number connected")
    agent_id = await _owned_agent_id(body.agent_id, user)
    await db.users.update_one({"_id": user["_id"]}, {"$set": {"twilio.agent_id": agent_id}})
    user["twilio"]["agent_id"] = agent_id
    return _status(user)


@router.post("/integrations/twilio/sync")
async def twilio_sync(user: dict = Depends(current_user)):
    if not (user.get("twilio") or {}).get("phone_number"):
        raise HTTPException(404, "No phone number connected")
    error = await _sync_user(user)
    if error:
        raise HTTPException(400, error)
    user["twilio"]["webhook_error"] = None
    return _status(user)


@router.delete("/integrations/twilio", status_code=204)
async def twilio_disconnect(user: dict = Depends(current_user)):
    # The number keeps pointing at this server, but the webhook no longer finds
    # an owner and tells callers the number isn't in service.
    # WhatsApp sends with these Twilio credentials, so it goes too.
    await db.users.update_one({"_id": user["_id"]}, {"$unset": {"twilio": "", "whatsapp": ""}})


# ---------- Twilio's webhook and media stream ----------


def _twiml(body: str) -> Response:
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>', media_type="text/xml")


def _say_and_hang_up(text: str) -> Response:
    return _twiml(f"<Say>{escape(text)}</Say><Hangup/>")


@router.post(VOICE_PATH.removeprefix("/api"))
async def twilio_voice(request: Request):
    form = await request.form()
    params = {k: str(v) for k, v in form.items()}
    to = normalize_number(params.get("To", ""))
    user = await db.users.find_one({"twilio.phone_number": to}) if to else None
    if not user:
        logger.warning(f"Twilio call to {to or '?'}: no account owns this number")
        return _say_and_hang_up("Sorry, this number is not in service.")

    sid, token = credentials(user["twilio"])
    # Twilio signs the exact URL it called: our public address, not request.url
    # (which is http://localhost behind a tunnel).
    signed_url = voice_url() + (f"?{request.url.query}" if request.url.query else "")
    if params.get("AccountSid") != sid or not valid_signature(
        token, signed_url, params, request.headers.get("X-Twilio-Signature", "")
    ):
        logger.warning(f"Twilio call to {to}: bad signature or account, rejected")
        raise HTTPException(403, "Invalid Twilio signature")

    agent = await answering_agent(user)
    if not agent:
        return _say_and_hang_up("Sorry, no assistant is available on this number right now.")

    channel = "WhatsApp call" if params.get("From", "").startswith("whatsapp:") else "Incoming call"
    logger.info(f"{channel} {params.get('CallSid')} from {params.get('From')} to {to} -> agent '{agent['name']}'")
    stream_token = sign_state(str(agent["_id"]), "twilio-call")
    caller = normalize_number(params.get("From", ""))
    return _twiml(
        f"<Connect><Stream url={quoteattr(media_url())}>"
        f"<Parameter name=\"token\" value={quoteattr(stream_token)}/>"
        f"<Parameter name=\"from_number\" value={quoteattr(caller)}/>"
        f"<Parameter name=\"to_number\" value={quoteattr(to)}/>"
        "</Stream></Connect>"
    )


@router.websocket(MEDIA_PATH.removeprefix("/api"))
async def twilio_media(websocket: WebSocket):
    from .bot import run_agent  # bot imports this package's modules; avoid a cycle

    await websocket.accept()
    try:
        transport_type, call = await parse_telephony_websocket(websocket)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Twilio media stream: bad handshake: {e}")
        await websocket.close()
        return
    body = call.get("body") or {}
    agent_id = verify_state(body.get("token", ""), "twilio-call") if transport_type == "twilio" else None
    try:
        agent = await db.agents.find_one({"_id": ObjectId(agent_id), "active": True}) if agent_id else None
    except InvalidId:
        agent = None
    owner = await db.users.find_one({"_id": agent["owner_id"]}) if agent else None
    if not agent or not owner or not (owner.get("twilio") or {}).get("phone_number"):
        logger.warning("Twilio media stream rejected (expired token or agent/number gone)")
        await websocket.close()
        return

    sid, token = credentials(owner["twilio"])
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=TwilioFrameSerializer(
                stream_sid=call["stream_id"],
                call_sid=call["call_id"],
                account_sid=sid,
                auth_token=token,  # used to hang up the call when the agent ends it
            ),
        ),
    )
    await run_agent(
        transport,
        agent,
        label=f"phone {call['call_id']}",
        phone=True,
        caller=body.get("from_number") or None,
        # Gemini Live takes 16 kHz in and speaks 24 kHz; the serializer converts
        # to and from the phone line's 8 kHz.
        pipeline_params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )


# Keep a reference so fire-and-forget startup work isn't garbage-collected.
_tasks: set[asyncio.Task] = set()


def start_background_sync() -> None:
    task = asyncio.create_task(startup())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
