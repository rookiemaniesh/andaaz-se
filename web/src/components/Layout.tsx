import { Link, NavLink, Outlet, ScrollRestoration, useNavigate } from 'react-router-dom'
import { isStaticMode } from '../api'
import { signOut } from '../auth/session'
import { useSession } from '../auth/useSession'
import { Logo } from './Logo'

const navClass = ({ isActive }: { isActive: boolean }) =>
  `tap inline-flex items-center rounded-lg border-2 px-3 text-[0.95rem] font-bold transition-colors duration-100 ${
    isActive ? 'border-edge bg-yolk text-ink' : 'border-transparent text-ink-2 hover:text-ink hover:border-edge'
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
      <header className="relative z-40 border-b-2 border-edge bg-bg sm:sticky sm:top-0">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between gap-2 px-4 sm:px-6">
          <Link to="/" className="group -ml-1 inline-flex items-center rounded-md px-1" aria-label="Andaaz Se home">
            <Logo />
          </Link>
          <nav aria-label="Main" className="flex items-center gap-1 text-[0.9rem]">
            <NavLink to="/demo" className={navClass}>
              Try a recipe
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
      <footer className="border-t-2 border-edge bg-tomato text-edge">
        <div className="mx-auto max-w-6xl px-4 pt-10 pb-6 sm:px-6">
          <p className="text-[clamp(2.6rem,9vw,6.5rem)] leading-[0.85] font-extrabold tracking-tight [font-variation-settings:'wdth'_75]">
            Cook with andaaz,
            <br />
            <span className="voice font-normal">not measuring cups.</span>
          </p>
          <div className="mt-8 flex flex-col gap-3 border-t-2 border-edge pt-4 text-sm font-semibold sm:flex-row sm:items-center sm:justify-between">
            <p>© {new Date().getFullYear()} Andaaz Se{isStaticMode ? ' · Demo mode: sample recording, no uploads.' : ''}</p>
            <nav aria-label="Footer" className="flex gap-5">
              <Link to="/demo" className="underline-offset-4 hover:underline">
                Sample recipe
              </Link>
              <Link to="/upload" className="underline-offset-4 hover:underline">
                Upload
              </Link>
            </nav>
          </div>
        </div>
      </footer>
    </div>
  )
}
