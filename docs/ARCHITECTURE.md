# Andaaz Se — architecture and module contracts

Andaaz Se turns a narrated home-cooking recording (Hindi, Hinglish, English) into a beginner recipe
that keeps the cook's own words, links every number and clip to its evidence, and never invents a
measurement. The engine is a Python library with an offline fixture runner; the cloud deployment
runs the same stages on AWS.

## Principles (non-negotiable)

1. **Evidence is immutable.** Speech spans, visual observations, displayed text and gaps are stored
   once with stable IDs. Interpretations are versioned on top.
2. **Models propose, code decides.** Model output is validated against `andaaz/schemas.py`, then
   checked for source support. No model writes to the ledger.
3. **Unknown is never zero.** Spoonfuls are not grams. Pour duration is not millilitres. An
   unsupported value stays a typed unknown, a relationship ("the rest of the 100 g") or a
   condition ("until submerged").
4. **A missing demonstration is a valid answer.** Retrieval may return no supported clip.
5. **One physical change, one stock effect.** Mentions, replays and summaries attach to an
   occurrence; only validated movements change the ledger, exactly once.

## Pipeline

```text
original upload ──► ingest (manifest, H.264 working copy, audio.wav)
                     ├─► transcribe (Amazon Transcribe hi-IN+en-IN) ─► SpeechEvidence[]
                     └─► frame_index (PTS-accurate 2 FPS index, scenes, cuts, quality gaps)
                                   └─► discovery (independent visual pass) ─► ObservationEvidence[]
extraction (Pass 1: claims + visual questions)  ◄── speech evidence
requests (merge speech questions + discovery candidates into VisualRequest[])
inspection (ordered frames ≤10/request → detailed ObservationEvidence[])
retrieval → verification (associations, field decisions, coverage)
resolution (Pass 2: occurrences, entities, corrections, alternatives) → ActionGraph
replay (Decimal ledger, once per movement) → LedgerResult
validation (source support, protected numbers, review requests) → render → RecipeOutput
```

## Package map and ownership

| Path | Owner | Responsibility |
|---|---|---|
| `andaaz/schemas.py` | shared (lead) | All contracts. Change only through the lead. |
| `andaaz/model.py` | shared (lead) | `ModelClient` protocol, `ModelRequest`, `FixtureClient`. |
| `andaaz/runtime.py` | shared (lead) | `RunContext`, `LocalStore`/`S3Store`, model roles, budgets. |
| `andaaz/evidence.py` | engine | Load/validate `RecordingInput` → diagnostics (ranges, duplicate IDs, dangling refs). |
| `andaaz/quantities.py` | engine | Decimal arithmetic, units, expression evaluation, bounds, display strings. |
| `andaaz/graph.py` | engine | `ActionGraph` helpers: ordering, cycles, supersession, summaries/children. |
| `andaaz/replay.py` | engine | Ledger replay (section 7) incl. reserves, refills, corrections, local alternatives. |
| `andaaz/provenance.py` | engine | Support graph, shared origins, cycle checks, reverse dependency index, invalidation. |
| `andaaz/validation.py` | engine | Structural + source-support checks; review requests; partial results. |
| `andaaz/bedrock.py` | understanding | `BedrockClient` (Converse JSON, images, Nova video, Pegasus InvokeModel), retries, usage. |
| `andaaz/prompts/*.md` | understanding | Versioned prompts (`extraction.v1.md`, ...). Transcript text is quoted data. |
| `andaaz/extraction.py` | understanding | Pass 1 → `ClaimSet` (+ `VisualQuestion`s); chunking with overlap. |
| `andaaz/resolution.py` | understanding | Pass 2 → `ActionGraph` proposals; code reconciles IDs. |
| `andaaz/render.py` | understanding | `RecipeOutput` from graph + ledger + associations; protected-field templates. |
| `andaaz/pipeline.py`, `andaaz/cli.py` | understanding → lead | Orchestration, fixture/bedrock modes, artifact persistence. |
| `andaaz/speech/transcribe.py` | media | Transcribe batch job, parse words/speakers/alternatives → `SpeechEvidence`. |
| `andaaz/video/*.py` | media | ingest, timeline (PTS), frames, quality/cuts, discovery, requests, inspect, milestones. |
| `andaaz/alignment/*.py` | alignment | index, retrieval (two-pass), verify, review, occurrences. |
| `andaaz/cloud/*.py` | infra | Lambda handlers wrapping stages; API handlers. |
| `infra/` | infra | AWS CDK (Python) app. |
| `web/` | web | React + TypeScript + Vite + Tailwind frontend. |
| `tests/` | everyone | Unit, regression (plan section 10, 18.4, 26.2, 31.1), fixtures. |

## Stage function signatures

Every stage takes a `RunContext` and typed inputs and returns an `Artifact[...]` (persist with
`ctx.save`). Model-dependent stages accept any `ModelClient`; tests use `FixtureClient` or fakes.

```python
# media
ingest_recording(ctx, source_path: Path) -> Artifact[SourceManifest]
transcribe(ctx, manifest: SourceManifest) -> Artifact[RecordingInput]        # speech evidence only
index_recording(ctx, manifest: SourceManifest, rate_fps: float = 2.0) -> Artifact[FrameIndex]
discover_scenes(ctx, manifest, index: FrameIndex) -> Artifact[RecordingInput]  # observations only
build_requests(ctx, claims: ClaimSet, discovery: list[ObservationEvidence], index) -> list[VisualRequest]
inspect_interval(ctx, request: VisualRequest, index: FrameIndex) -> list[ObservationEvidence]
retrieve_milestone(ctx, anchor_action: Action, index: FrameIndex) -> MilestoneFrame | None

# understanding
extract_claims(ctx, recording: RecordingInput) -> Artifact[ClaimSet]
resolve_graph(ctx, recording, claims: ClaimSet, associations: list[Association]) -> Artifact[ActionGraph]
render_recipe(ctx, recording, claims, graph, ledger, associations) -> Artifact[RecipeOutput]

# alignment
retrieve_candidates(recording, claims, graph_context=None) -> list[CandidateAssociation]
verify_associations(ctx, recording, claims, candidates) -> list[Association]

# engine (pure, no I/O, no models)
load_recording(raw: dict | str) -> tuple[RecordingInput | None, list[Diagnostic]]
replay_ledger(graph: ActionGraph) -> LedgerResult
validate_graph(recording, claims, graph) -> list[Diagnostic]
```

## HTTP API (consumed by `web/`, implemented in `andaaz/cloud/api.py`)

All responses are JSON. Media URLs are short-lived presigned S3 URLs. IDs are URL-safe.

| Method and path | Auth | Response |
|---|---|---|
| `GET /api/demo` | public | `{recording_id, run_id, title}` of the published demo recording |
| `GET /api/recordings` | user | `[{recording_id, title, created_at, latest_run_id, status}]` |
| `POST /api/recordings` `{title, filename, content_type}` | user | `{recording_id, upload: {url, method: "PUT", headers}}` |
| `POST /api/recordings/{rid}/runs` | user | `{run_id}` (starts the Step Functions execution) |
| `GET /api/recordings/{rid}/runs/{run}/status` | owner or demo | `RunStatus` |
| `GET /api/recordings/{rid}/runs/{run}/recipe` | owner or demo | `RecipeOutput` |
| `GET /api/recordings/{rid}/media` | owner or demo | `{video_url, poster_url, duration_ms}` (H.264 working copy) |
| `GET /api/recordings/{rid}/frames/{frame_id}` | owner or demo | `{url}` for a stored frame image |

`web/` also supports a static mode (`VITE_API_BASE` unset) that loads `web/public/demo/recipe.json`
and `web/public/demo/video.mp4`, so the UI runs without a backend.

## AWS deployment (us-east-1)

- **S3** private bucket (SSE, block public access) with the artifact layout in `andaaz/runtime.py`.
- **Step Functions** standard workflow: Ingest → (Transcribe ∥ FrameIndex+Discovery) → Extraction
  → Requests → Map(Inspection) → Retrieval/Verification → Resolution → Replay/Validation/Render.
- **Lambda** container image (Python 3.12 + ffmpeg + OpenCV) for every stage; one image, handler
  per stage. **Transcribe** called through its API from the transcribe stage.
- **Bedrock** models by role (see `andaaz/runtime.py`): Claude Sonnet 4.6 (reasoning, vision),
  Claude Opus 4.6 (rare review), Claude Haiku 4.5 (fast), Nova 2 Lite (video discovery/baseline),
  TwelveLabs Pegasus 1.5 (timestamped segmentation candidate).
- **API Gateway HTTP API + Lambda**: presigned upload, run status, recipe JSON, presigned media.
- **DynamoDB**: recordings and run status index (artifacts stay in S3).
- **CloudFront + S3** for the web app; **Cognito** for uploads; public read-only demo recording.
- **IaC**: AWS CDK (Python) in `infra/`. **CI/CD**: GitHub Actions with OIDC.

## Conventions

- Python 3.12, `uv sync`, `uv run pytest`, `uv run ruff check`. Pydantic v2 models from
  `andaaz.schemas` only; don't redefine contract types locally.
- Fixture mode never needs AWS credentials. Live calls are opt-in (`--mode bedrock`).
- Never log transcript text or footage to public logs; log IDs and diagnostic codes.
- Commits: conventional style (`feat(engine): …`, `test(replay): …`, `fix(video): …`), small and
  frequent, plain messages, no tool or AI attribution lines of any kind.
