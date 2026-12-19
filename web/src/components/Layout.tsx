import { Link, NavLink, Outlet, ScrollRestoration, useNavigate } from 'react-router-dom'
import { isStaticMode } from '../api'
import { signOut } from '../auth/session'
import { useSession } from '../auth/useSession'
import { Logo } from './Logo'

const navClass = ({ isActive }: { isActive: boolean }) =>
  `tap inline-flex items-center rounded-full px-3 font-semibold ${
    isActive ? 'bg-ink text-bg' : 'text-ink-2 hover:bg-surface-2'
  }`

function Account({ compact }: { compact?: boolean }) {
  const session = useSession()
  const navigate = useNavigate()
  if (isStaticMode) return null
  if (!session) {
    return compact ? null : (
      <NavLink to="/signin" className={navClass}>
        Sign in
      </NavLink>
    )
  }
  return (
    <span className={`flex min-w-0 items-center gap-1 ${compact ? 'w-full justify-between' : ''}`}>
      <span className="min-w-0 truncate text-sm text-ink-2" title={session.email}>
        <span className="sr-only">Signed in as </span>
        {session.email}
      </span>
      <button
        type="button"
        onClick={() => {
          void signOut()
          navigate('/')
        }}
        className="tap shrink-0 rounded-full px-3 text-sm font-semibold text-ink-2 hover:bg-surface-2"
      >
        Sign out
      </button>
    </span>
  )
}

export function Layout() {
  const session = useSession()
  return (
    <div className="flex min-h-dvh flex-col">
      <a
        href="#main"
        className="sr-only z-50 rounded-full bg-ink px-4 py-2 text-bg focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>
      <header className="border-b border-line bg-bg">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-2 px-4 py-2">
          <Link to="/" className="tap -ml-1 inline-flex items-center rounded-xl px-1" aria-label="Andaaz Se home">
            <Logo />
          </Link>
          <nav aria-label="Main" className="flex items-center gap-1 text-[0.95rem]">
            <NavLink to="/demo" className={navClass}>
              Demo
            </NavLink>
            <NavLink to="/upload" className={navClass}>
              Upload
            </NavLink>
            <span className={session ? 'hidden max-w-[16rem] sm:flex' : 'flex'}>
              <Account />
            </span>
          </nav>
        </div>
        {session && !isStaticMode && (
          <div className="border-t border-line px-4 sm:hidden">
            <Account compact />
          </div>
        )}
      </header>
      <ScrollRestoration />
      <main id="main" className="flex-1">
        <Outlet />
      </main>
      <footer className="border-t border-line bg-surface-2">
        <div className="mx-auto flex max-w-6xl flex-col gap-2 px-4 py-6 text-sm text-muted sm:flex-row sm:items-center sm:justify-between">
          <p>Every number links to what Dadi said or did. If the video can’t prove it, we say so.</p>
          <p>{isStaticMode ? 'Demo mode: sample recording, no uploads.' : 'Andaaz Se'}</p>
        </div>
      </footer>
    </div>
  )
}
