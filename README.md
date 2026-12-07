# Voice Meeting Scheduler (Pipecat + FastAPI + React)

A voice agent that books, lists and cancels meetings in **English** or **Sinhala (සිංහල)**.

```
Browser mic ──WebRTC──► FastAPI + Pipecat
                          Silero VAD → Azure STT (en-US / si-LK)
                          → Claude (tools: check_availability, book_meeting,
                                    list_upcoming_meetings, cancel_meeting → SQLite)
                          → Azure TTS (en-US / si-LK voice)
Browser speaker ◄─WebRTC─┘   + RTVI events → live transcript & meetings list
```

## Setup

You need two keys: an **Anthropic API key** and an **Azure AI Speech** key and region
(Azure Portal → create a "Speech service" resource; the free F0 tier works for testing).

### Backend (Python 3.10+)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # then fill in ANTHROPIC_API_KEY, AZURE_SPEECH_KEY, AZURE_SPEECH_REGION
uvicorn app.main:app --reload --port 8000
```

Check `http://localhost:8000/api/health`. It shows `"ok": true` when the keys are set.

### Frontend

```powershell
cd frontend
npm install
npm run dev                 # http://localhost:5173 (proxies /api → :8000)
```

Pick a language, click **Start call**, allow the microphone, and say something like *"I'd like to book a meeting tomorrow at 10 am."*

## Configuration (`backend/.env`)

| Variable | Default | Notes |
|---|---|---|
| `LLM_MODEL` | `claude-opus-5-5` | Any Claude model id |
| `LLM_EFFORT` | `low` | `low` gives the fastest voice replies. Raise it if the agent makes scheduling mistakes |
| `VOICE_EN` / `VOICE_SI` | `en-US-AvaMultilingualNeural` / `si-LK-ThiliniNeural` | The other Sinhala voice is `si-LK-SameeraNeural` |
| `BUSINESS_TIMEZONE`, `BUSINESS_START`, `BUSINESS_END`, `BUSINESS_DAYS` | Colombo, 09:00–17:00, Mon–Fri | Slots are 30 minutes apart; meetings last 15–120 minutes |

## Layout

```
backend/app/
  main.py        FastAPI: WebRTC signalling (/api/offer), meetings REST API
  bot.py         Pipecat pipeline (per call, per language)
  tools.py       LLM tool schemas + handlers (pushes RTVI events to the UI)
  scheduling.py  Availability / conflict / business-hours logic
  prompts.py     System prompts (English and Sinhala)
  db.py          SQLite storage
frontend/src/
  main.tsx       PipecatClient + SmallWebRTCTransport provider
  App.tsx        Language picker, call controls, transcript, meetings list
```

## Notes on Sinhala

- Azure is used because it does both speech-to-text and text-to-speech for `si-LK`. Deepgram, Cartesia and ElevenLabs don't support Sinhala well or at all.
- Sinhala speech-to-text is less accurate than English, especially for names, email addresses and mixed Sinhala-English ("Singlish") speech. The prompt asks the agent to confirm details before booking, and email is optional.
- The agent replies in Sinhala script so the Sinhala voice reads it correctly. Tool arguments always use ISO dates and times.

## Next steps

- Replace SQLite in `db.py` with Google Calendar or Microsoft Graph (the scheduling functions stay the same).
- Send email confirmations after `book_meeting`.
- For deployment, add a TURN server (`SmallWebRTCRequestHandler(ice_servers=...)` and `iceServers` on the client).
