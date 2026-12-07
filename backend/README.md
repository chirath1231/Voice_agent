# Maya – voice agent backend (FastAPI + Gemini Live)

Speech-to-speech scheduling assistant. The browser streams mic audio over WebRTC
to this FastAPI server; [Pipecat](https://github.com/pipecat-ai/pipecat) relays it
to **Gemini Live**, which listens, calls tools, and speaks back.
Meetings are stored in **Google Calendar**, reached through the
[Google Calendar MCP server](https://github.com/nspady/google-calendar-mcp)
(`@cocal/google-calendar-mcp`), which the backend starts as a child process.

```
Browser (React + @pipecat-ai/client-react)
   │  WebRTC audio + RTVI data channel        POST/PATCH /api/offer
   ▼
FastAPI ── Pipecat pipeline ── Gemini Live (server VAD, tools)
   │
   └─ app/gcal.py (MCP client) ── stdio ── google-calendar-mcp ── Google Calendar API
                ◄── GET /api/meetings, DELETE /api/meetings/{id}
```

## Run it

Needs Python 3.11+ (Pipecat 1.x) and Node.js 20+ (for the MCP server).

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env        # then put your GEMINI_API_KEY in .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## Users, agents and share links (MongoDB)

Many people can use one server. Each signs up at `http://localhost:5173/`, creates
voice agents, edits each agent's prompt, greeting, voice and language, and copies its
**share link** (`/a/<random-id>`) to send to clients. A client opening the link sees
only that agent's call page, with no sign-in.

1. Get a MongoDB: either install MongoDB Community Server locally, or create a free
   cluster at [MongoDB Atlas](https://www.mongodb.com/atlas) (Database Access → add a
   user; Network Access → add your IP; Connect → Drivers → copy the `mongodb+srv://` URI).
2. In `.env` set `MONGODB_URI` (and `JWT_SECRET` to a long random string).
3. `pip install -r requirements.txt`, start the backend; `/api/health` shows
   `"database_connected": true`. Collections and indexes are created automatically.

Each agent can be switched off (its link stops working) or given a new link (the old one
stops working). Clients' calls run on your Gemini key, so turn off links you don't need.

**Calendar tools.** Users connect their own Google Calendar on the Integrations page
(below). Calendar admins (`CALENDAR_ADMINS` in `.env`, or else the first account
registered) can also use the server's shared calendar without connecting. Other agents talk with their custom prompt but have
no tools. Each booking is tagged with the agent's id, so an agent lists and cancels
only the meetings it booked itself.

## "Connect Google Calendar" for each user (Integrations page)

Each user opens **Integrations → Connect Google Calendar**, signs in with Google and
allows calendar access. Their refresh token is saved on their user in MongoDB, and
their agents (with "Meeting booking" on) book into **their own** calendar through the
Google Calendar API, with a Google Meet link. Users who haven't connected can't turn
on meeting booking; admins fall back to the shared MCP calendar described below.

One-time setup in Google Cloud Console (same project as below):
1. **Credentials** → your OAuth client (type **Web application**) → **Authorized redirect
   URIs** → add `http://localhost:5173/api/integrations/google/callback`
   (in production: `FRONTEND_URL` + `/api/integrations/google/callback`).
2. **OAuth consent screen → Data access**: add the scopes `.../auth/calendar.events` and
   `.../auth/calendar.freebusy`.
3. While the app is in **Testing**, only Google accounts listed under **Audience → Test
   users** can connect (max 100). Publish the app (Google verification) to open it to anyone.

The client id/secret are read from `GOOGLE_OAUTH_CREDENTIALS` (or `GOOGLE_CLIENT_ID` /
`GOOGLE_CLIENT_SECRET`). Set `FRONTEND_URL` if the React app isn't on `http://localhost:5173`.

## Connect Google Calendar (one time)

1. In [Google Cloud Console](https://console.cloud.google.com), create or pick a project and
   **enable the Google Calendar API**.
2. **APIs & Services → OAuth consent screen**: choose *External*, fill in the app name and
   your email, and under **Audience → Test users** add the Google account whose calendar
   Maya should use.
3. **Credentials → Create credentials → OAuth client ID → Application type: Desktop app**.
   A Desktop app client needs **no redirect / callback URL**: the MCP server catches the
   sign-in on `localhost` by itself.
4. Download the JSON and save it as `backend/gcp-oauth.keys.json` (or set
   `GOOGLE_OAUTH_CREDENTIALS` in `.env` to its path). Keep this file private.
5. Sign in once (opens your browser):

   ```powershell
   cd backend
   $env:GOOGLE_OAUTH_CREDENTIALS = "$PWD\gcp-oauth.keys.json"
   npx -y @cocal/google-calendar-mcp@2.8.1 auth
   ```

   Tokens are saved in `%USERPROFILE%\.config\google-calendar-mcp\tokens.json`.
6. Start the backend. `GET /api/health` shows `"calendar_connected": true`.

While the consent screen is in **Testing** mode Google expires the sign-in after 7 days;
re-run step 5, or click **Publish app** on the consent screen to stop that.

Maya tags the events she books (private extended property `maya=1`), so
`/api/meetings` and `list_meetings` show only those, and cancel only touches those.
Availability checks use free/busy, so **every** event on the calendar blocks a slot.
Every booking gets a **Google Meet** link (created by Google through the MCP
`create-event` tool's `conferenceData`). When the caller confirms their email in the
chat box, the backend adds them as an attendee (`update-event`, `sendUpdates: all`), so
Google emails them the invite with the meeting time, in their own timezone, and the Meet link, and
puts it in their calendar with reminders. Cancelling sends them a cancellation.
If Gmail/Resend is configured below, a short extra email with the Meet link is sent too.

Settings in `.env`: `GOOGLE_OAUTH_CREDENTIALS`, `GOOGLE_CALENDAR_ID` (default `primary`),
`GCAL_MCP_COMMAND` (default `npx -y @cocal/google-calendar-mcp@2.8.1`).

## Connect the frontend

Your React app calls relative URLs (`/api/offer`, `/api/meetings`), so add a dev
proxy in `vite.config.ts`:

```ts
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { '/api': 'http://localhost:8000' },
  },
})
```

Then `npm run dev`, open http://localhost:5173 and tap the orb. No frontend code
changes are needed.

## What the agent can do

| Tool | What it does |
|---|---|
| `get_current_time` | Current date/time in `TIMEZONE` |
| `check_availability` | Free 30-min start times for a day within working hours |
| `book_meeting` | Books a slot; rejects past times, out-of-hours, and overlaps (and suggests alternatives) |
| `list_meetings` | Upcoming booked meetings |
| `cancel_meeting` | Deletes a Maya-booked Google Calendar event |

After `book_meeting` or `cancel_meeting`, the server sends an RTVI server
message (`meeting_booked` / `meeting_cancelled`). Your `App.tsx` already listens
for it and refreshes the list, highlighting the new meeting.

The agent replies in English or Sinhala, whichever the user speaks, and stores
`language: "en" | "si"` on each meeting.

## API

| Method | Path | Notes |
|---|---|---|
| POST | `/api/offer` | WebRTC SDP offer → answer; starts a voice session |
| PATCH | `/api/offer` | Trickle ICE candidates |
| DELETE | `/api/meetings/{id}` | 204 on success, 404 if missing/already cancelled |
| GET | `/api/health` | Health check |

## Files

- `app/main.py` – FastAPI app and routes
- `app/bot.py` – Pipecat pipeline + system prompt (edit Maya's personality here)
- `app/tools.py` – functions the model can call (docstrings become the tool schema)
- `app/gcal.py` – Google Calendar through the MCP server (list, free/busy, create, delete)
- `app/config.py` – environment settings

## Notes

- **Model/voice:** `GEMINI_LIVE_MODEL` (e.g. `gemini-3.8-live`; empty uses Pipecat's
  default); `GEMINI_VOICE` defaults to `Aoede`. Leave `GEMINI_LANGUAGE` empty so Maya
  answers in the caller's language (English or Sinhala).
- **Deploying:** WebRTC across networks needs STUN/TURN. Set `ICE_SERVERS`
  (e.g. `stun:stun.l.google.com:19302`, plus a TURN server for strict NATs), and
  configure the same servers in the client's `SmallWebRTCTransport({ iceServers })`.
- **Multiple workers:** each uvicorn worker starts its own MCP server process; the
  booking overlap check is per-process, so keep a single worker (the default).
