#!/usr/bin/env bash
# Publish the papaya demo recording into the deployed data bucket so the live site can serve it
# through GET /api/demo + /api/recordings/{rid}/media|frames|runs/{run}/recipe|status.
#
#   infra/scripts/publish-demo.sh [path/to/papaya-halwa.h264.mp4] [frames_dir]
#
# Env: AWS_PROFILE (default winterhacks3), STACK (default AndaazSe), DEMO_RECORDING_ID (papaya-01),
#      DEMO_RUN_ID (demo). The IDs must match the stack's demoRecordingId/demoRunId context.
# Frames: web/public/demo/frames/*.jpg as produced by `pnpm --dir web demo-media` (frame IDs used by
# the recipe). The script only writes under s3://<data bucket>/<DEMO_RECORDING_ID>/.
set -euo pipefail

export AWS_PROFILE="${AWS_PROFILE:-winterhacks3}"
export AWS_REGION="${AWS_REGION:-us-east-1}"
STACK="${STACK:-AndaazSe}"
RID="${DEMO_RECORDING_ID:-papaya-01}"
RUN="${DEMO_RUN_ID:-demo}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VIDEO="${1:-$ROOT/../andaaz-se/samples/raw/papaya-halwa.h264.mp4}"
FRAMES="${2:-$ROOT/web/public/demo/frames}"
FIXTURE="$ROOT/tests/fixtures/papaya-01"

for f in "$VIDEO" "$FIXTURE/recipe.json" "$FIXTURE/manifest.json"; do
  [[ -f "$f" ]] || { echo "missing: $f" >&2; exit 1; }
done
[[ -d "$FRAMES" ]] || { echo "missing frames dir: $FRAMES (run: pnpm --dir web demo-media)" >&2; exit 1; }

BUCKET="$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='DataBucketName'].OutputValue" --output text)"
[[ -n "$BUCKET" && "$BUCKET" != "None" ]] || { echo "no DataBucketName output on $STACK" >&2; exit 1; }
DEST="s3://$BUCKET/$RID"
echo "publishing demo $RID/$RUN to $DEST"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
NOW="$(date -u +%Y-%m-%dT%H:%M:%S+00:00)"
python3 - "$FIXTURE/manifest.json" "$RID" "$RUN" "$NOW" "$TMP" <<'PY'
import json, sys
manifest_path, rid, run, now, tmp = sys.argv[1:]
manifest = json.load(open(manifest_path))
manifest["working_ref"] = f"{rid}/media/working.mp4"
envelope = {"recording_id": rid, "run_id": run, "stage": "ingest", "artifact_id": f"{rid}:{run}:ingest",
            "created_at": now}
json.dump({"envelope": envelope, "payload": manifest, "diagnostics": []}, open(f"{tmp}/ingest.json", "w"))
json.dump({"recording_id": rid, "run_id": run, "status": "succeeded", "stage": "render",
           "started_at": now, "updated_at": now, "progress": 1.0}, open(f"{tmp}/status.json", "w"))
PY

aws s3 cp "$VIDEO" "$DEST/media/working.mp4" --content-type video/mp4 --cache-control "private, max-age=3600"
aws s3 cp "$FRAMES" "$DEST/media/frames/" --recursive --exclude "*" --include "*.jpg" --content-type image/jpeg
aws s3 cp "$FIXTURE/recipe.json" "$DEST/runs/$RUN/recipe.json" --content-type application/json
aws s3 cp "$TMP/ingest.json" "$DEST/runs/$RUN/ingest.json" --content-type application/json
aws s3 cp "$TMP/status.json" "$DEST/runs/$RUN/status.json" --content-type application/json
if [[ -f "$FRAMES/../poster.jpg" ]]; then
  aws s3 cp "$FRAMES/../poster.jpg" "$DEST/media/poster.jpg" --content-type image/jpeg
fi

URL="$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='WebUrl'].OutputValue" --output text)"
echo "done. check: curl -s $URL/api/demo && curl -s $URL/api/recordings/$RID/media"
