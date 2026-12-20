export function LogoMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" aria-hidden="true" focusable="false">
      <rect x="3" y="3" width="58" height="58" rx="14" fill="var(--tomato)" stroke="var(--edge)" strokeWidth="4" />
      <path d="M13 32h38a19 17 0 0 1-38 0z" fill="var(--cream)" stroke="var(--edge)" strokeWidth="4" strokeLinejoin="round" />
      <path d="M9 32h46" stroke="var(--edge)" strokeWidth="4.5" strokeLinecap="round" />
      <path d="M26 11c4 4-4 7 0 11M38 11c4 4-4 7 0 11" stroke="var(--edge)" strokeWidth="4" fill="none" strokeLinecap="round" />
    </svg>
  )
}

export function Logo() {
  return (
    <span className="inline-flex items-center gap-2">
      <span className="inline-block -rotate-6 transition-transform duration-200 ease-[var(--ease-out)] group-hover:rotate-6">
        <LogoMark />
      </span>
      <span className="text-[1.2rem] font-extrabold tracking-tight text-ink [font-variation-settings:'wdth'_80]">
        andaaz<span className="text-carrot-ink">se</span>
      </span>
    </span>
  )
}
