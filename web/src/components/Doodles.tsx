import type { ReactNode } from 'react'
/** Hand-drawn culinary doodles, ink-outlined to match the brand. Decorative only. */
type P = { className?: string; size?: number }
const base = { fill: 'none', stroke: 'var(--edge)', strokeWidth: 3, strokeLinecap: 'round', strokeLinejoin: 'round' } as const

export function Chili({ className, size = 56 }: P) {
  return (
    <svg viewBox="0 0 64 64" width={size} height={size} className={className} aria-hidden>
      <path d="M14 50c10 2 30-4 38-26 2-6-3-9-7-5-6 14-18 22-31 22-5 0-6 8 0 9z" {...{ ...base, fill: 'var(--tomato)' }} />
      <path d="M46 18c1-5 4-8 8-9M44 20c-3-2-3-6 0-7 3 0 4 3 2 6" {...{ ...base, fill: 'var(--lime)' }} />
    </svg>
  )
}

export function Steam({ className, size = 48 }: P) {
  return (
    <svg viewBox="0 0 48 64" width={size} height={(size * 64) / 48} className={className} aria-hidden>
      <path d="M14 58c-8-10 8-14 0-26s6-16 2-26M30 58c-8-10 8-14 0-26s6-16 2-26" {...base} />
    </svg>
  )
}

export function Burst({ className, size = 120, children }: P & { children?: ReactNode }) {
  const pts = Array.from({ length: 24 }, (_, i) => {
    const r = i % 2 ? 44 : 58
    const a = (i / 24) * Math.PI * 2
    return `${60 + Math.cos(a) * r},${60 + Math.sin(a) * r}`
  }).join(' ')
  return (
    <span className={`inline-grid place-items-center ${className ?? 'relative'}`} style={{ width: size, height: size }}>
      <svg viewBox="0 0 120 120" width={size} height={size} className="absolute inset-0" aria-hidden>
        <polygon points={pts} fill="var(--yolk)" stroke="var(--edge)" strokeWidth="3" strokeLinejoin="round" />
      </svg>
      <span className="relative text-center text-[0.8rem] leading-tight font-extrabold uppercase">{children}</span>
    </span>
  )
}

export function Leaf({ className, size = 40 }: P) {
  return (
    <svg viewBox="0 0 48 48" width={size} height={size} className={className} aria-hidden>
      <path d="M8 40C8 18 22 8 42 8c0 20-12 32-34 32z" {...{ ...base, fill: 'var(--lime)' }} />
      <path d="M8 40L30 18" {...base} />
    </svg>
  )
}

export function Squiggle({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 200 16" preserveAspectRatio="none" className={className} aria-hidden>
      <path d="M2 10c12-8 22 8 34 0s22-8 34 0 22 8 34 0 22-8 34 0 22 8 34 0 18-6 26-2" {...{ ...base, stroke: 'var(--tomato)', strokeWidth: 5 }} />
    </svg>
  )
}
