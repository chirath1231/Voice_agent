import { useCallback, useEffect, useState } from 'react'
import {
  connectGoogle,
  googleDisconnect,
  googleEvents,
  integrations,
  type GoogleStatus,
  type Meeting,
} from './api'
import TwilioCard from './TwilioCard'
import WhatsAppCard from './WhatsAppCard'

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    hour: 'numeric',
    minute: '2-digit',
  })

/** "Connect Google Calendar": sign in with Google, then show what's synced. */
export default function Integrations({ onChanged }: { onChanged: () => void }) {
  const [google, setGoogle] = useState<GoogleStatus | null>(null)
  const [meetings, setMeetings] = useState<Meeting[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Result Google's sign-in sent back (?google=connected|error&detail=...).
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(() => {
    const q = new URLSearchParams(window.location.search)
    const status = q.get('google')
    if (!status) return null
    return status === 'connected'
      ? { ok: true, text: 'Google Calendar connected. Your agents can now book into it.' }
      : { ok: false, text: q.get('detail') || 'Google sign-in failed.' }
  })

  const load = useCallback(async () => {
    try {
      const { google: g } = await integrations()
      setGoogle(g)
      setMeetings(g.connected || g.shared_calendar ? await googleEvents().catch(() => []) : null)
    } catch (e) {
      setError(message(e))
    }
  }, [])

  useEffect(() => {
    // Drop ?google=... from the address bar once read.
    if (window.location.search) window.history.replaceState(null, '', window.location.pathname)
    void load()
  }, [load])

  const connect = async () => {
    setBusy(true)
    setError(null)
    try {
      await connectGoogle() // leaves the page for Google's sign-in
    } catch (e) {
      setError(message(e))
      setBusy(false)
    }
  }

  const disconnect = async () => {
    if (!window.confirm('Disconnect Google Calendar? Your agents will stop booking meetings into it.')) return
    setBusy(true)
    try {
      await googleDisconnect()
      setNotice(null)
      await load()
      onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="page">
      <div>
        <h2>Integrations</h2>
        <p className="muted">Connect your calendar so your agents can book meetings, and a phone number so clients can call or WhatsApp them.</p>
      </div>

      {notice && <p className={`notice ${notice.ok ? 'ok' : 'bad'}`}>{notice.text}</p>}
      {error && <p className="error">{error}</p>}

      <article className="card integration">
        <div className="integration-head">
          <GoogleCalendarLogo />
          <div className="item-text">
            <strong>Google Calendar</strong>
            <small className="muted">
              {google?.connected
                ? `Connected as ${google.email ?? 'your Google account'}`
                : 'Book meetings with Google Meet links straight into your calendar'}
            </small>
          </div>
          {google && (
            <span className={`badge ${google.connected ? 'on' : ''}`}>
              <span className={`dot ${google.connected ? 'on' : ''}`} />
              {google.connected ? 'Connected' : 'Not connected'}
            </span>
          )}
        </div>

        {!google ? (
          <p className="muted">Loading…</p>
        ) : !google.available ? (
          <p className="muted">
            Google sign-in isn't set up on the server yet. The server admin needs to add a Google OAuth
            client (see the backend README).
          </p>
        ) : google.connected ? (
          <div className="card-actions">
            <a className="button" href="https://calendar.google.com" target="_blank" rel="noreferrer">
              Open Google Calendar
            </a>
            <button onClick={connect} disabled={busy}>Reconnect</button>
            <button className="danger" onClick={disconnect} disabled={busy}>Disconnect</button>
          </div>
        ) : (
          <>
            {google.shared_calendar && (
              <p className="muted">
                You're using the server's shared calendar. Connect your own to book into your Google account instead.
              </p>
            )}
            <button className="google-btn" onClick={connect} disabled={busy}>
              <GoogleG />
              {busy ? 'Opening Google…' : 'Connect Google Calendar'}
            </button>
            <p className="hint">
              You'll sign in with Google and allow access to your calendar. Then turn on “Meeting booking” for an
              agent in Customize.
            </p>
          </>
        )}

        {meetings && (
          <div className="synced">
            <h3>Upcoming meetings booked by your agents</h3>
            {meetings.length === 0 ? (
              <p className="muted">None yet. Meetings your agents book will show up here and in your calendar.</p>
            ) : (
              <ul>
                {meetings.map((m) => (
                  <li key={m.id}>
                    <span className="when">{when(m.start_at)}</span>
                    <span className="what">
                      {m.title}
                      {m.attendee_name && <small className="muted"> · {m.attendee_name}</small>}
                    </span>
                    {m.link && (
                      <a href={m.link} target="_blank" rel="noreferrer">Open</a>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </article>

      <TwilioCard />
      <WhatsAppCard />
    </section>
  )
}

function GoogleCalendarLogo() {
  return (
    <svg className="int-logo" viewBox="0 0 48 48" aria-hidden="true">
      <rect x="6" y="6" width="36" height="36" rx="6" fill="#fff" />
      <rect x="6" y="6" width="36" height="10" rx="6" fill="#4285F4" />
      <rect x="6" y="12" width="36" height="4" fill="#4285F4" />
      <text x="24" y="36" textAnchor="middle" fontSize="16" fontWeight="700" fill="#4285F4" fontFamily="Arial, sans-serif">
        31
      </text>
    </svg>
  )
}

function GoogleG() {
  return (
    <svg viewBox="0 0 48 48" width="18" height="18" aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9 3.5l6.7-6.7C35.6 2.4 30.2 0 24 0 14.6 0 6.6 5.4 2.7 13.3l7.8 6C12.4 13.7 17.7 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.1 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.4c-.5 2.9-2.2 5.3-4.6 6.9l7.5 5.8c4.4-4 6.8-10 6.8-17.2z" />
      <path fill="#FBBC05" d="M10.5 28.7c-.5-1.4-.8-3-.8-4.7s.3-3.2.8-4.7l-7.8-6C1 16.6 0 20.2 0 24s1 7.4 2.7 10.7l7.8-6z" />
      <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.5-5.8c-2.1 1.4-4.8 2.3-8.4 2.3-6.3 0-11.6-4.2-13.5-9.9l-7.8 6C6.6 42.6 14.6 48 24 48z" />
    </svg>
  )
}
