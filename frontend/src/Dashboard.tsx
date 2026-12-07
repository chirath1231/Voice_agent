import { useCallback, useEffect, useState } from 'react'
import {
  ApiError,
  agentMeta,
  createAgent,
  deleteAgent,
  getToken,
  listAgents,
  login,
  me,
  newAgentLink,
  register,
  setToken,
  shareUrl,
  updateAgent,
  type Agent,
  type AgentInput,
  type AgentMeta,
  type User,
} from './api'
import App from './App'
import Integrations from './Integrations'
import './Dashboard.css'

const LANGUAGE_NAMES: Record<string, string> = {
  '': 'Follow the caller (auto)',
  'en-US': 'English (US)',
  'en-GB': 'English (UK)',
  'en-IN': 'English (India)',
  'si-LK': 'Sinhala',
  'ta-IN': 'Tamil',
  'hi-IN': 'Hindi',
}

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** Owner area: sign in, create and customise agents, copy their share links. */
export default function Dashboard() {
  const [user, setUser] = useState<User | null>(null)
  const [checking, setChecking] = useState(!!getToken())

  useEffect(() => {
    if (!getToken()) return
    me()
      .then(setUser)
      .catch(() => setToken(null))
      .finally(() => setChecking(false))
  }, [])

  if (checking) return <main className="dash"><p className="muted">Loading…</p></main>
  if (!user) return <AuthForm onSignedIn={setUser} />
  return (
    <AgentsHome
      user={user}
      onSignOut={() => {
        setToken(null)
        setUser(null)
      }}
    />
  )
}

// ---------- sign in / sign up ----------

function AuthForm({ onSignedIn }: { onSignedIn: (u: User) => void }) {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      onSignedIn(mode === 'login' ? await login(email, password) : await register(email, password, name))
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="dash auth">
      <form className="card" onSubmit={submit}>
        <h1>Voice Agents</h1>
        <p className="muted">
          {mode === 'login' ? 'Sign in to manage your voice agents.' : 'Create an account to build your own voice agent.'}
        </p>
        {mode === 'register' && (
          <label>
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" />
          </label>
        )}
        <label>
          Email
          <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
        </label>
        <label>
          Password
          <input
            type="password"
            required
            minLength={mode === 'register' ? 8 : undefined}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
          />
        </label>
        {error && <p className="error">{error}</p>}
        <button className="primary" disabled={busy}>
          {busy ? 'Please wait…' : mode === 'login' ? 'Sign in' : 'Create account'}
        </button>
        <button
          type="button"
          className="link"
          onClick={() => {
            setMode(mode === 'login' ? 'register' : 'login')
            setError(null)
          }}
        >
          {mode === 'login' ? "No account? Sign up" : 'Have an account? Sign in'}
        </button>
      </form>
    </main>
  )
}

// ---------- dashboard: "Voice Agent" (/) and "Customize" (/customize) ----------

type Tab = 'voice' | 'customize' | 'integrations'
const TAB_PATHS: Record<Tab, string> = { voice: '/', customize: '/customize', integrations: '/integrations' }
const tabFromPath = (path: string): Tab =>
  path.startsWith('/customize') ? 'customize' : path.startsWith('/integrations') ? 'integrations' : 'voice'
const SELECTED_KEY = 'va_selected_agent'

/** Current tab from the URL, kept in step with back/forward. */
function useTab() {
  const [tab, setTab] = useState<Tab>(() => tabFromPath(window.location.pathname))
  useEffect(() => {
    const onPop = () => setTab(tabFromPath(window.location.pathname))
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])
  const go = useCallback((t: Tab) => {
    if (window.location.pathname !== TAB_PATHS[t]) window.history.pushState(null, '', TAB_PATHS[t])
    setTab(t)
  }, [])
  return [tab, go] as const
}

function AgentsHome({ user, onSignOut }: { user: User; onSignOut: () => void }) {
  const [agents, setAgents] = useState<Agent[] | null>(null)
  const [meta, setMeta] = useState<AgentMeta | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(() => localStorage.getItem(SELECTED_KEY))
  const [error, setError] = useState<string | null>(null)
  const [tab, go] = useTab()

  const load = useCallback(() => {
    Promise.all([listAgents(), agentMeta()])
      .then(([list, m]) => {
        setAgents(list)
        setMeta(m)
      })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) onSignOut()
        else setError(message(e))
      })
  }, [onSignOut])
  useEffect(load, [load])

  const select = (id: string | null) => {
    setSelectedId(id)
    if (id) localStorage.setItem(SELECTED_KEY, id)
    else localStorage.removeItem(SELECTED_KEY)
  }
  // Fall back to the first agent if the remembered one is gone.
  const agent = agents?.find((a) => a.id === selectedId) ?? agents?.[0] ?? null

  const replace = (a: Agent) => setAgents((list) => list?.map((x) => (x.id === a.id ? a : x)) ?? [a])

  // The name dialog: naming a new agent, or renaming the selected one.
  const [naming, setNaming] = useState<'create' | 'rename' | null>(null)
  const create = () => setNaming('create')

  const submitName = async (name: string) => {
    if (naming === 'rename' && agent) {
      replace(await updateAgent(agent.id, { name }))
    } else {
      const a = await createAgent({ name })
      setAgents((list) => [a, ...(list ?? [])])
      select(a.id)
      go('customize')
    }
    setNaming(null)
  }

  const remove = async (a: Agent) => {
    if (!window.confirm(`Delete "${a.name}"? Its link will stop working.`)) return
    try {
      await deleteAgent(a.id)
      setAgents((list) => (list ?? []).filter((x) => x.id !== a.id))
      select(null)
    } catch (e) {
      setError(message(e))
    }
  }

  return (
    <div className="shell">
      <nav className="sidebar">
        <div className="brand">Voice Agents</div>

        <button className={`nav ${tab === 'voice' ? 'active' : ''}`} onClick={() => go('voice')}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 15a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-2.08A7 7 0 0 0 19 12h-2Z" />
          </svg>
          Voice Agent
        </button>
        <button className={`nav ${tab === 'customize' ? 'active' : ''}`} onClick={() => go('customize')}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 17v4h4L18 10l-4-4L3 17Zm17.7-9.3a1 1 0 0 0 0-1.4l-3-3a1 1 0 0 0-1.4 0L14.6 5 19 9.4l1.7-1.7Z" />
          </svg>
          Customize
        </button>
        <button className={`nav ${tab === 'integrations' ? 'active' : ''}`} onClick={() => go('integrations')}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M19 4h-1V2h-2v2H8V2H6v2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2Zm0 16H5V10h14v10ZM7 12h5v5H7v-5Z" />
          </svg>
          Integrations
        </button>

        <div className="picker">
          <label>
            Agent
            <select
              value={agent?.id ?? ''}
              onChange={(e) => select(e.target.value)}
              disabled={!agents?.length}
            >
              {!agents?.length && <option value="">No agents yet</option>}
              {agents?.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                  {a.active ? '' : ' (off)'}
                </option>
              ))}
            </select>
          </label>
          <div className="picker-actions">
            <button onClick={create} disabled={!agents}>+ New agent</button>
            <button onClick={() => setNaming('rename')} disabled={!agent}>Rename</button>
          </div>
        </div>

        <div className="account">
          <span className="muted">{user.name || user.email}</span>
          <button className="ghost" onClick={onSignOut}>Sign out</button>
        </div>
      </nav>

      {naming && (
        <NameDialog
          title={naming === 'create' ? 'Name your new agent' : `Rename ${agent?.name ?? 'agent'}`}
          initial={naming === 'rename' ? (agent?.name ?? '') : ''}
          submitLabel={naming === 'create' ? 'Create agent' : 'Save name'}
          onSubmit={submitName}
          onCancel={() => setNaming(null)}
        />
      )}

      <main className="dash content">
        {error && <p className="error">{error}</p>}
        {!agents && !error && <p className="muted">Loading…</p>}

        {tab === 'integrations' && <Integrations onChanged={load} />}

        {tab !== 'integrations' && agents && !agent && (
          <div className="card empty">
            <h2>Create your first voice agent</h2>
            <p className="muted">You'll get a public link to share with your clients.</p>
            <button className="primary" onClick={create}>+ New agent</button>
          </div>
        )}

        {agent && tab === 'voice' && <VoicePage key={agent.id} agent={agent} onCustomize={() => go('customize')} />}

        {agent && tab === 'customize' && meta && (
          <section className="page">
            <h2>Customize {agent.name}</h2>
            <AgentEditor key={`${agent.id}-${agent.name}`} agent={agent} meta={meta} onSaved={replace} onDelete={remove} />
          </section>
        )}
      </main>
    </div>
  )
}

/** Small modal asking for an agent name (create and rename). */
function NameDialog({
  title,
  initial,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  title: string
  initial: string
  submitLabel: string
  onSubmit: (name: string) => Promise<void>
  onCancel: () => void
}) {
  const [name, setName] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onCancel()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onCancel])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = name.trim()
    if (!trimmed) return
    setBusy(true)
    setError(null)
    try {
      await onSubmit(trimmed)
    } catch (err) {
      setError(message(err))
      setBusy(false)
    }
  }

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onCancel()}>
      <form className="dash card modal" onSubmit={submit} role="dialog" aria-modal="true" aria-label={title}>
        <h2>{title}</h2>
        <label>
          Agent name
          <input
            autoFocus
            required
            maxLength={60}
            value={name}
            onChange={(e) => setName(e.target.value)}
            onFocus={(e) => e.target.select()}
            placeholder="e.g. Smile Dental Receptionist"
          />
        </label>
        <p className="hint">Clients see this name on the agent's call page, and the agent introduces itself with it.</p>
        {error && <p className="error">{error}</p>}
        <div className="actions">
          <button type="button" onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={busy || !name.trim() || name.trim() === initial}>
            {busy ? 'Saving…' : submitLabel}
          </button>
        </div>
      </form>
    </div>
  )
}

/** Talk to the agent right in the dashboard, plus its public link. */
function VoicePage({ agent, onCustomize }: { agent: Agent; onCustomize: () => void }) {
  const [copied, setCopied] = useState(false)
  const url = shareUrl(agent.slug)
  const copy = async () => {
    await navigator.clipboard.writeText(url)
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }
  return (
    <section className="page">
      <div className="card share">
        <label>
          Public link {agent.active ? '— send this to your clients' : <em>(turned off in Customize)</em>}
        </label>
        <div className="row">
          <input readOnly value={url} onFocus={(e) => e.target.select()} />
          <button onClick={copy}>{copied ? 'Copied ✓' : 'Copy'}</button>
          <a className="button" href={url} target="_blank" rel="noreferrer">Open</a>
        </div>
      </div>
      {agent.active ? (
        // key: restart the call page when the link or settings change
        <div className="card stage">
          <App key={`${agent.slug}-${agent.updated_at}`} slug={agent.slug} embedded />
        </div>
      ) : (
        <div className="card empty">
          <p className="muted">This agent's link is off, so it can't take calls.</p>
          <button className="primary" onClick={onCustomize}>Turn it on in Customize</button>
        </div>
      )}
    </section>
  )
}

function AgentEditor({
  agent,
  meta,
  onSaved,
  onDelete,
}: {
  agent: Agent
  meta: AgentMeta
  onSaved: (a: Agent) => void
  onDelete: (a: Agent) => void
}) {
  const [form, setForm] = useState<Required<AgentInput>>({
    name: agent.name,
    tagline: agent.tagline,
    instructions: agent.instructions,
    greeting: agent.greeting,
    voice: agent.voice,
    language: agent.language,
    calendar_enabled: agent.calendar_enabled,
    active: agent.active,
  })
  const [status, setStatus] = useState<'idle' | 'saving' | 'saved'>('idle')
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  const set = <K extends keyof AgentInput>(key: K, value: Required<AgentInput>[K]) => {
    setForm((f) => ({ ...f, [key]: value }))
    setStatus('idle')
  }
  const dirty = (Object.keys(form) as (keyof AgentInput)[]).some((k) => form[k] !== agent[k])

  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    setStatus('saving')
    setError(null)
    try {
      onSaved(await updateAgent(agent.id, form))
      setStatus('saved')
    } catch (err) {
      setError(message(err))
      setStatus('idle')
    }
  }

  const url = shareUrl(agent.slug)
  const copy = async () => {
    await navigator.clipboard.writeText(url)
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }
  const regenerate = async () => {
    if (!window.confirm('Make a new link? The current link will stop working for anyone who has it.')) return
    try {
      onSaved(await newAgentLink(agent.id))
    } catch (err) {
      setError(message(err))
    }
  }

  return (
    <form className="card editor" onSubmit={save}>
      <div className="share">
        <label>Share link {!agent.active && <em className="muted">(turned off)</em>}</label>
        <div className="row">
          <input readOnly value={url} onFocus={(e) => e.target.select()} />
          <button type="button" onClick={copy}>{copied ? 'Copied ✓' : 'Copy'}</button>
          <a className="button" href={url} target="_blank" rel="noreferrer">Open</a>
        </div>
        <button type="button" className="link" onClick={regenerate}>Make a new link</button>
      </div>

      <div className="grid2">
        <label>
          Agent name
          <input required maxLength={60} value={form.name} onChange={(e) => set('name', e.target.value)} />
        </label>
        <label>
          Tagline (shown under the name)
          <input maxLength={120} value={form.tagline} onChange={(e) => set('tagline', e.target.value)} />
        </label>
      </div>

      <label>
        Prompt — who the agent is and how it should behave
        <textarea
          rows={10}
          maxLength={8000}
          value={form.instructions}
          onChange={(e) => set('instructions', e.target.value)}
          placeholder="You are a friendly receptionist for…"
        />
        <span className="hint">
          The current date and time and the voice-call style rules are added automatically.{' '}
          <button type="button" className="link" onClick={() => set('instructions', meta.defaults.instructions)}>
            Reset to default
          </button>
        </span>
      </label>

      <label>
        Greeting (optional) — the first thing the agent says
        <input
          maxLength={300}
          value={form.greeting}
          onChange={(e) => set('greeting', e.target.value)}
          placeholder={`Hi, I'm ${form.name || 'your assistant'}. How can I help?`}
        />
      </label>

      <div className="grid2">
        <label>
          Voice
          <select value={form.voice} onChange={(e) => set('voice', e.target.value)}>
            {meta.voices.map((v) => <option key={v}>{v}</option>)}
          </select>
        </label>
        <label>
          Language
          <select value={form.language} onChange={(e) => set('language', e.target.value)}>
            {meta.languages.map((l) => (
              <option key={l} value={l}>{LANGUAGE_NAMES[l] ?? l}</option>
            ))}
          </select>
        </label>
      </div>

      <label className="check">
        <input type="checkbox" checked={form.active} onChange={(e) => set('active', e.target.checked)} />
        Link is on (clients can call this agent)
      </label>
      <label className={`check ${meta.can_use_calendar ? '' : 'disabled'}`}>
        <input
          type="checkbox"
          checked={form.calendar_enabled}
          disabled={!meta.can_use_calendar}
          onChange={(e) => set('calendar_enabled', e.target.checked)}
        />
        Meeting booking (Google Calendar tools)
        {!meta.can_use_calendar && (
          <span className="hint">
            {' '}— <a href="/integrations">connect your Google Calendar</a> first
          </span>
        )}
      </label>

      {error && <p className="error">{error}</p>}
      <div className="actions">
        <button type="button" className="danger" onClick={() => onDelete(agent)}>Delete agent</button>
        <button className="primary" disabled={!dirty || status === 'saving'}>
          {status === 'saving' ? 'Saving…' : status === 'saved' && !dirty ? 'Saved ✓' : 'Save changes'}
        </button>
      </div>
    </form>
  )
}
