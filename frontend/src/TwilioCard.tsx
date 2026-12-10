import { useCallback, useEffect, useState } from 'react'
import {
  listAgents,
  twilioConnect,
  twilioDisconnect,
  twilioNumbers,
  twilioPickAgent,
  twilioStatus,
  twilioSync,
  type Agent,
  type TwilioNumber,
  type TwilioStatus,
} from './api'

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** "Phone number (Twilio)": callers dial the number and talk to one of your agents. */
export default function TwilioCard() {
  const [status, setStatus] = useState<TwilioStatus | null>(null)
  const [agents, setAgents] = useState<Agent[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Connect form
  const [editing, setEditing] = useState(false)
  const [sid, setSid] = useState('')
  const [token, setToken] = useState('')
  const [numbers, setNumbers] = useState<TwilioNumber[] | null>(null)
  const [number, setNumber] = useState('')
  const [agentId, setAgentId] = useState('')

  const load = useCallback(async () => {
    try {
      const [s, a] = await Promise.all([twilioStatus(), listAgents()])
      setStatus(s)
      setAgents(a)
    } catch (e) {
      setError(message(e))
    }
  }, [])

  useEffect(() => {
    void load()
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

  const findNumbers = () =>
    run(async () => {
      const found = await twilioNumbers(sid.trim(), token.trim())
      setNumbers(found)
      setNumber(found[0]?.phone_number ?? '')
      if (!found.length) setError('This Twilio account has no phone numbers. Buy one in the Twilio Console first.')
    })

  const connect = () =>
    run(async () => {
      const s = await twilioConnect({
        account_sid: sid.trim(),
        auth_token: token.trim(),
        phone_number: number,
        agent_id: agentId || null,
      })
      setStatus(s)
      setEditing(false)
      setToken('')
      setNumbers(null)
      setNotice(`Connected. Calls to ${s.phone_number} are now answered by your agent.`)
    })

  const pickAgent = (id: string) =>
    run(async () => {
      setStatus(await twilioPickAgent(id || null))
    })

  const sync = () =>
    run(async () => {
      setStatus(await twilioSync())
      setNotice('The number points at this server again.')
    })

  const disconnect = () => {
    if (!window.confirm('Disconnect this phone number? Callers will hear that the number is not in service.')) return
    void run(async () => {
      await twilioDisconnect()
      await load()
    })
  }

  const answering = status?.agent_id
    ? agents.find((a) => a.id === status.agent_id)
    : agents.find((a) => a.active)

  return (
    <article className="card integration">
      <div className="integration-head">
        <PhoneLogo />
        <div className="item-text">
          <strong>Phone number (Twilio)</strong>
          <small className="muted">
            {status?.connected
              ? `${status.phone_number}${status.server_number ? " · the server's number" : ''}`
              : 'Let clients call your voice agent on a real phone number'}
          </small>
        </div>
        {status && (
          <span className={`badge ${status.connected ? 'on' : ''}`}>
            <span className={`dot ${status.connected ? 'on' : ''}`} />
            {status.connected ? 'Connected' : 'Not connected'}
          </span>
        )}
      </div>

      {notice && <p className="notice ok">{notice}</p>}
      {error && <p className="error">{error}</p>}

      {status && !status.public_url_ok && (
        <p className="notice bad">
          The server has no public address yet, so Twilio can't reach it. The server admin needs to set
          PUBLIC_BASE_URL (for example an ngrok https URL for port 8000) and restart the backend.
        </p>
      )}

      {!status ? (
        <p className="muted">Loading…</p>
      ) : status.connected && !editing ? (
        <>
          {status.webhook_error && (
            <p className="notice bad">
              Couldn't point the number at this server: {status.webhook_error}
            </p>
          )}
          <label>
            Agent that answers calls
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
          {!answering && <p className="hint">You have no active agent yet: callers will hear a "not available" message.</p>}
          <p className="hint">
            Call {status.phone_number} to try it.
            {status.server_number &&
              ' On a Twilio free trial, callers hear a short trial message first and must press a key.'}
          </p>
          <div className="card-actions">
            <button onClick={sync} disabled={busy || !status.public_url_ok}>Re-link number</button>
            <button onClick={() => setEditing(true)} disabled={busy}>Use another number</button>
            <button className="danger" onClick={disconnect} disabled={busy}>Disconnect</button>
          </div>
        </>
      ) : (
        <div className="editor">
          <p className="muted">
            Connect your own Twilio account. Find the Account SID and Auth Token on the Twilio Console home page.
          </p>
          <label>
            Account SID
            <input value={sid} onChange={(e) => setSid(e.target.value)} placeholder="AC…" autoComplete="off" />
          </label>
          <label>
            Auth Token
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              autoComplete="off"
            />
          </label>
          {!numbers ? (
            <div className="card-actions">
              <button className="primary" onClick={findNumbers} disabled={busy || !sid || !token}>
                {busy ? 'Checking…' : 'Find my numbers'}
              </button>
              {editing && <button onClick={() => setEditing(false)} disabled={busy}>Cancel</button>}
            </div>
          ) : (
            <>
              <label>
                Phone number
                <select value={number} onChange={(e) => setNumber(e.target.value)}>
                  {numbers.map((n) => (
                    <option key={n.sid} value={n.phone_number}>
                      {n.friendly_name === n.phone_number ? n.phone_number : `${n.phone_number} · ${n.friendly_name}`}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Agent that answers calls
                <select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
                  <option value="">Newest active agent</option>
                  {agents.map((a) => (
                    <option key={a.id} value={a.id}>{a.name}</option>
                  ))}
                </select>
              </label>
              <p className="hint">
                Connecting sets the number's “A call comes in” webhook in Twilio to this server.
              </p>
              <div className="card-actions">
                <button
                  className="primary"
                  onClick={connect}
                  disabled={busy || !number || !status.public_url_ok}
                >
                  {busy ? 'Connecting…' : 'Connect number'}
                </button>
                <button onClick={() => setNumbers(null)} disabled={busy}>Back</button>
              </div>
            </>
          )}
        </div>
      )}
    </article>
  )
}

function PhoneLogo() {
  return (
    <svg className="int-logo" viewBox="0 0 48 48" aria-hidden="true">
      <circle cx="24" cy="24" r="22" fill="#F22F46" />
      <path
        fill="#fff"
        d="M17.6 13.5c.6-.6 1.6-.6 2.2 0l3 3c.6.6.6 1.6 0 2.2l-1.7 1.7c1.2 2.5 3.1 4.4 5.6 5.6l1.7-1.7c.6-.6 1.6-.6 2.2 0l3 3c.6.6.6 1.6 0 2.2l-1.8 1.8c-1 1-2.6 1.4-4 .9-6.1-2.1-10.9-6.9-13-13-.5-1.4-.1-3 .9-4z"
      />
    </svg>
  )
}
