import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { getDemo, getMedia } from '../api'
import { PlayIcon, StopHandIcon } from '../components/Icons'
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
  {
    title: 'Record Dadi cooking',
    body: 'Just film her the way she cooks. She can talk loosely, in Hindi, Hinglish or English. No measuring cups needed.',
  },
  {
    title: 'We listen and watch',
    body: 'Her words, her hands and every cut in the video are lined up on one clock, so each amount can be traced to a moment.',
  },
  {
    title: 'Cook it with her',
    body: 'Beginner steps in plain words, her original lines beside them, and a replay of her hands for every step.',
  },
]

export function Landing() {
  const poster = usePosterUrl()
  const [posterOk, setPosterOk] = useState(true)
  return (
    <>
      <section className="bg-carrot text-on-carrot">
        <div className="mx-auto grid max-w-6xl gap-8 px-4 pt-10 pb-12 md:grid-cols-[1.1fr_1fr] md:items-center md:gap-10 md:pt-16 md:pb-20">
          <div>
            <p lang="hi" className="font-display text-lg font-semibold opacity-90">
              दादी के अंदाज़ से
            </p>
            <h1 className="mt-2 text-[2.6rem] leading-[1.02] sm:text-[3.4rem] md:text-[4rem]">Dadi’s recipe, in her own words.</h1>
            <p className="mt-4 max-w-xl text-[1.15rem] leading-relaxed opacity-95">
              Turn a video of Dadi cooking into a recipe you can follow, with every amount linked to the moment she said or showed it.
            </p>
            <div className="mt-7 flex flex-col gap-3 sm:flex-row">
              <Link to="/demo" className="btn bg-bg px-6 text-[1.05rem] text-ink hover:bg-surface">
                <PlayIcon size={16} /> See Dadi’s halwa
              </Link>
              <Link to="/upload" className="btn px-6 text-[1.05rem] text-on-carrot shadow-[inset_0_0_0_2px_currentColor] hover:bg-carrot-ink">
                Upload a recording
              </Link>
            </div>
          </div>

          <Link
            to="/demo"
            className="group relative block overflow-hidden rounded-[28px] bg-[#1f1a17] shadow-[0_24px_48px_-24px_rgba(0,0,0,0.6)]"
            aria-label="Open the papaya halwa demo"
          >
            <div className="aspect-video">
              {poster && posterOk ? (
                <img
                  src={poster}
                  alt="The finished papaya halwa from the demo recording"
                  className="size-full object-cover transition-transform duration-500 group-hover:scale-[1.02]"
                  onError={() => setPosterOk(false)}
                />
              ) : (
                <div className="grid size-full place-items-center bg-carrot-bright">
                  <span lang="hi" className="font-display text-5xl font-bold text-[#fff7ee]">
                    अंदाज़ से
                  </span>
                </div>
              )}
            </div>
            <div className="absolute inset-x-3 bottom-3 rounded-2xl bg-surface p-3 text-ink shadow-lg sm:inset-x-4 sm:bottom-4">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold text-muted">Step 3 · Ghee</span>
                <span className="inline-flex items-center gap-1 text-sm font-bold text-carrot-ink tabular-nums">
                  <PlayIcon size={11} /> 1:11
                </span>
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <span className="rounded-lg bg-carrot-soft px-2 py-0.5 font-bold text-carrot-ink">2 spoonfuls (spoon size unknown)</span>
                <ProvenanceBadge provenance="spoken" />
              </div>
              <q lang="hi-Latn" className="mt-1 block text-sm text-ink-2">
                Kadhai mein ye do chamach ghee daal diye.
              </q>
            </div>
          </Link>
        </div>
      </section>

      <section className="bg-turmeric text-[#1f1a17]">
        <div className="mx-auto max-w-6xl px-4 py-8 md:py-10">
          <p className="font-display text-[1.6rem] leading-tight font-bold sm:text-[2rem]">
            Every number links to what Dadi said or did. If the video can’t prove it, we say so.
          </p>
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-4 py-14" aria-labelledby="how-title">
        <h2 id="how-title" className="text-[2rem]">
          How it works
        </h2>
        <ol className="mt-6 grid gap-4 md:grid-cols-3">
          {HOW.map((h, i) => (
            <li key={h.title} className="card p-5">
              <span className="grid size-12 place-items-center rounded-2xl bg-carrot font-display text-2xl font-bold text-on-carrot">
                {i + 1}
              </span>
              <h3 className="mt-4 text-xl">{h.title}</h3>
              <p className="mt-1 text-ink-2">{h.body}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="bg-surface-2" aria-labelledby="honest-title">
        <div className="mx-auto max-w-6xl px-4 py-14">
          <h2 id="honest-title" className="text-[2rem]">
            Honest about every amount
          </h2>
          <p className="mt-2 max-w-2xl text-ink-2">
            A spoonful stays a spoonful. “Thoda sa” stays “thoda sa”. When her words and the video disagree, you see both.
          </p>
          <ul className="mt-6 flex flex-col gap-3">
            {EXAMPLES.map((ex) => (
              <li key={ex.said} className="card grid gap-2 p-4 md:grid-cols-[1fr_auto_1fr] md:items-center md:gap-4">
                <q lang="hi-Latn" className="text-[1.05rem] font-medium text-ink">
                  {ex.said}
                </q>
                <span aria-hidden="true" className="hidden font-display text-2xl text-carrot md:block">
                  →
                </span>
                <span className="flex flex-wrap items-center gap-2">
                  {ex.prohibited && <StopHandIcon size={18} className="text-steel" />}
                  <span className="font-semibold text-ink">{ex.ours}</span>
                  <ProvenanceBadge provenance={ex.provenance} />
                </span>
              </li>
            ))}
          </ul>
          <Link to="/demo" className="btn btn-primary mt-8 px-6">
            <PlayIcon size={16} /> Open the halwa recipe
          </Link>
        </div>
      </section>
    </>
  )
}
