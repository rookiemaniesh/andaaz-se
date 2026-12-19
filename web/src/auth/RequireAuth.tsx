import type { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { isStaticMode } from '../api'
import { useSession } from './useSession'

/** Sends signed-out visitors to /signin and back afterwards. Static demo mode needs no sign-in. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const session = useSession()
  const location = useLocation()
  if (isStaticMode || session) return <>{children}</>
  const next = `${location.pathname}${location.search}`
  return <Navigate to={`/signin?next=${encodeURIComponent(next)}`} replace />
}
