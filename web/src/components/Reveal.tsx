import { useEffect, useRef, type CSSProperties, type ElementType, type ReactNode } from 'react'

/** Fades and lifts its children in once they scroll into view. Index staggers siblings. */
export function Reveal({
  children,
  index = 0,
  as: Tag = 'div',
  className = '',
}: {
  children: ReactNode
  index?: number
  as?: ElementType
  className?: string
}) {
  const ref = useRef<HTMLElement | null>(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (typeof IntersectionObserver === 'undefined') {
      el.classList.add('is-in')
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) {
            e.target.classList.add('is-in')
            io.unobserve(e.target)
          }
        }
      },
      { threshold: 0.12, rootMargin: '0px 0px -8% 0px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [])
  return (
    <Tag ref={ref} className={`reveal ${className}`} style={{ '--i': index } as CSSProperties}>
      {children}
    </Tag>
  )
}
