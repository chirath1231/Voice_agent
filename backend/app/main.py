"""FastAPI server for the Maya voice scheduling assistant.

Routes used by the React frontend:
  POST  /api/offer?agent=<slug>  WebRTC offer -> answer (starts a call with that agent)
  PATCH /api/offer           Trickle ICE candidates
  /api/auth/*, /api/agents/*, /api/public/agents/{slug}  accounts and agents (agents.py)
  DELETE /api/meetings/{id}  Cancel a meeting (Google Calendar event id)
  /api/integrations/twilio*, /api/twilio/*  phone calls (telephony.py)
  /api/integrations/whatsapp*, /api/twilio/whatsapp  WhatsApp chats (whatsapp.py)
  POST  /api/meetings/{id}/send-link  Invite {"email": ...} (Google sends time + Meet link)
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from loguru import logger
from pipecat.transports.smallwebrtc.connection import IceServer, SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)

from . import db
from .agents import find_active_agent
from .agents import router as agents_router
from .integrations import calendar_for_owner
from .integrations import router as integrations_router
from . import telephony, whatsapp
from .bot import run_bot
from .config import settings
from .gcal import CalendarError, calendar
from .mailer import EmailError, email_configured, send_meeting_link, valid_email

webrtc = SmallWebRTCRequestHandler(
    ice_servers=[IceServer(urls=url) for url in settings.ice_servers] or None,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not settings.gemini_api_key:
        logger.warning("GEMINI_API_KEY is not set: voice calls will fail to connect.")
    await db.init_db()
    await calendar.start()
    telephony.start_background_sync()
    whatsapp.start_background_sync()
    yield
    await calendar.stop()
    await webrtc.close()
    await db.close_db()


app = FastAPI(title="Maya voice agent", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(agents_router)
app.include_router(integrations_router)
app.include_router(telephony.router)
app.include_router(whatsapp.router)


# ---------- voice (WebRTC) ----------


@app.post("/api/offer")
async def offer(
    request: SmallWebRTCRequest,
    background_tasks: BackgroundTasks,
    agent_slug: str = Query("", alias="agent"),
):
    if not settings.gemini_api_key:
        raise HTTPException(500, "GEMINI_API_KEY is not configured on the server")
    agent = await find_active_agent(agent_slug)
    if not agent:
        raise HTTPException(404, "This voice agent link is not available")

    async def on_connection(connection: SmallWebRTCConnection):
        # Runs the bot after the SDP answer has been returned to the browser.
        background_tasks.add_task(run_bot, connection, agent)

    return await webrtc.handle_web_request(request=request, webrtc_connection_callback=on_connection)


@app.patch("/api/offer")
async def ice_candidates(request: SmallWebRTCPatchRequest):
    await webrtc.handle_patch_request(request)
    return {"status": "success"}


# ---------- meetings (Google Calendar via MCP) ----------


@app.delete("/api/meetings/{meeting_id}", status_code=204)
async def cancel_meeting(meeting_id: str):
    try:
        cancelled = await calendar.cancel(meeting_id)
    except CalendarError as e:
        raise HTTPException(503, str(e)) from e
    if not cancelled:
        raise HTTPException(404, "Meeting not found or already cancelled")


class SendLinkRequest(BaseModel):
    email: str


@app.post("/api/meetings/{meeting_id}/send-link")
async def send_link(meeting_id: str, body: SendLinkRequest, agent_slug: str = Query("", alias="agent")):
    """Invite the attendee: Google emails them the event (time + Meet link).
    `agent` is the share-link id of the agent that booked it (its owner's calendar)."""
    email = body.email.strip()
    if not valid_email(email):
        raise HTTPException(422, "That doesn't look like a valid email address")
    agent = await find_active_agent(agent_slug)
    cal = await calendar_for_owner(agent["owner_id"]) if agent else None
    if not cal:
        raise HTTPException(404, "Meeting not found")
    try:
        meeting = await cal.get(meeting_id, str(agent["_id"]))
        if meeting:
            meeting = await cal.invite(meeting_id, email)
    except CalendarError as e:
        raise HTTPException(503, str(e)) from e
    if not meeting:
        raise HTTPException(404, "Meeting not found")
    logger.info(f"Google Calendar invite sent for {meeting_id} (Meet: {meeting.meet_link})")

    # Optional extra note from our own mail sender (Gmail / Resend), if configured.
    if email_configured():
        try:
            await send_meeting_link(email, meeting)
        except EmailError as e:  # the Google invite already went out
            logger.warning(f"Extra meeting-link email failed: {e}")
    return {"sent": True, "email": email, "meet_link": meeting.meet_link}


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "gemini_key_set": bool(settings.gemini_api_key),
        "database_connected": await db.db_ok(),
        "calendar_connected": calendar.connected,
        "email_configured": email_configured(),
        "twilio_number": telephony.server_number() or None,
        "public_url_ok": telephony.public_url_ok(),
    }
