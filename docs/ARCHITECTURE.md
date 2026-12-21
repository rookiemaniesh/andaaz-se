# How Andaaz Se turns video into a recipe

The pipeline answers three separate questions. What did the cook say or show?
Which ingredients and actions belong in the recipe? How should a beginner follow them?
The transcript, action graph and final recipe are saved separately so a reviewer
can trace a missing step or a disputed amount back to the stage that changed it.

This guide describes the code in this branch. The published demo is a saved
recipe and can differ from a fresh run. Updating this branch does not refresh it.

## From upload to recipe

CloudFront serves the React app from S3 and routes `/api/*` to API Gateway and
Lambda. The browser requests a recording, uploads the video directly to private
S3 using a presigned PUT (up to 500 MB), then starts a run and polls its status.
DynamoDB indexes ownership, recordings and run status. S3 holds media and artifacts.

The [CDK workflow](../infra/andaaz_infra/pipeline.py) runs a Standard Step Functions
execution. The [Lambda handlers](../andaaz/cloud/handlers.py) share a Python
container image with ffmpeg, PyAV and OpenCV.

```mermaid
flowchart LR
    I[Ingest] --> T[Transcribe]
    I --> F[FrameIndex] --> D[Discovery]
    T --> U[Understand]
    D --> U
    U --> Z[Finalize]
```

1. **Ingest** creates the media manifest, H.264 working copy and audio. Frame
   presentation timestamps keep observations on the same timeline as speech.
2. **Transcribe** uses Amazon Transcribe for Hindi and English speech, retaining
   word timings, confidence and segments. In parallel, **FrameIndex** samples
   frames, records quality and cuts, then **Discovery** looks for visible events
   independently of the transcript.
3. **Understand** combines the manifest, speech and visual observations into
   `recording.json` and calls [run_text_pipeline](../andaaz/pipeline.py). The
   stages below run inside this handler. Text-only runs can omit media checks.
4. **Finalize** loads and validates `recipe.json`. A partial flag or error
   diagnostic yields `partial`, otherwise the run succeeds. Workflow failures
   go to the failure handler. An open question alone need not fail the run.

## Inside Understand

### 1. Collect claims and resolve references

[Extraction](../andaaz/extraction.py) reads overlapping transcript chunks using
versioned [prompts](../andaaz/prompts). It checks quotes against speech and
combines repeated readings (normally three). Stable sample identities and
field-level votes reduce dependence on response order. Agreement that an action
occurred does not establish its quantity or polarity.

The `ClaimSet` separates accepted claims, visual questions, failed spans and
preparation candidates. An affirmative mix or dissolve cue from a minority
reading can survive as a hint tied to the same voted evidence span. It cannot
create an ingredient or step on its own.

For a phrase such as *itna sa*, the item and the amount are separate decisions.
[Pointer inspection](../andaaz/pointing.py) can use nearby frames when media is
available. A visible pour may identify the contents while leaving the volume
unknown. An uncalibrated spoon or bowl stays a household measure.

### 2. Match speech to video

[Alignment](../andaaz/alignment/run.py) retrieves candidate observations in two
passes and verifies the links. Speech can precede the action, and the cook can
mention something that never happens. A no-match option lets the system leave
the link open. Rejected associations remain in the verification artifact.
Only claim-linked associations marked `supported`, `needs_review` or
`unresolved` continue to resolution, with their status intact.

### 3. Decide what belongs in the recipe

[Resolution](../andaaz/resolution.py) reconciles batched action proposals from
two readings against the claims and associations. The graph records ordering,
references, transfers between batches, corrections and superseded actions.
Ingredient curation considers how a mention is used. For example, removing a
pit is a preparation instruction. The discarded pit should stay out of the
ingredient list. A container can identify a batch without becoming food.

[Quantity checks](../andaaz/consistency.py) guard against carrying a prohibited
amount into an affirmative action and recover clear spoken measurements where
possible. These checks operate on downstream data after extraction is saved.
[Validation](../andaaz/validation.py) checks structure and source support before
the graph is saved. See [schemas](../andaaz/schemas.py) for the data contracts
and [provenance](../andaaz/provenance.py) for support and dependency tracking.

### 4. Replay quantities and plan preparations

[Replay](../andaaz/replay.py) walks the graph and tracks amounts used, reserved,
refilled and left over. [Quantity arithmetic](../andaaz/quantities.py) uses
`Decimal` and compatible units. A known reserve can support a derived remainder.
Conflicts and insufficient evidence can leave a quantity unresolved.

Before rendering, `preparation_plans` looks for a measured component followed
by a transfer of a two-component mixture. It requires a supported affirmative
mixing or dissolving cue from the same speaker in the relevant interval.
Questions, conditional or negative instructions and conflicting ingredient
references can block recovery. This keeps a preparation linked to its transfer
even when the graph compresses both into a single addition.

### 5. Render, edit and check coverage

[Rendering](../andaaz/render.py) builds ingredient lines and draft steps from
the graph, ledger and evidence. [Visual review](../andaaz/visual_steps.py) can
clarify unnamed actions. `prepare_drafts` applies supported preparation plans,
reusing adjacent linked instructions to avoid duplicating work.

The optional [editor](../andaaz/editor.py) can reorder or combine drafts and
simplify beginner wording. Checks cover citations, protected quantities,
negations, ingredients, destinations and distinct transfers. Unsafe edits
fall back to draft wording. Set `ANDAAZ_EDITOR=0` to bypass the editor.
A graph action and a displayed step need not correspond one to one.

Finally, `check_ingredient_uses` looks for ingredients without instructions.
It can recover a supported use, including an unnamed transfer immediately
followed by a naming fragment. Ambiguous gaps go to review. These safeguards
reduce omissions but cannot guarantee that every action survives every run.

## Inspecting a run

[RunContext](../andaaz/runtime.py) uses a local directory or S3. Under
`<recording_id>/runs/<run_id>/`, stage artifacts carry an envelope, payload
and diagnostics. Compare them in order to locate the first discrepancy.

| Artifact | What to check |
|---|---|
| `extraction.json` | Did the original claims include the words, polarity, measurement or preparation hint? |
| `verification.json` (when alignment runs) | Did the clip support the claim or leave it open? |
| `resolution.json` | Did the graph retain the action, batch and corrected amount? |
| `replay.json` | Do the balances, reserves and conflicts explain the displayed quantity? |
| `render.json` | Which instructions survived editing and final checks? |
| `recipe.json` | Plain `RecipeOutput` served to clients, including ingredients, steps, original and beginner wording, source index, open issues and diagnostics. |

Keep footage, transcripts, model responses, signed links and credentials out
of public logs and documentation. Use diagnostic codes and synthetic examples
when sharing a reproduction.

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

The API checks Cognito access tokens on protected requests and restricts
private recordings to their owners. Unauthorized access to another user's
recording returns 404. The published demo allows read-only access.

The published frontend also supports cook mode and optional `family_notes`
keyed by batch ID. Family additions are display metadata separate from the
pipeline's spoken, observed and derived evidence. They do not change ledger
balances. The frontend on this branch may differ from the published version.

## Configuration, testing and release

- [Runtime settings](../andaaz/runtime.py) select Bedrock models by role.
  The Nova configuration uses Nova 2 Lite and Nova Pro for review.
  `ANDAAZ_MODEL_SET` and `ANDAAZ_MODEL_<ROLE>` select alternatives subject to
  model access and the deployed IAM policy.
- From the repository root, run `uv sync` and `uv run pytest` for offline
  checks. [FixtureClient](../andaaz/model.py) replays recorded responses.
  Check fixture coverage when prompts change. Replaying saved inputs in
  different orders tests voting stability. Fresh model calls can still vary.
  Live video processing requires explicit `--live` and can incur AWS charges.
- [CI](../.github/workflows/ci.yml) runs on pull requests and pushes to
  `main`. Deployment is separate. A push to `main` or a manual dispatch can
  deploy when `DEPLOY_ENABLED` is `true`. The workflow uses GitHub OIDC,
  builds the web app and deploys the CDK stacks. Opening a PR leaves the
  current deployment in place.
- [Demo publication](../infra/scripts/publish-demo.sh) copies the selected
  fixture into the static demo. Check for family annotations before replacing
  an existing recipe. See the [infrastructure guide](../infra/README.md) for
  deployment instructions.
