export function LogoMark({ size = 36 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" aria-hidden="true" focusable="false">
      <rect width="64" height="64" rx="16" fill="var(--carrot)" />
      <path d="M12 31h40a20 20 0 0 1-40 0z" fill="var(--bg)" />
      <path d="M8 31h48" stroke="var(--bg)" strokeWidth="4" strokeLinecap="round" />
      <path
        d="M27 11c4 4-4 8 0 12M37 11c4 4-4 8 0 12"
        stroke="var(--turmeric)"
        strokeWidth="4"
        fill="none"
        strokeLinecap="round"
      />
    </svg>
  )
}

export function Logo() {
  return (
    <span className="inline-flex items-center gap-2.5">
      <LogoMark />
      <span className="flex flex-col leading-none">
        <span className="font-display text-[1.35rem] font-bold tracking-tight text-ink">Andaaz Se</span>
        <span lang="hi" className="font-display text-[0.8rem] font-semibold text-carrot-ink">
          अंदाज़ से
        </span>
      </span>
    </span>
  )
}
