import { useEffect, useState, type CSSProperties } from 'react'
import { Link } from 'react-router-dom'
import { getDemo, getMedia } from '../api'
import { Burst, Chili, Leaf, Squiggle, Steam } from '../components/Doodles'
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
  { title: 'Film it', body: 'Point a phone at anyone cooking: Hindi, Hinglish or English, mess and all.', bg: 'bg-yolk' },
  { title: 'Upload it', body: 'We watch and listen, lining up words, hands and cuts on one clock.', bg: 'bg-lavender' },
  { title: 'Cook it', body: 'Clear steps, honest amounts, and Dadi in 3D to walk you through.', bg: 'bg-lime' },
]

const TICKER = ['thoda sa', 'ek chutki', 'aadha katori', 'jab tak khushboo na aaye', 'do chamach', 'andaaz se', 'halka sunehra', 'bas itna']

export function Landing() {
  const poster = usePosterUrl()
  const [posterOk, setPosterOk] = useState(true)
  return (
    <>
      <section className="relative mx-auto grid max-w-6xl gap-12 px-4 pt-12 pb-20 sm:px-6 md:pt-20 lg:grid-cols-[1.15fr_1fr] lg:items-center lg:gap-8">
        <div className="relative">
          <span className="sticker enter" style={{ '--tilt': '-4deg' } as CSSProperties}>
            Video in · Recipe out
          </span>
          <h1 className="enter mt-5 text-[clamp(3.2rem,9vw,6.4rem)] leading-[0.88] [font-variation-settings:'wdth'_75]" style={{ '--i': 1 } as CSSProperties}>
            Dadi doesn’t measure.
            <span className="relative mt-1 block text-carrot-ink">
              We do.
              <Squiggle className="absolute -bottom-3 left-0 h-4 w-[min(100%,15rem)]" />
            </span>
          </h1>
          <p className="enter mt-8 max-w-md text-[1.15rem] text-ink-2" style={{ '--i': 2 } as CSSProperties}>
            Film anyone cooking. Get a recipe where every pinch, katori and <span className="voice text-ink">“thoda sa”</span> is accounted for, with
            the proof one tap away.
          </p>
          <div className="enter mt-8 flex flex-col gap-3 sm:flex-row" style={{ '--i': 3 } as CSSProperties}>
            <Link to="/upload" className="btn btn-primary h-14 px-7 text-[1.1rem]">
              Let’s cook!
            </Link>
            <Link to="/demo" className="btn btn-ghost h-14 px-6 text-[1.05rem]">
              <PlayIcon size={12} /> Peek at a sample
            </Link>
          </div>
          <Chili className="bob absolute -top-4 right-2 hidden sm:block" size={64} />
        </div>

        <div className="enter relative mx-auto w-full max-w-md lg:max-w-none" style={{ '--i': 2 } as CSSProperties}>
          <Link to="/demo" className="group relative block rotate-2 transition-transform duration-300 ease-[var(--ease-out)] hover:rotate-0" aria-label="Open the papaya halwa demo">
            <div className="overflow-hidden rounded-[14px] border-2 border-edge bg-surface p-2.5 pb-14 shadow-[var(--pop-lg)]">
              <div className="aspect-[4/3] overflow-hidden rounded-lg border-2 border-edge bg-surface-2">
                {poster && posterOk ? (
                  <img src={poster} alt="The finished papaya halwa from the demo recording" className="size-full object-cover" onError={() => setPosterOk(false)} />
                ) : (
                  <div className="grid size-full place-items-center bg-tomato">
                    <Steam size={56} />
                  </div>
                )}
              </div>
              <p className="voice absolute bottom-3 left-5 text-[1.35rem] text-ink">Papaya halwa, Dadi style</p>
            </div>
          </Link>
          <div className="absolute -bottom-10 -left-2 w-[17rem] -rotate-3 rounded-xl border-2 border-edge bg-cream p-3.5 shadow-[var(--pop)] sm:-left-8">
            <div className="flex items-center justify-between text-xs font-bold text-muted uppercase">
              <span>Step 3 · Ghee</span>
              <span className="inline-flex items-center gap-1 tabular-nums">
                <PlayIcon size={9} /> 1:11
              </span>
            </div>
            <p className="mt-1.5 font-bold text-ink">2 spoonfuls (spoon size unknown)</p>
            <q lang="hi-Latn" className="voice mt-1 block text-ink-2">
              Kadhai mein ye do chamach ghee daal diye.
            </q>
            <div className="mt-2">
              <ProvenanceBadge provenance="spoken" />
            </div>
          </div>
          <Burst className="wobble absolute -top-8 -right-3 sm:-right-6" size={104}>
            Every
            <br />
            amount
            <br />
            proven
          </Burst>
        </div>
      </section>

      <div className="overflow-hidden border-y-2 border-edge bg-tomato py-3" aria-hidden>
        <div className="ticker flex w-max gap-8 text-[1.5rem] font-extrabold whitespace-nowrap [font-variation-settings:'wdth'_75]">
          {[...TICKER, ...TICKER].map((t, i) => (
            <span key={i} className="flex items-center gap-8">
              {t}
              <span className="text-cream">✺</span>
            </span>
          ))}
        </div>
      </div>

      <section aria-labelledby="how-title" className="border-b-2 border-edge">
        <h2 id="how-title" className="sr-only">
          How it works
        </h2>
        <ol className="mx-auto grid max-w-6xl md:grid-cols-3">
          {HOW.map((h, i) => (
            <li key={h.title} className={`${h.bg} border-edge p-6 not-last:border-b-2 md:p-8 md:not-last:border-r-2 md:not-last:border-b-0`}>
              <span className="text-[4.5rem] leading-none font-extrabold [font-variation-settings:'wdth'_75]">{i + 1}</span>
              <h3 className="mt-3 text-[1.7rem]">{h.title}</h3>
              <p className="mt-2 max-w-xs text-ink-2">{h.body}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="mx-auto max-w-6xl px-4 py-20 sm:px-6" aria-labelledby="honest-title">
        <div className="grid gap-10 lg:grid-cols-[0.8fr_1.2fr]">
          <div>
            <span className="sticker" style={{ '--tilt': '3deg', background: 'var(--lavender)' } as CSSProperties}>
              No made-up numbers
            </span>
            <h2 id="honest-title" className="mt-5 text-[clamp(2.4rem,5vw,3.6rem)] [font-variation-settings:'wdth'_80]">
              What Dadi says, what you get.
            </h2>
            <p className="mt-4 max-w-sm text-ink-2">
              Every number links to what the cook said or did. A spoonful stays a spoonful, and when the words and the video disagree, you see both.
            </p>
            <Leaf className="mt-8 hidden lg:block" size={56} />
          </div>
          <ul className="card overflow-hidden p-0">
            {EXAMPLES.map((ex, i) => (
              <li key={ex.said} className={`grid gap-2 p-5 md:grid-cols-[1fr_1fr] md:gap-6 ${i ? 'border-t-2 border-dashed border-edge/30' : ''}`}>
                <q lang="hi-Latn" className="voice text-[1.1rem] text-ink-2">
                  {ex.said}
                </q>
                <span className="flex flex-wrap items-center gap-2">
                  {ex.prohibited && <StopHandIcon size={16} className="text-chili" />}
                  <span className="font-bold text-ink">{ex.ours}</span>
                  <ProvenanceBadge provenance={ex.provenance} />
                </span>
              </li>
            ))}
          </ul>
        </div>
      </section>
    </>
  )
}
