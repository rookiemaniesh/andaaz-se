import { useSyncExternalStore } from 'react'
import { getSession, subscribe, type Session } from './session'

export function useSession(): Session | null {
  return useSyncExternalStore(subscribe, getSession, getSession)
}

/** Only same-site paths are allowed as a post-sign-in destination. */
export function safeNext(next: string | null): string {
  return next && next.startsWith('/') && !next.startsWith('//') ? next : '/upload'
}
