"""Settings read from environment variables (or a .env file)."""

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv(override=True)


def _list(name: str, default: str) -> list[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    # Gemini Live model, e.g. gemini-3.8-live. Empty = Pipecat's default.
    live_model: str = field(default_factory=lambda: os.getenv("GEMINI_LIVE_MODEL", ""))
    # Text model for WhatsApp chats (whatsapp.py).
    chat_model: str = field(default_factory=lambda: os.getenv("GEMINI_CHAT_MODEL", "gemini-3.8-flash"))
    # Prebuilt Gemini voice (Aoede, Kore, Puck, Charon, ...).
    voice: str = field(default_factory=lambda: os.getenv("GEMINI_VOICE", "Aoede"))
    # Speech language code, e.g. en-US. Empty = let Gemini follow the caller's
    # language, which keeps English/Sinhala switching working.
    language: str = field(default_factory=lambda: os.getenv("GEMINI_LANGUAGE", ""))

    timezone: str = field(default_factory=lambda: os.getenv("TIMEZONE", "Asia/Colombo"))
    work_start_hour: int = field(default_factory=lambda: int(os.getenv("WORK_START_HOUR", "9")))
    work_end_hour: int = field(default_factory=lambda: int(os.getenv("WORK_END_HOUR", "18")))
    default_duration_min: int = field(
        default_factory=lambda: int(os.getenv("DEFAULT_MEETING_MINUTES", "30"))
    )

    cors_origins: list[str] = field(
        default_factory=lambda: _list("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    )
    # Optional comma-separated STUN/TURN URLs. Needed only when the browser and
    # server aren't on the same network (e.g. deployed behind NAT).
    ice_servers: list[str] = field(default_factory=lambda: _list("ICE_SERVERS", ""))

    # Google Calendar via MCP (see README: "Connect Google Calendar").
    # Path to the OAuth client JSON downloaded from Google Cloud ("Desktop app" type).
    google_oauth_credentials: str = field(
        default_factory=lambda: os.getenv("GOOGLE_OAUTH_CREDENTIALS", "gcp-oauth.keys.json")
    )
    google_calendar_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CALENDAR_ID", "primary"))
    # Command that starts the Google Calendar MCP server over stdio.
    gcal_mcp_command: str = field(
        default_factory=lambda: os.getenv("GCAL_MCP_COMMAND", "npx -y @cocal/google-calendar-mcp@2.8.1")
    )

    # Meeting-link emails via Resend (https://resend.com).
    resend_api_key: str = field(default_factory=lambda: os.getenv("RESEND_API_KEY", ""))
    email_from: str = field(default_factory=lambda: os.getenv("EMAIL_FROM", ""))
    # Or send through Gmail instead of Resend: set a Google App Password
    # (https://myaccount.google.com/apppasswords). When set, Gmail is used and
    # EMAIL_FROM must be that Gmail address.
    gmail_app_password: str = field(
        default_factory=lambda: os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
    )
    # The video-call link sent to attendees. MEETING_LINK (or Meeting_link).
    meeting_link: str = field(
        default_factory=lambda: os.getenv("MEETING_LINK") or os.getenv("Meeting_link", "")
    )

    # MongoDB: users and their voice agents. A local server or a MongoDB Atlas URI
    # (mongodb+srv://user:pass@cluster.xxxxx.mongodb.net).
    mongodb_uri: str = field(default_factory=lambda: os.getenv("MONGODB_URI", "mongodb://localhost:27017"))
    mongodb_db: str = field(default_factory=lambda: os.getenv("MONGODB_DB", "voice_agent"))
    # Signs login tokens. Set a long random value; if empty, a random one is made
    # at startup and everyone is logged out whenever the server restarts.
    jwt_secret: str = field(default_factory=lambda: os.getenv("JWT_SECRET", ""))
    jwt_expire_hours: int = field(default_factory=lambda: int(os.getenv("JWT_EXPIRE_HOURS", "168")))
    # Comma-separated emails allowed to give their agents the Google Calendar
    # tools (there is one shared calendar). Empty = only the first user registered.
    calendar_admins: list[str] = field(
        default_factory=lambda: [e.lower() for e in _list("CALENDAR_ADMINS", "")]
    )

    # Where the React app is served; Google sends users back here after sign-in.
    frontend_url: str = field(
        default_factory=lambda: os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    )
    # "Connect Google Calendar" (per user). The OAuth client must be a
    # "Web application"; by default it's read from GOOGLE_OAUTH_CREDENTIALS.
    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", ""))
    google_client_secret: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", ""))
    # Must be listed under "Authorized redirect URIs" on that client.
    # Default: FRONTEND_URL + /api/integrations/google/callback
    google_redirect_uri: str = field(default_factory=lambda: os.getenv("GOOGLE_REDIRECT_URI", ""))

    # Phone calls via Twilio. These are the server's own number, given to the
    # first admin account; every other user connects their own Twilio account
    # and number on the Integrations page.
    twilio_account_sid: str = field(default_factory=lambda: os.getenv("TWILIO_ACCOUNT_SID", "").strip())
    twilio_auth_token: str = field(default_factory=lambda: os.getenv("TWILIO_AUTH_TOKEN", "").strip())
    twilio_phone_number: str = field(default_factory=lambda: os.getenv("TWILIO_PHONE_NUMBER", "").strip())
    # Public https URL of THIS backend that Twilio can reach (e.g. an ngrok URL
    # forwarding to port 8000). Twilio calls PUBLIC_BASE_URL/api/twilio/voice.
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


settings = Settings()
