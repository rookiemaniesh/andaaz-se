// Minimal Cognito User Pools client over fetch (no SDK). App client has no secret.

export interface AuthConfig {
  region: string
  userPoolId: string
  userPoolClientId: string
}

export interface Tokens {
  accessToken: string
  idToken: string | null
  refreshToken: string
  /** Epoch ms when the access token expires. */
  expiresAt: number
}

const FRIENDLY: Record<string, string> = {
  InvalidPasswordException: 'That password doesn’t meet the rules.',
  UsernameExistsException: 'An account with this email already exists. Sign in instead.',
  CodeMismatchException: 'That code isn’t right. Check the email and try again.',
  ExpiredCodeException: 'That code has expired. Send a new one.',
  NotAuthorizedException: 'Incorrect email or password.',
  UserNotFoundException: 'Incorrect email or password.',
  UserNotConfirmedException: 'Please confirm your email first. Enter the code we sent you.',
  LimitExceededException: 'Too many attempts. Wait a few minutes and try again.',
  TooManyRequestsException: 'Too many attempts. Wait a few minutes and try again.',
  TooManyFailedAttemptsException: 'Too many attempts. Wait a few minutes and try again.',
  CodeDeliveryFailureException: 'We couldn’t send the code. Check the email address.',
  InvalidParameterException: 'Please check what you entered.',
}

export class CognitoError extends Error {
  readonly code: string
  constructor(code: string, message: string) {
    super(message)
    this.name = 'CognitoError'
    this.code = code
  }
}

/** Turns a Cognito error type and message into something a person can act on. */
export function friendlyError(code: string, raw: string): string {
  if (code === 'InvalidPasswordException') {
    const detail = raw.replace(/^Password did not conform with policy:\s*/i, '').trim()
    return detail && detail !== raw ? `${FRIENDLY[code]} ${detail}.` : `${FRIENDLY[code]} Use at least 8 characters with upper and lower case letters and a number.`
  }
  if (code === 'NotAuthorizedException' && /refresh token|access token/i.test(raw)) return 'Your session has ended. Please sign in again.'
  if (code === 'InvalidParameterException' && /password/i.test(raw)) return FRIENDLY.InvalidPasswordException
  return FRIENDLY[code] ?? (raw || 'Something went wrong. Please try again.')
}

export async function cognitoCall<T>(config: Pick<AuthConfig, 'region'>, op: string, body: unknown): Promise<T> {
  let res: Response
  try {
    res = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-amz-json-1.1',
        'X-Amz-Target': `AWSCognitoIdentityProviderService.${op}`,
      },
      body: JSON.stringify(body),
    })
  } catch {
    throw new CognitoError('NetworkError', 'Can’t reach the sign-in service. Check your connection.')
  }
  const data = (await res.json().catch(() => ({}))) as Record<string, unknown>
  if (!res.ok) {
    const type = String(data.__type ?? data.code ?? 'UnknownError').split('#').pop() ?? 'UnknownError'
    const raw = String(data.message ?? data.Message ?? '')
    throw new CognitoError(type, friendlyError(type, raw))
  }
  return data as T
}

interface AuthResult {
  AuthenticationResult?: { AccessToken: string; IdToken?: string; RefreshToken?: string; ExpiresIn: number }
  ChallengeName?: string
}

function toTokens(r: AuthResult, previousRefresh?: string, now = Date.now()): Tokens {
  const a = r.AuthenticationResult
  if (!a) throw new CognitoError(r.ChallengeName ?? 'ChallengeRequired', 'This account needs an extra sign-in step that isn’t supported here.')
  const refreshToken = a.RefreshToken ?? previousRefresh
  if (!refreshToken) throw new CognitoError('MissingRefreshToken', 'Sign-in failed. Please try again.')
  return { accessToken: a.AccessToken, idToken: a.IdToken ?? null, refreshToken, expiresAt: now + a.ExpiresIn * 1000 }
}

export function signUp(c: AuthConfig, email: string, password: string) {
  return cognitoCall<{ UserConfirmed: boolean }>(c, 'SignUp', {
    ClientId: c.userPoolClientId,
    Username: email,
    Password: password,
    UserAttributes: [{ Name: 'email', Value: email }],
  })
}

export function confirmSignUp(c: AuthConfig, email: string, code: string) {
  return cognitoCall<object>(c, 'ConfirmSignUp', { ClientId: c.userPoolClientId, Username: email, ConfirmationCode: code })
}

export function resendConfirmationCode(c: AuthConfig, email: string) {
  return cognitoCall<object>(c, 'ResendConfirmationCode', { ClientId: c.userPoolClientId, Username: email })
}

export async function signIn(c: AuthConfig, email: string, password: string): Promise<Tokens> {
  const r = await cognitoCall<AuthResult>(c, 'InitiateAuth', {
    AuthFlow: 'USER_PASSWORD_AUTH',
    ClientId: c.userPoolClientId,
    AuthParameters: { USERNAME: email, PASSWORD: password },
  })
  return toTokens(r)
}

export async function refreshTokens(c: AuthConfig, refreshToken: string): Promise<Tokens> {
  const r = await cognitoCall<AuthResult>(c, 'InitiateAuth', {
    AuthFlow: 'REFRESH_TOKEN_AUTH',
    ClientId: c.userPoolClientId,
    AuthParameters: { REFRESH_TOKEN: refreshToken },
  })
  return toTokens(r, refreshToken)
}

export function forgotPassword(c: AuthConfig, email: string) {
  return cognitoCall<object>(c, 'ForgotPassword', { ClientId: c.userPoolClientId, Username: email })
}

export function confirmForgotPassword(c: AuthConfig, email: string, code: string, password: string) {
  return cognitoCall<object>(c, 'ConfirmForgotPassword', {
    ClientId: c.userPoolClientId,
    Username: email,
    ConfirmationCode: code,
    Password: password,
  })
}

export function globalSignOut(c: AuthConfig, accessToken: string) {
  return cognitoCall<object>(c, 'GlobalSignOut', { AccessToken: accessToken })
}
