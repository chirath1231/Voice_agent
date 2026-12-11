export type Language = 'en' | 'si'

// ---------- helpers ----------

const TOKEN_KEY = 'va_token'

export const getToken = () => localStorage.getItem(TOKEN_KEY)
export const setToken = (t: string | null) =>
  t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY)

export class ApiError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body) headers.set('Content-Type', 'application/json')
  const token = getToken()
  if (auth && token) headers.set('Authorization', `Bearer ${token}`)
  const res = await fetch(path, { ...init, headers })
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    let detail = body?.detail
    // FastAPI validation errors come as a list.
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join('; ')
    if (res.status === 401 && auth) setToken(null)
    throw new ApiError(detail || `Request failed (${res.status})`, res.status)
  }
  return (res.status === 204 ? undefined : await res.json()) as T
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
})

// ---------- accounts ----------

export type User = { id: string; email: string; name: string; is_admin: boolean }
type AuthResult = { token: string; user: User }

export async function register(email: string, password: string, name: string) {
  const r = await request<AuthResult>('/api/auth/register', json('POST', { email, password, name }), false)
  setToken(r.token)
  return r.user
}

export async function login(email: string, password: string) {
  const r = await request<AuthResult>('/api/auth/login', json('POST', { email, password }), false)
  setToken(r.token)
  return r.user
}

export const me = () => request<User>('/api/auth/me')

// ---------- agents ----------

export type Agent = {
  id: string
  slug: string
  name: string
  tagline: string
  instructions: string
  greeting: string
  voice: string
  language: string
  calendar_enabled: boolean
  active: boolean
  created_at: string
  updated_at: string
}

export type AgentInput = Partial<
  Pick<Agent, 'name' | 'tagline' | 'instructions' | 'greeting' | 'voice' | 'language' | 'calendar_enabled' | 'active'>
>

export type AgentMeta = {
  voices: string[]
  languages: string[]
  defaults: { name: string; tagline: string; instructions: string }
  can_use_calendar: boolean
}

export const agentMeta = () => request<AgentMeta>('/api/agents/meta')
export const listAgents = () => request<Agent[]>('/api/agents')
export const createAgent = (data: AgentInput) => request<Agent>('/api/agents', json('POST', data))
export const updateAgent = (id: string, data: AgentInput) =>
  request<Agent>(`/api/agents/${id}`, json('PATCH', data))
export const deleteAgent = (id: string) => request<void>(`/api/agents/${id}`, json('DELETE'))
export const newAgentLink = (id: string) => request<Agent>(`/api/agents/${id}/new-link`, json('POST'))

export const shareUrl = (slug: string) => `${window.location.origin}/a/${slug}`

// ---------- integrations ----------

export type GoogleStatus = {
  available: boolean
  connected: boolean
  email: string | null
  connected_at: string | null
  redirect_uri: string
  shared_calendar: boolean
}

export type Meeting = {
  id: string
  title: string
  attendee_name: string
  attendee_email: string | null
  start_at: string
  end_at: string
  link: string | null
  meet_link: string | null
}

export const integrations = () => request<{ google: GoogleStatus }>('/api/integrations')
export const googleEvents = () => request<Meeting[]>('/api/integrations/google/events')
export const googleDisconnect = () => request<void>('/api/integrations/google', json('DELETE'))

/** Sends the browser to Google's sign-in; Google returns to /integrations. */
export async function connectGoogle(): Promise<void> {
  const { url } = await request<{ url: string }>('/api/integrations/google/start', json('POST'))
  window.location.href = url
}

// ---------- phone calls (Twilio) ----------

export type TwilioStatus = {
  connected: boolean
  server_number: boolean
  phone_number: string | null
  account_sid: string | null
  agent_id: string | null
  webhook_error: string | null
  public_url_ok: boolean
  webhook_url: string | null
  connected_at: string | null
}

export type TwilioNumber = { sid: string; phone_number: string; friendly_name: string; voice_url: string }

export const twilioStatus = () => request<TwilioStatus>('/api/integrations/twilio')
export const twilioNumbers = (account_sid: string, auth_token: string) =>
  request<TwilioNumber[]>('/api/integrations/twilio/numbers', json('POST', { account_sid, auth_token }))
export const twilioConnect = (data: {
  account_sid: string
  auth_token: string
  phone_number: string
  agent_id: string | null
}) => request<TwilioStatus>('/api/integrations/twilio', json('POST', data))
export const twilioPickAgent = (agent_id: string | null) =>
  request<TwilioStatus>('/api/integrations/twilio', json('PATCH', { agent_id }))
export const twilioSync = () => request<TwilioStatus>('/api/integrations/twilio/sync', json('POST'))
export const twilioDisconnect = () => request<void>('/api/integrations/twilio', json('DELETE'))

// ---------- WhatsApp (through the Twilio account) ----------

export type WhatsAppStatus = {
  twilio_connected: boolean
  twilio_number: string | null
  enabled: boolean
  number: string | null
  agent_id: string | null
  webhook_error: string | null
  public_url_ok: boolean
  webhook_url: string | null
  calls_app_name: string | null
  calls_app_sid: string | null
  calls_error: string | null
  connected_at: string | null
}

export const whatsappStatus = () => request<WhatsAppStatus>('/api/integrations/whatsapp')
export const whatsappEnable = (data: { agent_id: string | null }) =>
  request<WhatsAppStatus>('/api/integrations/whatsapp', json('POST', data))
export const whatsappPickAgent = (agent_id: string | null) =>
  request<WhatsAppStatus>('/api/integrations/whatsapp', json('PATCH', { agent_id }))
export const whatsappSync = () => request<WhatsAppStatus>('/api/integrations/whatsapp/sync', json('POST'))
export const whatsappDisable = () => request<void>('/api/integrations/whatsapp', json('DELETE'))

// ---------- public call page ----------

export type PublicAgent = { name: string; tagline: string; calendar_enabled: boolean }

export const publicAgent = (slug: string) =>
  request<PublicAgent>(`/api/public/agents/${encodeURIComponent(slug)}`, {}, false)

export async function sendMeetingLink(meetingId: string, email: string, agentSlug: string): Promise<void> {
  await request(
    `/api/meetings/${encodeURIComponent(meetingId)}/send-link?agent=${encodeURIComponent(agentSlug)}`,
    json('POST', { email }),
    false,
  )
}
