#!/usr/bin/env bash
# Builds the local demo media used by static demo mode.
# The source recording is not ours to redistribute, so the outputs are git-ignored.
set -euo pipefail

SRC="${1:-/home/manish/Works/andaaz-se/samples/raw/papaya-halwa.h264.mp4}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$HERE/../public/demo"
FRAMES="$OUT/frames"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ffmpeg is required" >&2
  exit 1
fi
if [[ ! -f "$SRC" ]]; then
  echo "source video not found: $SRC" >&2
  echo "usage: $0 [path/to/papaya-halwa.h264.mp4]" >&2
  exit 1
fi

mkdir -p "$FRAMES"

echo "copying video (stream copy, faststart)"
ffmpeg -v error -y -i "$SRC" -c copy -movflags +faststart "$OUT/video.mp4"

# frame_id -> timestamp in seconds. Keep in sync with public/demo/recipe.json.
declare -A FRAME_TIMES=(
  [F002000]=2.0
  [F060500]=60.5
  [F073000]=73.0
  [F112000]=112.0
  [F148000]=148.0
  [F167000]=167.0
  [F197000]=197.0
)

for id in "${!FRAME_TIMES[@]}"; do
  t="${FRAME_TIMES[$id]}"
  echo "frame $id @ ${t}s"
  ffmpeg -v error -y -ss "$t" -i "$SRC" -frames:v 1 -vf "scale=960:-2" -q:v 4 "$FRAMES/$id.jpg"
done

cp "$FRAMES/F197000.jpg" "$OUT/poster.jpg"
echo "done: $OUT"
