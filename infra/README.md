# Andaaz Se — AWS infrastructure (CDK, Python)

Everything runs in **us-east-1**, account `377131740527`, from one CDK app with two stacks:

- `AndaazSe` holds storage, data, the pipeline, the API, the web front end and observability. These are constructs in a single stack, so there are no cross-stack export locks.
- `AndaazSeGithubOidc` holds the GitHub Actions OIDC provider and a deploy role that only `main` of `rookiemaniesh/andaaz-se` can assume.

## Architecture

```mermaid
flowchart LR
  user([Browser]) -->|HTTPS| cf[CloudFront<br/>security headers, OAC]
  cf -->|"/*"| site[(S3 site bucket<br/>web/dist + config.json)]
  cf -->|"/api/*"| apigw[API Gateway HTTP API<br/>throttled, access logs]
  apigw -->|JWT authorizer<br/>upload routes| cognito[Cognito user pool]
  apigw --> apifn[API Lambda<br/>andaaz.cloud.api]
  apifn --> ddb[(DynamoDB<br/>recordings, runs)]
  apifn -->|presigned PUT/GET| data[(S3 data bucket<br/>versioned, SSE-S3)]
  user -.->|presigned PUT upload<br/>presigned GET media| data
  apifn -->|StartExecution| sfn{{Step Functions<br/>Standard}}
  subgraph pipeline [Pipeline: one container image, one Lambda per stage]
    ingest[Ingest<br/>ffmpeg] --> par{{Parallel}}
    par --> tr[Transcribe] --> und
    par --> fi[FrameIndex<br/>PyAV/OpenCV] --> disc[Discovery<br/>Nova] --> und
    und[Understand<br/>run_text_pipeline] --> fin[Finalize]
  end
  sfn --> ingest
  tr --> transcribe[Amazon Transcribe<br/>hi-IN + en-IN]
  disc --> bedrock[Amazon Bedrock<br/>Nova / Claude / Pegasus]
  und --> bedrock
  pipeline --> data
  pipeline --> ddb
  sfn -. Catch .-> mf[MarkFailed] --> ddb
  pipeline --> cw[CloudWatch<br/>logs, EMF metrics, dashboard, alarms]
  cw --> sns[SNS email] 
  budget[AWS Budgets $25/$50] --> sns
```

The pipeline is `Ingest → Parallel(Transcribe ∥ FrameIndex → Discovery) → Understand → Finalize`. Every task receives `{recording_id, run_id, source_key}`, and artifacts stay in S3 under the layout in `andaaz/runtime.py`. Throttling and Lambda service errors are retried with jittered backoff, as is `RetryableStageError`. Any other error goes to `MarkFailed`, which writes `failed` to DynamoDB and `status.json`, and the execution ends in `RunFailed`. The Parallel state keeps at most two stage Lambdas running at once, because the account's Lambda concurrency limit is 10.

## Where each AWS service fits

| Service | Job | Defined in | Code |
|---|---|---|---|
| S3 (data) | Private originals, working copy, frames, per-stage artifacts and `recipe.json`. Versioning on, TLS enforced, `tmp/` and objects tagged `andaaz:scratch` expire after 7 days | `andaaz_infra/storage.py` | `andaaz/runtime.py` (`S3Store`) |
| S3 (logs) | Server access logs and CloudFront standard logs, kept 90 days | `andaaz_infra/storage.py` | – |
| DynamoDB | `recordings` (GSI `by_owner`) and `runs` (RunStatus). On-demand billing with PITR | `andaaz_infra/data.py` | `andaaz/cloud/status.py`, `andaaz/cloud/api.py` |
| ECR + Lambda | One container image with Python 3.12, a static ffmpeg 7.0.2, OpenCV and PyAV. The handler is chosen per function with a CMD override | `andaaz_infra/pipeline.py`, `../docker/Dockerfile.lambda` | `andaaz/cloud/handlers.py` |
| Step Functions | Standard workflow with retries, Catch, X-Ray and full logging | `andaaz_infra/pipeline.py` | – |
| Amazon Transcribe | Batch job with hi-IN and en-IN language identification. Output goes to `tmp/transcribe/` | `andaaz_infra/pipeline.py` (IAM) | `andaaz/speech/transcribe.py` |
| Amazon Bedrock | Nova 2 Lite and Nova Pro (default set `nova`), plus Claude Opus/Haiku/Sonnet and Pegasus (`modelSet=claude`) | `andaaz_infra/config.py` (ARNs read from `MODEL_SETS`) | `andaaz/bedrock.py` |
| API Gateway HTTP API | `/api/*` with stage throttling at 25 rps (burst 50) and start-run throttling at 1 rps. JSON access logs | `andaaz_infra/api.py` | `andaaz/cloud/api.py` |
| Cognito | User pool and SPA client (SRP). JWT authorizer on the upload and run routes | `andaaz_infra/api.py` | `web/src/api.ts` (`setAuthToken`) |
| CloudFront | SPA from S3 through OAC, with `/api/*` on the same origin (no CORS), security headers and a SPA rewrite function | `andaaz_infra/web.py` | – |
| CloudWatch | Dashboard covering executions, per-stage errors, duration and throttles, Bedrock invocations, and tokens by stage (EMF). Alarms on failed or timed-out runs, API 5xx and throttles | `andaaz_infra/observability.py` | `andaaz/cloud/handlers.py` (`_emit_usage`) |
| SNS + Budgets | Alarm email, and a monthly budget that alerts at $25, $50 and the $50 forecast | `andaaz_infra/observability.py` | – |
| IAM + GitHub OIDC | Least privilege for each function. The deploy role can only assume the CDK bootstrap roles | `andaaz_infra/pipeline.py`, `api.py`, `github_oidc.py` | `.github/workflows/deploy.yml` |
| cdk-nag | AwsSolutions checks run on every synth. Each suppression carries a written reason | `andaaz_infra/nag.py` | – |

## Prerequisites

`uv` 0.14, Node 22 (for `npx`) and Docker (to build the image at deploy time). The CDK CLI version is pinned:

```bash
export PATH=$HOME/.local/bin:$PATH
cd infra && uv sync --frozen
CDK="npx -y aws-cdk@2.1151.0"
```

## Commands

```bash
# tests and synth (no AWS credentials needed)
uv run pytest && uv run ruff check .
$CDK synth --quiet

# one-time bootstrap of the account/region
AWS_PROFILE=winterhacks3 $CDK bootstrap aws://377131740527/us-east-1

# first deploy: create the stack, then build the web app against the CloudFront URL and deploy again
AWS_PROFILE=winterhacks3 $CDK deploy --all --require-approval never -c skipWebDist=true -c alertEmail=you@example.com
URL=$(AWS_PROFILE=winterhacks3 aws cloudformation describe-stacks --stack-name AndaazSe \
  --query "Stacks[0].Outputs[?OutputKey=='WebUrl'].OutputValue" --output text)
(cd ../web && pnpm install --frozen-lockfile && VITE_API_BASE="$URL" pnpm build)
AWS_PROFILE=winterhacks3 $CDK deploy --all --require-approval never -c alertEmail=you@example.com

# publish the live demo recording (papaya) into the data bucket
(cd ../web && pnpm demo-media)          # makes web/public/demo/frames/*.jpg (git-ignored, never deployed)
AWS_PROFILE=winterhacks3 ./scripts/publish-demo.sh /home/manish/Works/andaaz-se/samples/raw/papaya-halwa.h264.mp4
```

After that, pushes to `main` deploy through `.github/workflows/deploy.yml` (OIDC, no stored keys). Set the repository variable `ALERT_EMAIL` for that workflow.

### Context values (`-c key=value`, defaults in `cdk.json`)

| Key | Default | Meaning |
|---|---|---|
| `alertEmail` | – | Email for alarms and the budget. Without it, no SNS subscription or budget is created |
| `modelSet` | `nova` | Sets `ANDAAZ_MODEL_SET` on the Lambdas (`nova` or `claude`). IAM already covers both sets |
| `maxMemoryMb` | `3008` | Memory cap per function (new accounts are limited to 3008 MB; use `10240` once raised) |
| `budgetUsd` | `50` | Monthly budget. Alerts fire at half the budget and at the full amount |
| `demoRecordingId` / `demoRunId` / `demoTitle` | `papaya-01` / `demo` / `Papaya halwa` | What `GET /api/demo` returns. The recording is publicly readable |
| `skipWebDist` | `false` | Deploy without `web/dist` (only `config.json` is deployed) |
| `webDevOrigins` | `http://localhost:5173` | Extra CORS origins on the data bucket for presigned uploads |
| `githubRepo` / `githubBranch` | `rookiemaniesh/andaaz-se` / `main` | Subject of the OIDC trust policy |
| `githubOidcProviderArn` | – | Reuse an existing GitHub OIDC provider in the account |

### API auth

The upload and run routes (`GET`/`POST /api/recordings` and `POST /api/recordings/{rid}/runs`) go through the Cognito JWT authorizer. The read routes (status, recipe, media and frames) are public at the gateway. For the demo recording the handler serves them to anyone. For any other recording it requires `Authorization: Bearer <Cognito access token>`, checks the token's issuer and client, and calls `GetUser` to confirm it. A recording owned by someone else returns 404. `/config.json` on the site gives the user pool and client IDs.

### Operations

- Check which stage modules are in the image: `docker run --rm --entrypoint python <image> -m andaaz.cloud.registry`.
- Run status lives in DynamoDB `runs` and in `s3://<data>/<rid>/runs/<run>/status.json`. Model token usage is in `.../usage/<stage>.json` and on the dashboard.
- Removal: the buckets, tables and user pool are `RETAIN`, so `cdk destroy` leaves the data in place.
