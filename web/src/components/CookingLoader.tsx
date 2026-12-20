import { useEffect, useState } from 'react'

const LINES = ['Cooking up something good…', 'Heating the ghee…', 'Asking Dadi how much is “thoda sa”…', 'Stirring gently…']

/** Brand loading state: a kadhai with bubbling ingredients and rotating copy. */
export function CookingLoader({ label }: { label?: string }) {
  const [i, setI] = useState(0)
  useEffect(() => {
    if (label) return
    const id = window.setInterval(() => setI((n) => (n + 1) % LINES.length), 1800)
    return () => window.clearInterval(id)
  }, [label])
  return (
    <div className="grid place-items-center gap-6 py-10 text-center">
      <svg viewBox="0 0 120 90" width="140" height="105" aria-hidden className="overflow-visible">
        {[0, 1, 2].map((n) => (
          <circle
            key={n}
            cx={42 + n * 18}
            cy="40"
            r={6 - n}
            fill={['var(--yolk)', 'var(--lime)', 'var(--tomato)'][n]}
            stroke="var(--edge)"
            strokeWidth="2.5"
            className="motion-safe:animate-[loader-hop_1.1s_var(--ease-out)_infinite]"
            style={{ animationDelay: `${n * 160}ms`, transformBox: 'fill-box', transformOrigin: 'center' }}
          />
        ))}
        <path d="M14 46h92a46 34 0 0 1-92 0z" fill="var(--tomato)" stroke="var(--edge)" strokeWidth="4" strokeLinejoin="round" />
        <path d="M6 46h108" stroke="var(--edge)" strokeWidth="5" strokeLinecap="round" />
        <path d="M2 52c4 0 6-3 6-6M118 52c-4 0-6-3-6-6" stroke="var(--edge)" strokeWidth="4" fill="none" strokeLinecap="round" />
      </svg>
      <p key={i} className="enter text-[1.35rem] font-extrabold [font-variation-settings:'wdth'_80]" role="status">
        {label ?? LINES[i]}
      </p>
    </div>
  )
}
