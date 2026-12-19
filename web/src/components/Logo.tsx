export function LogoMark({ size = 24 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" aria-hidden="true" focusable="false">
      <rect width="64" height="64" rx="14" fill="var(--carrot)" />
      <path d="M14 33h36a18 18 0 0 1-36 0z" fill="#fff" />
      <path d="M11 33h42" stroke="#fff" strokeWidth="4" strokeLinecap="round" />
      <path d="M26 13c4 4-4 8 0 12M38 13c4 4-4 8 0 12" stroke="#fff" strokeWidth="3.5" fill="none" strokeLinecap="round" opacity="0.7" />
    </svg>
  )
}

export function Logo() {
  return (
    <span className="inline-flex items-center gap-2">
      <LogoMark />
      <span className="text-[0.95rem] font-semibold text-ink">Andaaz Se</span>
    </span>
  )
}
