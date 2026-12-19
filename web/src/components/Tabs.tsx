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
    <div
      role="tablist"
      aria-label={label}
      onKeyDown={onKeyDown}
      className="grid gap-1 rounded-full bg-surface-2 p-1"
      style={{ gridTemplateColumns: `repeat(${tabs.length}, minmax(0, 1fr))` }}
    >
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
            className={`tap flex min-w-0 items-center justify-center gap-1.5 rounded-full px-2 text-[0.95rem] font-bold ${
              selected ? 'bg-ink text-bg' : 'text-ink-2 hover:bg-surface'
            }`}
          >
            <span className="truncate">{t.label}</span>
            {t.count !== undefined && t.count > 0 && (
              <span
                className={`grid h-5 min-w-5 place-items-center rounded-full px-1 text-xs ${
                  selected ? 'bg-turmeric text-[#1f1a17]' : 'bg-surface text-ink-2'
                }`}
              >
                {t.count}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}
