import { useCallback, useEffect, useRef, useState } from 'react'
import { RTVIEvent } from '@pipecat-ai/client-js'
import {
  usePipecatClient,
  usePipecatClientTransportState,
  useRTVIClientEvent,
  VoiceVisualizer,
} from '@pipecat-ai/client-react'
import { publicAgent, sendMeetingLink, type PublicAgent } from './api'
import { Orb, type Mode } from './Orb'
import './App.css'

type Line = { id: number; who: 'user' | 'bot'; text: string }
type EmailBox = {
  meetingId: string
  email: string
  status: 'editing' | 'sending' | 'sent' | 'error'
  error?: string
}

let nextId = 0

/** The call page a client opens from a shared link: /a/<slug>. */
export default function App({ slug, embedded = false }: { slug: string; embedded?: boolean }) {
  const client = usePipecatClient()
  // The agent this link belongs to (name and tagline for the header).
  const [agent, setAgent] = useState<PublicAgent | null>(null)
  const [agentError, setAgentError] = useState<string | null>(null)
  const state = usePipecatClientTransportState()
  const [lines, setLines] = useState<Line[]>([])
  const [error, setError] = useState<string | null>(null)
  const [speaker, setSpeaker] = useState<'user' | 'bot' | null>(null)
  // The conversation panel stays hidden until the user types a message.
  const [chatting, setChatting] = useState(false)
  // Editable email box the agent shows after booking, to send the meeting link.
  const [emailBox, setEmailBox] = useState<EmailBox | null>(null)
  const logRef = useRef<HTMLDivElement>(null)

  const inCall = !['disconnected', 'error', 'initialized'].includes(state)
  const mode: Mode = !inCall
    ? 'idle'
    : state !== 'ready'
      ? 'connecting'
      : (speaker ?? 'listening')

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: 'smooth' })
  }, [lines, emailBox?.status])

  useEffect(() => {
    if (!inCall) setSpeaker(null)
  }, [inCall])

  // Hang up when this page goes away (e.g. switching tabs in the dashboard).
  useEffect(
    () => () => {
      if (client?.connected) client.disconnect().catch(() => {})
    },
    [client],
  )

  useEffect(() => {
    publicAgent(slug)
      .then((a) => {
        setAgent(a)
        if (!embedded) document.title = a.name
      })
      .catch((e) => setAgentError(e instanceof Error ? e.message : String(e)))
  }, [slug, embedded])

  const append = (who: Line['who'], text: string) =>
    setLines((prev) => {
      const last = prev[prev.length - 1]
      if (last && last.who === 'bot' && who === 'bot') {
        return [...prev.slice(0, -1), { ...last, text: `${last.text} ${text}` }]
      }
      return [...prev, { id: nextId++, who, text }]
    })

  useRTVIClientEvent(RTVIEvent.UserStartedSpeaking, useCallback(() => setSpeaker('user'), []))
  useRTVIClientEvent(RTVIEvent.UserStoppedSpeaking, useCallback(() => setSpeaker(null), []))
  useRTVIClientEvent(RTVIEvent.BotStartedSpeaking, useCallback(() => setSpeaker('bot'), []))
  useRTVIClientEvent(RTVIEvent.BotStoppedSpeaking, useCallback(() => setSpeaker(null), []))

  useRTVIClientEvent(
    RTVIEvent.UserTranscript,
    useCallback((d) => d.final && append('user', d.text), []),
  )
  useRTVIClientEvent(
    RTVIEvent.BotOutput,
    useCallback((d) => {
      if (d.output_type !== 'word' && d.text?.trim()) append('bot', d.text.trim())
    }, []),
  )
  useRTVIClientEvent(
    RTVIEvent.ServerMessage,
    useCallback(
      (data: { type?: string }) => {
        if (data?.type === 'email_request') {
          const req = data as { meeting_id?: string; email?: string }
          if (!req.meeting_id) return
          setEmailBox({ meetingId: req.meeting_id, email: req.email ?? '', status: 'editing' })
        }
      },
      [],
    ),
  )

  const connect = async () => {
    if (!client) return false
    setError(null)
    setLines([])
    setChatting(false)
    setEmailBox(null)
    try {
      await client.connect({
        webrtcRequestParams: { endpoint: `/api/offer?agent=${encodeURIComponent(slug)}` },
      })
      return true
    } catch (e) {
      setError(`Could not connect: ${e}`)
      return false
    }
  }

  const toggleCall = async () => {
    if (!client) return
    if (inCall) return client.disconnect()
    await connect()
  }

  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)

  const confirmEmail = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!emailBox || emailBox.status === 'sending') return
    const email = emailBox.email.trim()
    setEmailBox({ ...emailBox, email, status: 'sending', error: undefined })
    try {
      await sendMeetingLink(emailBox.meetingId, email, slug)
      setEmailBox({ ...emailBox, email, status: 'sent' })
      // Let the agent know so it can confirm out loud (not shown in the chat).
      if (inCall) {
        await client?.sendText(
          `(System note: the user confirmed their email as ${email} and the meeting link has been emailed to it. Confirm this briefly.)`,
          { run_immediately: true, audio_response: true },
        )
      }
    } catch (err) {
      setEmailBox({ ...emailBox, email, status: 'error', error: String(err instanceof Error ? err.message : err) })
    }
  }

  const sendMessage = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = draft.trim()
    if (!text || !client || sending) return
    setSending(true)
    try {
      // Typing a message also starts the call if it isn't running yet.
      if (!inCall && !(await connect())) return
      setChatting(true)
      append('user', text)
      setDraft('')
      await client.sendText(text, { run_immediately: true, audio_response: true })
    } catch (err) {
      setError(`Could not send message: ${err}`)
    } finally {
      setSending(false)
    }
  }

  if (agentError) {
    return (
      <main className="app">
        <header>
          <h1>Link unavailable</h1>
          <p className="muted">{agentError}</p>
        </header>
      </main>
    )
  }

  return (
    <main className={`app ${inCall ? 'live' : ''} ${embedded ? 'embedded' : ''}`}>
      <div className="aurora" aria-hidden="true">
        <span /><span /><span />
      </div>

      <header>
        <h1>{agent?.name ?? '\u00a0'}</h1>
        <p className="muted">{agent?.tagline || '\u00a0'}</p>
      </header>

      <Orb mode={mode} onClick={agent ? toggleCall : () => {}} />

      <div className={`bars ${inCall ? 'show' : ''}`}>
        {inCall && (
          <VoiceVisualizer
            participantType={mode === 'bot' ? 'bot' : 'local'}
            barColor={mode === 'bot' ? '#a78bfa' : '#34d399'}
            barCount={24}
            barWidth={4}
            barGap={4}
            barMaxHeight={36}
            barOrigin="center"
          />
        )}
      </div>

      {inCall && (
        <button className="end" onClick={toggleCall}>End call</button>
      )}

      {(chatting || emailBox) && (
        <section className={`panel ${chatting ? 'log' : ''}`} ref={logRef}>
          {/* The conversation only shows once the user has typed; otherwise just the email box. */}
          {chatting && lines.map((l) => (
            <p key={l.id} className={`bubble ${l.who}`}>{l.text}</p>
          ))}
          {emailBox && (
            <form className="email-box" onSubmit={confirmEmail}>
              <label htmlFor="email-box-input">
                {emailBox.status === 'sent'
                  ? 'Meeting link sent to'
                  : 'Is this your email? Fix it if needed, then press OK.'}
              </label>
              <div className="email-row">
                <input
                  id="email-box-input"
                  type="email"
                  required
                  autoFocus
                  value={emailBox.email}
                  placeholder="you@example.com"
                  readOnly={emailBox.status === 'sent'}
                  disabled={emailBox.status === 'sending'}
                  onChange={(e) => setEmailBox({ ...emailBox, email: e.target.value, status: 'editing' })}
                />
                {emailBox.status === 'sent' ? (
                  <span className="email-sent" aria-label="Sent">✓</span>
                ) : (
                  <button type="submit" disabled={!emailBox.email.trim() || emailBox.status === 'sending'}>
                    {emailBox.status === 'sending' ? 'Sending…' : 'OK'}
                  </button>
                )}
              </div>
              {emailBox.status === 'error' && <p className="error">{emailBox.error}</p>}
            </form>
          )}
          {chatting && mode === 'bot' && lines.at(-1)?.who !== 'bot' && (
            <p className="bubble bot typing"><i /><i /><i /></p>
          )}
        </section>
      )}

      <form className="composer" onSubmit={sendMessage}>
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={inCall ? 'Type a message…' : 'Type a message to start…'}
          aria-label="Message"
          disabled={sending || mode === 'connecting'}
        />
        <button type="submit" disabled={!draft.trim() || sending} aria-label="Send">
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
            <path d="M3 11.5 20 4l-7.5 17-2.2-7.3L3 11.5Z" fill="currentColor" />
          </svg>
        </button>
      </form>
      {error && <p className="error">{error}</p>}

    </main>
  )
}
