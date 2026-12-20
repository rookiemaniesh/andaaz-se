<div align="center">

# 🍲 Andaaz Se

### *Dadi never measured. Now her recipes don't get lost.*

**Andaaz Se turns a grandmother's loosely narrated Hindi cooking video into a step-by-step recipe a beginner can follow. Every amount and step links back to the moment in the video it came from, and it never invents a number.**

[![Live App](https://img.shields.io/badge/▶_Live_App-d2g5549458r830.cloudfront.net-FF9900?style=for-the-badge)](https://d2g5549458r830.cloudfront.net)
[![Demo Recipe](https://img.shields.io/badge/🍲_Try_the_Demo-no_login-2ea44f?style=for-the-badge)](https://d2g5549458r830.cloudfront.net/demo)

![AWS](https://img.shields.io/badge/100%25_on-AWS-232F3E?logo=amazonwebservices&logoColor=white)
![Amazon Nova](https://img.shields.io/badge/AI-Amazon_Nova_on_Bedrock-FF9900)
![Serverless](https://img.shields.io/badge/arch-serverless-blueviolet)
![IaC](https://img.shields.io/badge/IaC-AWS_CDK_+_cdk--nag-success)
![Tests](https://img.shields.io/badge/tests-~370_passing-brightgreen)
![CI/CD](https://img.shields.io/badge/CI%2FCD-GitHub_Actions_+_OIDC-black?logo=githubactions)

*Built for **AWS × WeMakeDevs Winter Hacks 2026** · 17–20 December*

</div>

---

## 💡 The problem: India's recipes live in *andaaz*

Every Indian family has a dish that only one person truly knows how to make, and she has never written it down. Ask her and you get:

> *"Thoda ghee daal do… ye do chamach… baaki aakhir mein daalenge… bas jab tak kacchapan na nikal jaaye."*
> (Add a little ghee… these two spoons… the rest goes in at the end… just until the raw smell is gone.)

Families record these moments on their phones. But a video isn't a recipe:

| What she does | Why it breaks a normal recipe or AI summary |
|---|---|
| 🥄 **"Do chamach"** | Two of *her* spoons. AI tools quietly turn this into "2 tbsp (30 g)", which is a made-up number. |
| ⏱️ **Says it now, does it 14 s later** | Speech and action are out of sync, so the step comes out in the wrong order. |
| 👉 **"Ussi ko daal do"** ("add that one") | A pointing word. Text-only AI lists "ussi" as an ingredient. |
| 🔁 **"Do nahi, teen chamach"** ("not two, three spoons") | She corrects herself. Which amount is right? |
| 🫙 **"Baaki"** ("the rest") | The rest of *what*, set aside *when*? |

**Generic summarisers fill these gaps with confident guesses, and a guessed recipe is a lost recipe.**

## ✨ The solution: a recipe with receipts

Andaaz Se **watches and listens** to the whole video and writes a recipe in which every line is either backed by evidence or openly marked as uncertain.

| | |
|---|---|
| 🚫 **Never invents a number** | "2 spoonfuls (spoon size unknown)" stays exactly that. "Baaki" becomes *the rest of the 100 g set aside earlier*, computed with exact decimal arithmetic. |
| 🏷️ **Every claim has a source** | Each amount and step is tagged **said** (her words), **seen** (video frames), **derived** (computed) or **unresolved**. One tap replays the moment. |
| 🗣️ **Her words are kept** | The beginner instruction is shown beside her original Hindi: *"jab tak kacchapan na nikal jaaye"* → *Cook until the raw smell is gone (her cue).* |
| 👀 **Pointing words get a second look** | "Ussi ko" is linked to what she was handling. If that doesn't settle it, the pipeline **looks at the frames** at that moment. If it still can't tell, the step says so. |
| ⚖️ **Honest about doubt** | If she says "no sugar" but the camera shows sugar, the recipe raises one clear open question. It doesn't silently pick a side. |
| 👵 **Cook mode with Dadi** | A step-by-step kitchen mode with an animated 3D Dadi guide, read-aloud steps and an ingredient rail that ticks off as you cook. |

### Before → after (real output from the pipeline on AWS)

<table>
<tr><th>🎥 What the video gives you</th><th>📖 What Andaaz Se gives you</th></tr>
<tr><td valign="top">

A 4-minute Hindi narration of *papaya halwa*: chatty, out of order, with no measurements except "aadha cup doodh" (half a cup of milk), several "don'ts" said in passing, and things added without being named.

</td><td valign="top">

**Papaya ka halwa (papaya halwa)**
1. Take the papaya.
2. Remove the seeds and the soft middle.
3. Grind the papaya. *Keep water out at this stage.*
4. Add the cardamom.
5. Do not add the sugar. 🚫
6. Add **about 0.5 cups** of milk. `said`
7. Add the batasha.
8. Cook down the mixture.
9. Do not make it too sweet. 🚫

Something added without being named becomes *"the small, light brown pieces (not named by the cook)"*, a description of what the camera saw, not a guess.

</td></tr>
</table>

## 🎬 Demo

> **📹 3-minute walkthrough:** *(link added at submission)*

1. **Sign in → upload** a cooking video (up to 500 MB, sent straight to S3).
2. **Watch it think:** live progress through Ingest → Transcribe ∥ Frame index → Understand → Finalize.
3. **Open the recipe:** see her words and the beginner wording side by side, tap a provenance badge to replay the clip, and follow each ingredient's batch history.
4. **Cook with Dadi:** step-by-step mode with the 3D guide.

## 🏗️ Architecture

```mermaid
flowchart LR
    U([👩‍🍳 User]) -->|HTTPS| CF[CloudFront]
    CF -->|static| S3W[(S3 · Web app)]
    CF -->|/api/*| API[API Gateway<br/>HTTP API]
    API -.->|JWT| COG[Cognito]
    API --> L0[Lambda · API]
    L0 -->|presigned PUT| S3D[(S3 · Uploads & artifacts)]
    L0 --> DDB[(DynamoDB<br/>recordings · runs)]
    L0 -->|start| SFN{{Step Functions}}

    subgraph Pipeline [" Step Functions pipeline (Lambda container: ffmpeg · OpenCV · PyAV) "]
        direction LR
        I[Ingest<br/>ffprobe · PTS timeline] --> P{Parallel}
        P --> T[Amazon Transcribe<br/>hi-IN / en-IN, word timings]
        P --> F[Frame index<br/>cuts · blur] --> D[Discovery<br/>Nova vision, no transcript]
        T --> UND[Understand]
        D --> UND
        UND --> FIN[Finalize]
    end

    SFN --> I
    UND <-->|Converse| BR[Amazon Bedrock<br/>Nova 2 Lite · Nova Pro]
    FIN --> S3D
    CW[CloudWatch · X-Ray] -.-> Pipeline
```

### Inside "Understand": the models propose, the code verifies

```mermaid
flowchart LR
    A[Transcript + frames] --> B[Claim extraction<br/>×3 readings, majority vote]
    B --> C[Speech ↔ video alignment<br/>two-pass retrieval + verification]
    C --> D[Action graph<br/>×2 readings, one action = one step]
    D --> E[Decimal ledger replay<br/>set aside · used · rest]
    E --> F[Render + visual check<br/>of unnamed steps]
    F --> G[Verified editor<br/>beginner wording]
    G --> H[(recipe.json<br/>with provenance)]
```

Nova does the reading and watching. **Deterministic Python decides what reaches the screen:**
- ✅ every quote must be an exact substring of the transcript;
- ✅ every number must appear in a cited source;
- ✅ ingredient amounts are replayed with exact `Decimal` arithmetic (`0.3 − 0.1 − 0.2 == 0`, not `5.55e-17`);
- ✅ a rewrite that adds an ingredient, changes an amount or **drops a "don't"** is rejected and falls back to the verified draft;
- ✅ alignment always keeps a *"no supporting clip"* option, so a missing action is never forced onto the wrong clip.

## ☁️ Built on AWS: 11 services, all serverless

| Service | Role in Andaaz Se |
|---|---|
| **Amazon Bedrock: Nova 2 Lite / Nova Pro** | Claim extraction, action-graph resolution, scene discovery, frame inspection, wording |
| **Amazon Transcribe** | Hindi + English speech with word-level timings and confidence |
| **AWS Step Functions** | Runs the pipeline, with parallel branches, retries and a failure state for every stage |
| **AWS Lambda** (container image) | Every stage and the API, from one image that bundles ffmpeg, OpenCV and PyAV |
| **Amazon S3** | Private uploads and artifacts: presigned URLs, SSE, TLS-only, 500 MB cap |
| **Amazon DynamoDB** | Recordings and runs (on-demand, point-in-time recovery) |
| **Amazon API Gateway** | HTTP API with a JWT authorizer |
| **Amazon Cognito** | Sign-in for uploads; the demo stays public |
| **Amazon CloudFront** | Serves the web app and `/api/*` from one origin with security headers |
| **CloudWatch + X-Ray** | Dashboard, alarms and end-to-end traces |
| **IAM + GitHub OIDC** | Least-privilege roles; push to `main` deploys with **no stored AWS keys** |

🛡️ **Infrastructure as code:** everything is **AWS CDK (Python)**, checked by **cdk-nag (AwsSolutions)** with zero unsuppressed findings and covered by CDK assertion tests. Bedrock permissions are scoped to exact model ARNs, with no wildcards.

## 📊 Results

### Alignment accuracy

Matching what she *says* to what she *does*, on our annotated test cases (29 links that should be found, 8 that should stay open):

| Method | ✅ Correct | ❌ Wrong | ⚠️ Open cases forced into an answer |
|---|:---:|:---:|:---:|
| **Andaaz Se** | **29 / 29** | **0** | **0 / 8** |
| Guarded semantic matching | 24 / 29 | 0 | 2 / 8 |
| Nearest clip in time | 17 / 29 | 12 | 8 / 8 |
| Fixed 5-second window | 17 / 29 | 11 | 8 / 8 |

<sub>All methods get identical inputs; the comparison is reproducible with `uv run pytest tests/alignment/test_baselines.py`. The cases were annotated alongside the code, so this shows the design works but is not an independent benchmark.</sub>

### In production

| | |
|---|---|
| ⏱️ **About 2 minutes** | from a 3–4 minute Hindi video to a finished recipe |
| 💸 **About $0.10–0.16** | in model calls per video |
| 🧱 **0 failed runs** from broken model output | via per-item validation, repair and batching (it used to fail whole runs) |
| 🎯 **Steady step count** | majority-vote extraction cut the step count's swing on a test video from 7–11 to 7–8 |
| 🧪 **About 370 Python tests**, plus web and CDK tests | all in CI on every push, offline, by replaying recorded model responses |

## 🧗 Challenges we ran into

- **Our first-choice models were blocked on day 2.** Regional billing restrictions blocked Claude and the Pegasus video model on our account. We rebuilt every model call around **Amazon Nova** in a day, adding lenient JSON recovery, per-item repair, chunked extraction and greedy decoding. One environment variable still switches model families.
- **Speech and action don't line up.** A cook says "ghee daalenge" and pours it 14 seconds later, or never. A *two-pass retrieval* with an explicit "no clip" option fixed both the wrong pairings and the forced ones.
- **"Ussi ko daal denge."** Pointing words became fake ingredients. We now resolve them through what was mentioned earlier, then look at the frames, and otherwise say plainly that the ingredient is unnamed.
- **Language models are bad at arithmetic.** "Baaki" (the rest) means tracking batches across the video, so a Decimal ledger does the maths and the model only finds the events.
- **Same video, different recipe.** Nova's output varies between runs, so we added majority-vote extraction and a two-reading consensus for steps.

## 🎓 What we learned

- **For trustworthy AI, the verifier matters more than the model.** Most quality gains came from code that *checks* the model, not from a bigger model.
- "I don't know" is a feature. Users trust a recipe that says *"amount not specified"* more than one that is confidently wrong.
- Designing around Step Functions and one Lambda image kept a video pipeline with 4 stages and 2 parallel branches inexpensive and easy to debug.

## 🚀 What's next

- 🥣 **Katori calibration:** photograph Dadi's katori and spoon once, then convert "2 katori" to grams *with the calibration shown*.
- 🗣️ **More languages:** Bengali, Tamil, Marathi and Gujarati narration through Transcribe's Indian-language models.
- 📚 **Family cookbook:** collect a family's recipes, with the original clips, into one shareable book.
- 🔁 **"Ask Dadi" follow-ups:** turn open questions into a short list to send back to the cook.

## 🛠️ Run it yourself

<details>
<summary><b>Local development</b> (offline, no AWS account needed)</summary>

```bash
# backend: Python 3.12 + uv
uv sync
uv run pytest                     # all model calls replay from recorded fixtures

# web: static demo mode
cd web && pnpm install && pnpm dev
```

To use live Bedrock calls, configure an AWS profile with Nova access in `us-east-1`:

```bash
uv run andaaz run-video path/to/video.mp4 --live --profile <profile>
```

`ANDAAZ_MODEL_SET=claude` switches reasoning to Claude where your account has access.
</details>

<details>
<summary><b>Deploy to your own AWS account</b></summary>

```bash
cd infra && uv sync --frozen
npx aws-cdk@2.1151.0 bootstrap aws://<account>/us-east-1
npx aws-cdk@2.1151.0 deploy --all -c skipWebDist=true   # first deploy
# build the web app against the WebUrl output, then deploy again; see infra/README.md
```

After that, every push to `main` runs CI and deploys through GitHub Actions with OIDC.
</details>

<details>
<summary><b>Repository map</b></summary>

```
andaaz/            core: schemas, extraction, resolution, ledger replay, provenance, render, editor
andaaz/video/      ingest, frame timeline, cut/blur detection, discovery, inspection, milestones
andaaz/alignment/  speech↔video retrieval, verification, occurrences, baselines
andaaz/cloud/      Lambda handlers + HTTP API
infra/             AWS CDK app, tests, publish-demo script
web/               React + TypeScript + Tailwind (recipe view, cook mode, upload, sign-in)
docs/              architecture deep-dive → docs/ARCHITECTURE.md
tests/             fixtures + test suites
```
</details>

## ⚠️ Known limitations

We'd rather tell you than have you find them:
- Nova still varies a little between runs; the same video can differ by a step.
- Transcribe sometimes mishears Hindi words. Likely corrections are *suggested* with their source, never applied silently.
- Household measures stay symbolic until katori calibration ships.
- Very long videos are limited by Lambda's 15-minute limit per stage; uploads are capped at 500 MB.

## 👥 Team

Built with ❤️ (and a lot of chai) by **Manish Kumar** ([@rookiemaniesh](https://github.com/rookiemaniesh)) and team for **AWS × WeMakeDevs Winter Hacks 2026**.

<div align="center">

*For every Dadi whose recipe was "bas andaaz se, beta" (just by feel, dear).* 🧡

</div>
