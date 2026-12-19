import { isStaticMode, setAuthHandlers, setAuthToken } from '../api'
import { globalSignOut, refreshTokens, signIn as cognitoSignIn, type AuthConfig, type Tokens } from './cognito'

export interface Session extends Tokens {
  email: string
}

const STORAGE_KEY = 'andaaz.session'
/** Refresh this long before the access token expires. */
export const REFRESH_MARGIN_MS = 2 * 60 * 1000

let config: AuthConfig | null = null
let configPromise: Promise<AuthConfig> | null = null
let session: Session | null = null
let timer: ReturnType<typeof setTimeout> | undefined
let inflight: Promise<Session | null> | null = null
const listeners = new Set<() => void>()

function emit() {
  listeners.forEach((l) => l())
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function getSession(): Session | null {
  return session
}

function readStored(): Session | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const s = JSON.parse(raw) as Session
    return s.accessToken && s.refreshToken && s.email && typeof s.expiresAt === 'number' ? s : null
  } catch {
    return null
  }
}

function setSession(next: Session | null) {
  session = next
  clearTimeout(timer)
  try {
    if (next) localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
    else localStorage.removeItem(STORAGE_KEY)
  } catch {
    // storage unavailable (private mode); the session lives in memory only
  }
  setAuthToken(next?.accessToken ?? null)
  if (next) {
    const wait = Math.max(0, next.expiresAt - REFRESH_MARGIN_MS - Date.now())
    timer = setTimeout(() => void refresh(), Math.min(wait, 2 ** 31 - 1))
  }
  emit()
}

/** Loads the Cognito settings the site publishes at /config.json. */
export function loadAuthConfig(): Promise<AuthConfig> {
  if (config) return Promise.resolve(config)
  configPromise ??= fetch(`${import.meta.env.BASE_URL}config.json`, { cache: 'no-store' })
    .then(async (res) => {
      if (!res.ok) throw new Error('Sign-in is not configured for this site.')
      const c = (await res.json()) as Partial<AuthConfig>
      if (!c.region || !c.userPoolId || !c.userPoolClientId) throw new Error('Sign-in is not configured for this site.')
      config = { region: c.region, userPoolId: c.userPoolId, userPoolClientId: c.userPoolClientId }
      return config
    })
    .catch((err: unknown) => {
      configPromise = null
      throw err
    })
  return configPromise
}

/** Refreshes the tokens once (concurrent callers share the request). Signs out if the refresh token is no longer valid. */
export function refresh(): Promise<Session | null> {
  const current = session
  if (!current) return Promise.resolve(null)
  inflight ??= (async () => {
    try {
      const c = await loadAuthConfig()
      const tokens = await refreshTokens(c, current.refreshToken)
      const next = { ...tokens, email: current.email }
      setSession(next)
      return next
    } catch (err) {
      if (err instanceof Error && 'code' in err && (err as { code: string }).code === 'NotAuthorizedException') setSession(null)
      return null
    } finally {
      inflight = null
    }
  })()
  return inflight
}

/** A current access token, refreshed first if it is about to expire. */
export async function getAccessToken(): Promise<string | null> {
  if (!session) return null
  if (session.expiresAt - REFRESH_MARGIN_MS <= Date.now()) {
    const s = await refresh()
    return s?.accessToken ?? (session && session.expiresAt > Date.now() ? session.accessToken : null)
  }
  return session.accessToken
}

export async function signIn(email: string, password: string): Promise<Session> {
  const c = await loadAuthConfig()
  const tokens = await cognitoSignIn(c, email, password)
  const next = { ...tokens, email }
  setSession(next)
  return next
}

export async function signOut(): Promise<void> {
  const current = session
  setSession(null)
  if (!current) return
  try {
    await globalSignOut(await loadAuthConfig(), current.accessToken)
  } catch {
    // best effort: the local session is already gone
  }
}

/** Restores the stored session and wires tokens into the API client. No-op in static demo mode. */
export function initAuth(): void {
  if (isStaticMode) return
  setAuthHandlers({ getToken: getAccessToken, refresh: async () => (await refresh())?.accessToken ?? null })
  const stored = readStored()
  if (stored) setSession(stored)
  void loadAuthConfig().catch(() => {})
}

/** Test hook. */
export function resetAuthForTests(): void {
  clearTimeout(timer)
  config = null
  configPromise = null
  session = null
  inflight = null
  setAuthToken(null)
}
