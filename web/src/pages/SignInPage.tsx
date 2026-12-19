import { useId, useState, type FormEvent, type InputHTMLAttributes, type ReactNode } from 'react'
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { isStaticMode } from '../api'
import { confirmForgotPassword, confirmSignUp, forgotPassword, resendConfirmationCode, signUp } from '../auth/cognito'
import { loadAuthConfig, signIn } from '../auth/session'
import { safeNext, useSession } from '../auth/useSession'

type Mode = 'signin' | 'signup' | 'confirm' | 'forgot' | 'reset'

const TITLES: Record<Mode, { title: string; intro: string }> = {
  signin: { title: 'Sign in', intro: 'Sign in to upload Dadi’s cooking videos and see your recipes.' },
  signup: { title: 'Create an account', intro: 'Use your email. We’ll send a code to confirm it.' },
  confirm: { title: 'Enter your code', intro: 'We emailed you a 6-digit code. It can take a minute to arrive.' },
  forgot: { title: 'Forgot your password?', intro: 'Enter your email and we’ll send a code to reset it.' },
  reset: { title: 'Choose a new password', intro: 'Enter the code from your email and a new password.' },
}

const PASSWORD_HINT = 'At least 8 characters, with upper and lower case letters and a number.'

function Field({
  label,
  hint,
  ...input
}: { label: string; hint?: string } & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
      </label>
      <input
        id={id}
        aria-describedby={hint ? `${id}-hint` : undefined}
        className="input"
        {...input}
      />
      {hint && (
        <p id={`${id}-hint`} className="mt-1 text-sm text-muted">
          {hint}
        </p>
      )}
    </div>
  )
}

function LinkButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} className="tap rounded-full px-1 font-semibold text-carrot-ink underline decoration-1 underline-offset-4">
      {children}
    </button>
  )
}

export function SignInPage() {
  const [params] = useSearchParams()
  const next = safeNext(params.get('next'))
  const navigate = useNavigate()
  const session = useSession()
  const [mode, setMode] = useState<Mode>('signin')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  if (isStaticMode) {
    return (
      <div className="mx-auto max-w-md px-4 py-12">
        <h1 className="text-[2.2rem]">Sign-in is off in the demo</h1>
        <p className="mt-2 text-ink-2">This version runs without a backend, so there are no accounts.</p>
        <Link to="/demo" className="btn btn-primary mt-6">
          See Dadi’s halwa
        </Link>
      </div>
    )
  }
  if (session && !busy) return <Navigate to={next} replace />

  const go = (m: Mode, message: string | null = null) => {
    setMode(m)
    setError(null)
    setNotice(message)
    setCode('')
  }

  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await fn()
    } catch (err) {
      const e = err as { code?: string; message?: string }
      if (e.code === 'UserNotConfirmedException') {
        setMode('confirm')
        setNotice('Your email isn’t confirmed yet. Enter the code we sent, or send a new one.')
      } else setError(e.message ?? 'Something went wrong. Please try again.')
    } finally {
      setBusy(false)
    }
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    const addr = email.trim().toLowerCase()
    void run(async () => {
      const c = await loadAuthConfig()
      if (mode === 'signin') {
        await signIn(addr, password)
        navigate(next, { replace: true })
      } else if (mode === 'signup') {
        const r = await signUp(c, addr, password)
        if (r.UserConfirmed) {
          await signIn(addr, password)
          navigate(next, { replace: true })
        } else go('confirm', `We sent a code to ${addr}.`)
      } else if (mode === 'confirm') {
        await confirmSignUp(c, addr, code.trim())
        if (password) {
          await signIn(addr, password)
          navigate(next, { replace: true })
        } else go('signin', 'Email confirmed. Sign in to continue.')
      } else if (mode === 'forgot') {
        await forgotPassword(c, addr)
        go('reset', `If an account exists for ${addr}, we sent it a code.`)
      } else {
        await confirmForgotPassword(c, addr, code.trim(), password)
        await signIn(addr, password)
        navigate(next, { replace: true })
      }
    })
  }

  const resend = () =>
    void run(async () => {
      await resendConfirmationCode(await loadAuthConfig(), email.trim().toLowerCase())
      setNotice('We sent a new code.')
    })

  const submitLabel: Record<Mode, string> = {
    signin: 'Sign in',
    signup: 'Create account',
    confirm: 'Confirm email',
    forgot: 'Send reset code',
    reset: 'Save new password',
  }
  const t = TITLES[mode]

  return (
    <div>
    <div className="enter mx-auto max-w-md px-4 py-12 sm:py-16">
      <p className="eyebrow">Your account</p>
      <h1 className="mt-3 text-[1.75rem] sm:text-[2.9rem]">{t.title}</h1>
      <p className="mt-2 text-ink-2">{t.intro}</p>

      {(mode === 'signin' || mode === 'signup') && (
        <div role="group" aria-label="Account" className="mt-6 grid grid-cols-2 gap-1 rounded-full bg-surface-2 p-1 ring-1 ring-line">
          {(['signin', 'signup'] as const).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={mode === m}
              onClick={() => go(m)}
              className={`tap rounded-full text-[0.95rem] font-semibold transition-colors duration-200 ${mode === m ? 'bg-ink text-bg' : 'text-ink-2 hover:text-ink'}`}
            >
              {m === 'signin' ? 'Sign in' : 'Create account'}
            </button>
          ))}
        </div>
      )}

      <form onSubmit={onSubmit} className="mt-6 flex flex-col gap-4">
        {notice && (
          <p role="status" className="pop-in rounded-lg border border-turmeric/40 bg-turmeric-soft p-3 text-ink">
            {notice}
          </p>
        )}
        <Field
          label="Email"
          type="email"
          autoComplete="email"
          inputMode="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          readOnly={mode === 'confirm' && Boolean(email)}
        />
        {(mode === 'confirm' || mode === 'reset') && (
          <Field
            label={mode === 'confirm' ? 'Confirmation code' : 'Reset code'}
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="[0-9]*"
            required
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
        )}
        {(mode === 'signin' || mode === 'signup' || mode === 'reset') && (
          <Field
            label={mode === 'reset' ? 'New password' : 'Password'}
            type="password"
            autoComplete={mode === 'signin' ? 'current-password' : 'new-password'}
            required
            minLength={mode === 'signin' ? undefined : 8}
            hint={mode === 'signin' ? undefined : PASSWORD_HINT}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        )}
        {error && (
          <p role="alert" className="rounded-lg border border-chili bg-chili-soft p-3 text-ink">
            {error}
          </p>
        )}
        <button type="submit" className="btn btn-primary w-full" disabled={busy}>
          {busy ? 'Please wait…' : submitLabel[mode]}
        </button>
      </form>

      <div className="mt-4 flex flex-col items-start gap-1 text-[0.95rem]">
        {mode === 'signin' && <LinkButton onClick={() => go('forgot')}>Forgot your password?</LinkButton>}
        {mode === 'confirm' && <LinkButton onClick={resend}>Send a new code</LinkButton>}
        {mode !== 'signin' && <LinkButton onClick={() => go('signin')}>Back to sign in</LinkButton>}
      </div>
    </div>
    </div>
  )
}
