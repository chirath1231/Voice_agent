import { useCallback, useEffect, useState } from 'react'
import {
  listAgents,
  whatsappDisable,
  whatsappEnable,
  whatsappPickAgent,
  whatsappStatus,
  whatsappSync,
  type Agent,
  type WhatsAppStatus,
} from './api'

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** "WhatsApp": customers message the Twilio number on WhatsApp and an agent chats back. */
export default function WhatsAppCard() {
  const [status, setStatus] = useState<WhatsAppStatus | null>(null)
  const [agents, setAgents] = useState<Agent[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [agentId, setAgentId] = useState('')

  const load = useCallback(async () => {
    try {
      const [s, a] = await Promise.all([whatsappStatus(), listAgents()])
      setStatus(s)
      setAgents(a)
    } catch (e) {
      setError(message(e))
    }
  }, [])

  useEffect(() => {
    void load()
    // The Twilio card can connect or disconnect the number: refresh when the tab regains focus.
    const onFocus = () => void load()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [load])

  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await fn()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const enable = () =>
    run(async () => {
      const s = await whatsappEnable({ agent_id: agentId || null })
      setStatus(s)
      if (!s.webhook_error) setNotice(`WhatsApp is on. Messages to ${s.number} are now answered by your agent.`)
    })

  const pickAgent = (id: string) => run(async () => setStatus(await whatsappPickAgent(id || null)))

  const sync = () =>
    run(async () => {
      setStatus(await whatsappSync())
      setNotice('The WhatsApp sender points at this server.')
    })

  const disable = () => {
    if (!window.confirm('Turn off WhatsApp? Your agent will stop replying to WhatsApp messages.')) return
    void run(async () => {
      await whatsappDisable()
      await load()
    })
  }

  const copy = (text: string) => {
    void navigator.clipboard.writeText(text)
    setNotice('Webhook URL copied.')
  }

  const answering = status?.agent_id ? agents.find((a) => a.id === status.agent_id) : agents.find((a) => a.active)

  return (
    <article className="card integration">
      <div className="integration-head">
        <WhatsAppLogo />
        <div className="item-text">
          <strong>WhatsApp</strong>
          <small className="muted">
            {status?.enabled
              ? `${status.number} · same number as calls`
              : 'Let clients chat with your agent on WhatsApp'}
          </small>
        </div>
        {status && (
          <span className={`badge ${status.enabled ? 'on' : ''}`}>
            <span className={`dot ${status.enabled && !status.webhook_error ? 'on' : ''}`} />
            {status.enabled ? (status.webhook_error ? 'Needs setup' : 'On') : 'Off'}
          </span>
        )}
      </div>

      {notice && <p className="notice ok">{notice}</p>}
      {error && <p className="error">{error}</p>}

      {!status ? (
        <p className="muted">Loading…</p>
      ) : !status.twilio_connected ? (
        <p className="muted">Connect a Twilio phone number above first. WhatsApp uses the same Twilio account.</p>
      ) : status.enabled ? (
        <>
          {status.webhook_error && (
            <div className="notice bad">
              <p>{status.webhook_error}</p>
              {status.webhook_url && (
                <p>
                  Webhook URL (POST): <code>{status.webhook_url}</code>{' '}
                  <button onClick={() => copy(status.webhook_url!)}>Copy</button>
                </p>
              )}
            </div>
          )}
          {!status.webhook_error && status.webhook_url && (
            <p className="hint">
              WhatsApp Sender webhook (POST): <code>{status.webhook_url}</code>{' '}
              <button onClick={() => copy(status.webhook_url!)}>Copy</button>
            </p>
          )}
          <label>
            Agent that replies on WhatsApp
            <select value={status.agent_id ?? ''} onChange={(e) => pickAgent(e.target.value)} disabled={busy}>
              <option value="">Newest active agent{answering && !status.agent_id ? ` (${answering.name})` : ''}</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                  {a.active ? '' : ' (paused)'}
                </option>
              ))}
            </select>
          </label>
          {!answering && <p className="hint">You have no active agent yet: messages won't get a reply.</p>}
          <div className="synced">
            <h3>WhatsApp calls</h3>
            {status.calls_error ? (
              <p className="notice bad">Couldn't set up WhatsApp calls: {status.calls_error}</p>
            ) : status.calls_app_name ? (
              <p className="hint">
                Calls to {status.number} on WhatsApp are answered by the same voice agent as phone calls. To turn
                them on, in Twilio Console open Messaging → Senders → WhatsApp senders → {status.number} → Voice
                Endpoint Configuration, choose the TwiML app <strong>{status.calls_app_name}</strong> and Save
                (once). WhatsApp calling must also be allowed for your business in Meta.
              </p>
            ) : (
              <p className="hint">Press Re-link to set up WhatsApp calls.</p>
            )}
          </div>
          <p className="hint">
            Message {status.number} on WhatsApp to try it.{' '}
            Chats are remembered for 24 hours after the last message.
          </p>
          <div className="card-actions">
            <button onClick={sync} disabled={busy || !status.public_url_ok}>Re-link</button>
            <button className="danger" onClick={disable} disabled={busy}>Turn off</button>
          </div>
        </>
      ) : (
        <div className="editor">
          <p className="muted">
            WhatsApp uses your call number {status.twilio_number}. It must be a registered WhatsApp sender in
            Twilio (Console → Messaging → Senders → WhatsApp senders). Turning WhatsApp on points that sender's
            webhook at this server.
          </p>
          <label>
            Agent that replies on WhatsApp
            <select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
              <option value="">Newest active agent</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </select>
          </label>
          <div className="card-actions">
            <button className="primary" onClick={enable} disabled={busy || !status.public_url_ok}>
              {busy ? 'Turning on…' : 'Turn on WhatsApp'}
            </button>
          </div>
        </div>
      )}
    </article>
  )
}

function WhatsAppLogo() {
  return (
    <svg className="int-logo" viewBox="0 0 48 48" aria-hidden="true">
      <circle cx="24" cy="24" r="22" fill="#25D366" />
      <path
        fill="#fff"
        d="M24 11c-7.2 0-13 5.8-13 13 0 2.3.6 4.5 1.7 6.4L11 37l6.8-1.7c1.9 1 4 1.6 6.2 1.6 7.2 0 13-5.8 13-13s-5.8-12.9-13-12.9zm0 23.6c-2 0-3.9-.5-5.5-1.5l-.4-.2-4 1 1.1-3.9-.3-.4c-1.1-1.7-1.6-3.6-1.6-5.6 0-5.9 4.8-10.7 10.7-10.7S34.7 18 34.7 24 29.9 34.6 24 34.6zm5.9-8c-.3-.2-1.9-.9-2.2-1-.3-.1-.5-.2-.7.2-.2.3-.8 1-1 1.2-.2.2-.4.2-.7.1-.3-.2-1.4-.5-2.6-1.6-1-.9-1.6-1.9-1.8-2.2-.2-.3 0-.5.1-.7l.5-.6c.2-.2.2-.3.3-.5.1-.2.1-.4 0-.6l-1-2.4c-.3-.6-.5-.5-.7-.5h-.6c-.2 0-.6.1-.9.4-.3.3-1.2 1.1-1.2 2.8s1.2 3.2 1.4 3.4c.2.2 2.4 3.6 5.7 5 .8.3 1.4.5 1.9.7.8.3 1.5.2 2.1.1.6-.1 1.9-.8 2.2-1.5.3-.7.3-1.4.2-1.5-.1-.2-.3-.3-.6-.4z"
      />
    </svg>
  )
}
