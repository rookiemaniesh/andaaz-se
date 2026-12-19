import { useRef, type KeyboardEvent, type ReactNode } from 'react'
import { panelId, tabId } from '../lib/tabs'

export interface TabDef<K extends string> {
  key: K
  label: ReactNode
  count?: number
}

interface Props<K extends string> {
  tabs: TabDef<K>[]
  active: K
  onChange: (key: K) => void
  idBase: string
  label: string
}

/** WAI-ARIA tabs with roving focus (arrow keys, Home, End). */
export function Tabs<K extends string>({ tabs, active, onChange, idBase, label }: Props<K>) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({})
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = tabs.findIndex((t) => t.key === active)
    let next = -1
    if (e.key === 'ArrowRight') next = (i + 1) % tabs.length
    else if (e.key === 'ArrowLeft') next = (i - 1 + tabs.length) % tabs.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = tabs.length - 1
    if (next >= 0) {
      e.preventDefault()
      const key = tabs[next].key
      onChange(key)
      refs.current[key]?.focus()
    }
  }
  return (
    <div role="tablist" aria-label={label} onKeyDown={onKeyDown} className="flex gap-1 border-b border-line">
      {tabs.map((t) => {
        const selected = t.key === active
        return (
          <button
            key={t.key}
            ref={(el) => {
              refs.current[t.key] = el
            }}
            type="button"
            role="tab"
            id={tabId(idBase, t.key)}
            aria-selected={selected}
            aria-controls={panelId(idBase, t.key)}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(t.key)}
            className={`tap -mb-px flex shrink-0 items-center gap-1.5 border-b-2 px-3 text-[0.9rem] font-medium transition-colors duration-100 ${
              selected ? 'border-carrot text-ink' : 'border-transparent text-muted hover:text-ink'
            }`}
          >
            {t.label}
            {t.count !== undefined && t.count > 0 && (
              <span className="rounded bg-surface-2 px-1.5 text-xs text-ink-2 tabular-nums">{t.count}</span>
            )}
          </button>
        )
      })}
    </div>
  )
}
