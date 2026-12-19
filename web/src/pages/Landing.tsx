import { useEffect, useState, type CSSProperties } from 'react'
import { Link } from 'react-router-dom'
import { getDemo, getMedia } from '../api'
import { ChevronIcon, PlayIcon, StopHandIcon } from '../components/Icons'
import { ProvenanceBadge } from '../components/ProvenanceBadge'
import type { Provenance } from '../types'

function usePosterUrl(): string | null {
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    getDemo()
      .then((d) => getMedia(d.recording_id))
      .then((m) => alive && setUrl(m.poster_url))
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [])
  return url
}

const EXAMPLES: { said: string; ours: string; provenance: Provenance; prohibited?: boolean }[] = [
  { said: 'Kadhai mein ye do chamach ghee daal diye', ours: '2 spoonfuls of ghee (spoon size unknown)', provenance: 'spoken' },
  { said: 'Maine total sau gram ghee nikaala tha, baaki aakhir mein', ours: 'The rest of the 100 g goes in at the end', provenance: 'derived' },
  { said: 'Tab tak bhuno jab tak kacchi mehak na chali jaaye', ours: 'Cook until the raw smell fades (Dadi’s cue)', provenance: 'spoken' },
  { said: 'Cheeni abhi mat daalna', ours: 'Don’t add the sugar yet', provenance: 'spoken', prohibited: true },
  { said: 'Ab cheeni daalo, aadha katori', ours: '½ katori, but the video shows a handful', provenance: 'conflict' },
]

const HOW = [
  { title: 'Film', body: 'Record anyone cooking any dish, in Hindi, Hinglish or English.' },
  { title: 'Upload', body: 'We watch and listen, lining up words, hands and cuts on one clock.' },
  { title: 'Cook', body: 'Get clear steps, exact amounts and a replay of every move.' },
]

export function Landing() {
  const poster = usePosterUrl()
  const [posterOk, setPosterOk] = useState(true)
  const [open, setOpen] = useState(false)
  return (
    <>
      <section className="mx-auto max-w-4xl px-4 pt-20 pb-16 text-center sm:px-6 md:pt-28">
        <h1 className="enter text-[2.5rem] leading-[1.08] font-bold sm:text-[3.75rem]">Turn any cooking video into a recipe</h1>
        <p className="enter mx-auto mt-5 max-w-xl text-[1.0625rem] text-ink-2" style={{ '--i': 1 } as CSSProperties}>
          Upload a video of someone cooking. Get a complete, step-by-step recipe with every amount.
        </p>
        <div className="enter mt-8 flex flex-col items-center justify-center gap-3 sm:flex-row" style={{ '--i': 2 } as CSSProperties}>
          <Link to="/upload" className="btn btn-primary w-full px-5 sm:w-auto">
            Upload a video
          </Link>
          <Link to="/demo" className="btn btn-ghost w-full px-5 sm:w-auto">
            <PlayIcon size={12} /> See a sample
          </Link>
        </div>

        <div className="enter mt-16 text-left" style={{ '--i': 3 } as CSSProperties}>
          <Link
            to="/demo"
            className="group relative block overflow-hidden rounded-lg border border-line bg-surface"
            aria-label="Open the papaya halwa demo"
          >
            <div className="aspect-[16/10] sm:aspect-video">
              {poster && posterOk ? (
                <img
                  src={poster}
                  alt="The finished papaya halwa from the demo recording"
                  className="size-full object-cover"
                  onError={() => setPosterOk(false)}
                />
              ) : (
                <div className="size-full bg-surface-2" />
              )}
            </div>
            <div className="absolute inset-x-3 bottom-3 rounded-md border border-line bg-bg p-3 sm:inset-x-4 sm:bottom-4 sm:max-w-sm">
              <div className="flex items-center justify-between gap-2 text-xs text-muted">
                <span>Step 3 · Ghee</span>
                <span className="inline-flex items-center gap-1 tabular-nums">
                  <PlayIcon size={9} /> 1:11
                </span>
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <span className="text-[0.95rem] font-medium text-ink">2 spoonfuls (spoon size unknown)</span>
                <ProvenanceBadge provenance="spoken" />
              </div>
              <q lang="hi-Latn" className="mt-1 block text-sm text-muted">
                Kadhai mein ye do chamach ghee daal diye.
              </q>
            </div>
          </Link>
        </div>
      </section>

      <section className="mx-auto max-w-4xl px-4 pb-16 sm:px-6" aria-labelledby="how-title">
        <h2 id="how-title" className="sr-only">
          How it works
        </h2>
        <ol className="grid divide-y divide-line border-y border-line md:grid-cols-3 md:divide-x md:divide-y-0">
          {HOW.map((h, i) => (
            <li key={h.title} className="p-5 md:p-6">
              <span className="text-xs text-muted tabular-nums">0{i + 1}</span>
              <h3 className="mt-2 text-[1.0625rem]">{h.title}</h3>
              <p className="mt-1 text-[0.9375rem] text-muted">{h.body}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="mx-auto max-w-4xl px-4 pb-24 sm:px-6" aria-labelledby="honest-title">
        <button
          type="button"
          aria-expanded={open}
          aria-controls="honest-panel"
          onClick={() => setOpen((o) => !o)}
          className="tap mx-auto flex items-center gap-1.5 rounded-md text-[0.9375rem] font-medium text-ink-2 transition-colors duration-100 hover:text-ink"
        >
          <span id="honest-title">How we keep every amount honest</span>
          <ChevronIcon size={16} className={`transition-transform duration-150 ${open ? 'rotate-180' : ''}`} />
        </button>
        {open && (
          <div id="honest-panel" className="enter-fade mt-6">
            <p className="mx-auto max-w-xl text-center text-ink-2">
              Every number links to what the cook said or did. If the video can’t prove it, we say so. A spoonful stays a spoonful, and when the
              words and the video disagree, you see both.
            </p>
            <ul className="mt-8 flex flex-col divide-y divide-line rounded-lg border border-line">
              {EXAMPLES.map((ex) => (
                <li key={ex.said} className="grid gap-1.5 p-4 md:grid-cols-[1fr_auto_1fr] md:items-center md:gap-5">
                  <q lang="hi-Latn" className="text-[0.9375rem] text-muted">
                    {ex.said}
                  </q>
                  <span aria-hidden="true" className="hidden text-muted md:block">
                    →
                  </span>
                  <span className="flex flex-wrap items-center gap-2 text-[0.9375rem]">
                    {ex.prohibited && <StopHandIcon size={16} className="text-steel" />}
                    <span className="font-medium text-ink">{ex.ours}</span>
                    <ProvenanceBadge provenance={ex.provenance} />
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    </>
  )
}
