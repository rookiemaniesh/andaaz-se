# Andaaz Se

**Turn Dadi's cooking video into a recipe you can actually follow, without losing her words and without inventing a single number.**

Most family recipes live in videos like this: *"thoda ghee daalenge… ye do chamach daal diye… baaki aakhir mein… jab tak kacchapan na nikal jaaye."* Andaaz Se watches and listens to the whole recording. It writes the recipe a beginner can cook from, and it links every amount and step back to the moment in the video it came from.

**Live app:** https://d2g5549458r830.cloudfront.net · **Demo recipe:** https://d2g5549458r830.cloudfront.net/demo

Built for **AWS × WeMakeDevs Winter Hacks** (17–20 Dec 2026), entirely on AWS. It is serverless end to end and uses **Amazon Nova** on Bedrock for all language and vision understanding.

---

## The problem

Ask any grandmother for a recipe and you get *andaaz*, an estimate by feel: "itna", "thoda sa", "jab tak khushboo na aaye". A video captures it, but:

- **The numbers aren't in the words.** "Do chamach" means two of *her* spoons. "Baaki" means "the rest of what I took earlier".
- **Speech and action drift apart.** She says "ghee daalenge" now and pours it 14 seconds later. She says "ussi ko daal do" while pointing at a bowl.
- **She corrects herself.** "Do nahi, teen chamach." "Cheeni abhi mat daalna."
- **Generic AI summarisers fill the gaps by inventing.** They give "2 tbsp (30 g)" when she never said it, and that is exactly how family recipes get lost.

## What Andaaz Se does differently

| Principle | What it means in the product |
|---|---|
| **Never invent a number** | A spoonful stays "2 spoonfuls (spoon size unknown)". It is never silently converted to grams. "Baaki" becomes "the rest of the original 100 g". |
| **Every claim has a source** | Each ingredient amount and step carries a badge: *said* (her words), *seen* (video frames), *derived* (computed from other evidence), or *unresolved*. Tap a badge to replay the moment. |
| **Her words stay** | The original Hindi/Hinglish is kept beside the beginner wording: "Bhuno jab tak kacchapan na nikal jaaye" → "Sauté until the raw smell is gone (her cue)". |
| **Pointing words are resolved, not guessed** | "Ussi ko daal denge" is linked to the ingredient she was just handling. If nothing earlier fits, the pipeline looks at the frames at that moment. If it still can't tell, the step says so instead of guessing. |
| **Honest about uncertainty** | Contradictions (she says "no sugar", the camera shows sugar) appear as one clear open question. They are not hidden. |

## Demo

> 📹 3-minute demo video: *(link added at submission)*

The demo flow is upload → live stage-by-stage progress → recipe:
- the recipe view, with her original words, the beginner wording, provenance badges and step replay;
- batch history, e.g. ghee: 100 g set aside → 2 spoonfuls at the start → the rest planned for the end;
- an evidence timeline with speech and visual lanes on one time axis;
- **cook mode**, where an animated 3D Dadi walks you through each step with the ingredient rail ticking off as you go.

## How it works

```
Upload (S3, presigned) ──► Step Functions pipeline
                              │
   ┌──────────────────────────┼─────────────────────────────┐
   │ Ingest                    │  ffprobe, PTS-accurate timeline, H.264 working copy if needed
   │ ├─ Transcribe (hi-IN/en-IN)│  word timings, confidence, suspect-span flags
   │ └─ Frame index → Discovery │  2 FPS frames, cut/blur detection, Nova scene pass WITHOUT the transcript
   │ Understand                │
   │   Extraction ×3 readings  │  atomic claims, majority vote (2 of 3) kills one-off misreadings
   │   Alignment               │  two-pass speech↔video retrieval, field-level verification,
   │                           │  always keeps a "no supporting clip" alternative
   │   Resolution ×2 readings  │  occurrence graph: one physical action = one step
   │   Ledger replay           │  Decimal arithmetic for set-aside / used / refilled / remainder
   │   Render → Visual check   │  unnamed steps get a targeted look at the frames
   │   Verified editor         │  beginner wording; code rejects new numbers/ingredients/lost "don'ts"
   │ Finalize                  │  recipe.json + run status
   └────────────────────────────────────────────────────────────┘
```

The design choice that matters most: **models propose and code verifies.** Nova extracts claims and suggests links, and deterministic Python decides what may be shown:
- every quote must be a substring of the transcript;
- every number must appear in a cited source;
- the ingredient ledger is replayed with exact decimals (`0.3 − 0.1 − 0.2 == 0`);
- an editor rewrite that adds an ingredient, changes an amount or drops a prohibition falls back to the verified draft.

## Built on AWS

| Service | Job | Where |
|---|---|---|
| **Amazon Bedrock: Nova 2 Lite / Nova Pro** | claim extraction, graph resolution, frame inspection, scene discovery, wording | `andaaz/bedrock.py`, `andaaz/runtime.py` |
| **Amazon Transcribe** | Hindi + English speech with word timings and confidence | `andaaz/speech/transcribe.py` |
| **AWS Step Functions** | the pipeline, with retries and a failure catch for every stage | `infra/andaaz_infra/pipeline.py` |
| **AWS Lambda** (container image) | every stage, from one image with ffmpeg, OpenCV and PyAV | `docker/Dockerfile.lambda`, `andaaz/cloud/handlers.py` |
| **Amazon S3** | private artifacts and uploads (presigned PUT/GET, SSE, TLS-only) | `infra/andaaz_infra/storage.py` |
| **Amazon DynamoDB** | recordings and runs (on-demand, PITR) | `infra/andaaz_infra/data.py` |
| **Amazon API Gateway** (HTTP API) | the REST API, with a JWT authorizer | `andaaz/cloud/api.py`, `infra/andaaz_infra/api.py` |
| **Amazon Cognito** | email/password sign-in for uploads; the demo stays public | `web/src/auth/` |
| **Amazon CloudFront** | the web app and `/api/*` on one origin, with security headers | `infra/andaaz_infra/web.py` |
| **CloudWatch + X-Ray** | dashboard, alarms and traces | `infra/andaaz_infra/observability.py` |
| **IAM + GitHub OIDC** | least-privilege roles; push to `main` deploys with no stored keys | `infra/andaaz_infra/github_oidc.py` |

All infrastructure is **AWS CDK (Python)**, checked with **cdk-nag (AwsSolutions)**, which reports zero unsuppressed findings. Bedrock access is scoped to exact model ARNs, with no wildcards.

## Results

**Alignment on the annotated test cases** (29 speech↔video links that should be found, 8 cases that should stay open):

| Method | Correct | Wrong | Open cases forced into an answer |
|---|---|---|---|
| **Andaaz Se** | **29/29** | **0** | **0/8** |
| Nearest-in-time | 17/29 | 12 | 8/8 |
| Fixed 5 s window | 17/29 | 11 | 8/8 |
| Guarded semantic proxy | 24/29 | 0 | 2/8 |

*These cases were annotated alongside the code, so they show the design works; they are not an independent benchmark.*

**On real uploads:**
- a 3–4 minute Hindi cooking video becomes a recipe in **about 2 minutes**, for **about US$0.10–0.16** in model calls;
- broken structured output from the model fell from failing whole runs to **0 failures**, through per-item validation, repair and batching;
- **majority-vote extraction** cut run-to-run variance on the laddoo test from 7–11 steps to 7–8.

**Quality gates:** about 370 Python tests (engine, extraction, alignment, media, cloud), web unit tests (Vitest) and CDK assertion tests, all run in CI on every push.

## Known limitations

We'd rather say these than have you find them:
- **Nova varies between runs.** Majority voting reduces the variation but doesn't remove it: the same video can come out a step or two different.
- **Transcribe mishears some Hindi words**, e.g. "पेले" for "पेंदे". Likely corrections are *suggested* with their source, never applied silently.
- **Household measures stay symbolic.** We don't yet calibrate Dadi's katori, so "2 katori" can't become grams.
- **Long videos**: each stage has Lambda's 15-minute limit; uploads are capped at 500 MB.

## Run it locally

```bash
# backend (Python 3.12, uv)
uv sync
uv run pytest                     # offline: model calls replay from recorded fixtures

# web (static demo mode, no backend needed)
cd web && pnpm install && pnpm dev
```

To use live Bedrock calls, set an AWS profile with Nova access in us-east-1 and run `uv run andaaz run-video <video.mp4> --live --profile <profile>`. `ANDAAZ_MODEL_SET=claude` switches reasoning to Claude where it's available.

## Deploy your own

```bash
cd infra && uv sync --frozen
npx aws-cdk@2.1151.0 bootstrap aws://<account>/us-east-1
npx aws-cdk@2.1151.0 deploy --all -c skipWebDist=true       # first deploy
# build web against the WebUrl output, then deploy again; see infra/README.md
```

After that, every push to `main` runs CI and deploys through GitHub Actions with OIDC.

## Repository map

```
andaaz/            core: schemas, extraction, resolution, replay ledger, provenance, render, editor
andaaz/video/      ingest, frame timeline, quality/cut detection, discovery, inspection, milestones
andaaz/alignment/  speech↔video retrieval, verification, occurrences, baselines
andaaz/cloud/      Lambda handlers + HTTP API
infra/             AWS CDK app, tests, publish-demo script
web/               React + TypeScript + Tailwind app (recipe view, cook mode, upload, sign-in)
docs/              architecture
tests/             fixtures + test suites
```

## Team

Built by **Manish Kumar** ([@rookiemaniesh](https://github.com/rookiemaniesh)) and team for AWS × WeMakeDevs Winter Hacks 2026.
