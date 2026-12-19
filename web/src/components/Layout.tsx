import { Link, NavLink, Outlet, ScrollRestoration, useNavigate } from 'react-router-dom'
import { isStaticMode } from '../api'
import { signOut } from '../auth/session'
import { useSession } from '../auth/useSession'
import { Logo } from './Logo'

const navClass = ({ isActive }: { isActive: boolean }) =>
  `tap inline-flex items-center rounded-md px-3 text-[0.875rem] font-medium transition-colors duration-100 ${
    isActive ? 'text-ink' : 'text-muted hover:text-ink'
  }`

function Account() {
  const session = useSession()
  const navigate = useNavigate()
  if (isStaticMode) return null
  if (!session) {
    return (
      <NavLink to="/signin" className={navClass}>
        Sign in
      </NavLink>
    )
  }
  return (
    <span className="flex min-w-0 items-center gap-1">
      <span className="hidden max-w-[14rem] truncate text-sm text-muted sm:block" title={session.email}>
        <span className="sr-only">Signed in as </span>
        {session.email}
      </span>
      <button
        type="button"
        onClick={() => {
          void signOut()
          navigate('/')
        }}
        className="tap shrink-0 rounded-md px-3 text-sm font-medium text-muted transition-colors duration-100 hover:text-ink"
      >
        Sign out
      </button>
    </span>
  )
}

export function Layout() {
  return (
    <div className="flex min-h-dvh flex-col">
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-ink px-4 py-2 text-bg focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>
      <header className="relative z-40 border-b border-line bg-bg sm:sticky sm:top-0">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between gap-2 px-4 sm:px-6">
          <Link to="/" className="-ml-1 inline-flex items-center rounded-md px-1" aria-label="Andaaz Se home">
            <Logo />
          </Link>
          <nav aria-label="Main" className="flex items-center text-[0.9rem]">
            <NavLink to="/demo" className={navClass}>
              Demo
            </NavLink>
            <NavLink to="/upload" className={navClass}>
              Upload
            </NavLink>
            <Account />
          </nav>
        </div>
      </header>
      <ScrollRestoration />
      <main id="main" className="flex-1">
        <Outlet />
      </main>
      <footer className="border-t border-line">
        <div className="mx-auto flex max-w-6xl flex-col gap-3 px-4 py-6 text-sm text-muted sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <p>© {new Date().getFullYear()} Andaaz Se{isStaticMode ? ' · Demo mode: sample recording, no uploads.' : ''}</p>
          <nav aria-label="Footer" className="flex gap-5">
            <Link to="/demo" className="transition-colors duration-100 hover:text-ink">
              Sample recipe
            </Link>
            <Link to="/upload" className="transition-colors duration-100 hover:text-ink">
              Upload
            </Link>
          </nav>
        </div>
      </footer>
    </div>
  )
}
