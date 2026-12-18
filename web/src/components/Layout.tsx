import { Link, NavLink, Outlet, ScrollRestoration } from 'react-router-dom'
import { isStaticMode } from '../api'
import { Logo } from './Logo'

const navClass = ({ isActive }: { isActive: boolean }) =>
  `tap inline-flex items-center rounded-full px-3 font-semibold ${
    isActive ? 'bg-ink text-bg' : 'text-ink-2 hover:bg-surface-2'
  }`

export function Layout() {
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
          </nav>
        </div>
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
