import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.hoisted(() => {
  vi.stubEnv('VITE_API_BASE', 'https://api.test')
})

import { listRecordings } from '../api'
import { CognitoError, confirmSignUp, signIn as cognitoSignIn, type AuthConfig } from './cognito'
import { getAccessToken, getSession, initAuth, REFRESH_MARGIN_MS, resetAuthForTests, signIn, signOut } from './session'

const config: AuthConfig = { region: 'us-east-1', userPoolId: 'us-east-1_x', userPoolClientId: 'client123' }

type Call = { url: string; target: string | null; body: Record<string, unknown> | null; auth: string | null }

function mockFetch(handler: (c: Call) => { status?: number; body: unknown }) {
  const calls: Call[] = []
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const headers = new Headers(init?.headers)
    const call: Call = {
      url: String(input),
      target: headers.get('X-Amz-Target'),
      body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null,
      auth: headers.get('Authorization'),
    }
    calls.push(call)
    const r = handler(call)
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200 })
  })
  vi.stubGlobal('fetch', fn)
  return calls
}

const tokens = (access: string, expiresIn = 3600, refresh: string | undefined = 'refresh-1') => ({
  AuthenticationResult: { AccessToken: access, IdToken: 'id', RefreshToken: refresh, ExpiresIn: expiresIn },
})

function cognitoAndConfig(extra: (c: Call) => { status?: number; body: unknown } | null) {
  return mockFetch((c) => {
    if (c.url.endsWith('config.json')) return { body: { apiBase: '/api', ...config } }
    return extra(c) ?? { status: 400, body: { __type: 'UnexpectedCall' } }
  })
}

beforeEach(() => {
  localStorage.clear()
  resetAuthForTests()
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('cognito client', () => {
  it('calls InitiateAuth with USER_PASSWORD_AUTH and the JSON 1.1 protocol', async () => {
    const calls = mockFetch(() => ({ body: tokens('access-1') }))
    const before = Date.now()
    const t = await cognitoSignIn(config, 'dadi@example.com', 'Secret123')
    expect(calls[0].url).toBe('https://cognito-idp.us-east-1.amazonaws.com/')
    expect(calls[0].target).toBe('AWSCognitoIdentityProviderService.InitiateAuth')
    expect(calls[0].body).toEqual({
      AuthFlow: 'USER_PASSWORD_AUTH',
      ClientId: 'client123',
      AuthParameters: { USERNAME: 'dadi@example.com', PASSWORD: 'Secret123' },
    })
    expect(t.accessToken).toBe('access-1')
    expect(t.refreshToken).toBe('refresh-1')
    expect(t.expiresAt).toBeGreaterThanOrEqual(before + 3600_000)
  })

  it('maps Cognito errors to clear messages', async () => {
    mockFetch(() => ({ status: 400, body: { __type: 'CodeMismatchException', message: 'Invalid verification code provided' } }))
    const err = await confirmSignUp(config, 'a@b.c', '000000').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(CognitoError)
    expect((err as CognitoError).code).toBe('CodeMismatchException')
    expect((err as CognitoError).message).toMatch(/code isn’t right/)

    mockFetch(() => ({
      status: 400,
      body: { __type: 'InvalidPasswordException', message: 'Password did not conform with policy: Password must have uppercase characters' },
    }))
    const pw = await cognitoSignIn(config, 'a@b.c', 'x').catch((e: unknown) => e as Error)
    expect((pw as Error).message).toBe('That password doesn’t meet the rules. Password must have uppercase characters.')
  })
})

describe('session', () => {
  it('stores the session and refreshes shortly before expiry, keeping the refresh token', async () => {
    let n = 0
    const calls = cognitoAndConfig((c) => {
      if (c.body?.AuthFlow === 'USER_PASSWORD_AUTH') return { body: tokens('access-1', 60) }
      if (c.body?.AuthFlow === 'REFRESH_TOKEN_AUTH') return { body: tokens(`access-r${++n}`, 3600, undefined) }
      return null
    })
    await signIn('dadi@example.com', 'Secret123')
    expect(JSON.parse(localStorage.getItem('andaaz.session')!).email).toBe('dadi@example.com')
    // 60 s left is inside the refresh margin, so the next token request refreshes first.
    expect(60_000).toBeLessThan(REFRESH_MARGIN_MS)
    expect(await getAccessToken()).toBe('access-r1')
    const refreshCall = calls.find((c) => c.body?.AuthFlow === 'REFRESH_TOKEN_AUTH')!
    expect(refreshCall.body!.AuthParameters).toEqual({ REFRESH_TOKEN: 'refresh-1' })
    expect(getSession()!.refreshToken).toBe('refresh-1')
  })

  it('refreshes and retries once when the API answers 401', async () => {
    localStorage.setItem(
      'andaaz.session',
      JSON.stringify({ email: 'd@e.f', accessToken: 'stale', idToken: null, refreshToken: 'r', expiresAt: Date.now() + 3600_000 }),
    )
    const calls = cognitoAndConfig((c) => {
      if (c.body?.AuthFlow === 'REFRESH_TOKEN_AUTH') return { body: tokens('fresh', 3600, undefined) }
      if (c.url === 'https://api.test/api/recordings') return c.auth === 'Bearer fresh' ? { body: [] } : { status: 401, body: { message: 'Unauthorized' } }
      return null
    })
    initAuth()
    await expect(listRecordings()).resolves.toEqual([])
    const apiCalls = calls.filter((c) => c.url.startsWith('https://api.test'))
    expect(apiCalls.map((c) => c.auth)).toEqual(['Bearer stale', 'Bearer fresh'])
  })

  it('signs out locally and calls GlobalSignOut best-effort', async () => {
    const calls = cognitoAndConfig((c) => {
      if (c.body?.AuthFlow === 'USER_PASSWORD_AUTH') return { body: tokens('access-1') }
      if (c.target?.endsWith('GlobalSignOut')) return { status: 500, body: {} }
      return null
    })
    await signIn('d@e.f', 'Secret123')
    await signOut()
    expect(getSession()).toBeNull()
    expect(localStorage.getItem('andaaz.session')).toBeNull()
    expect(calls.some((c) => c.target?.endsWith('GlobalSignOut') && c.body?.AccessToken === 'access-1')).toBe(true)
  })
})
