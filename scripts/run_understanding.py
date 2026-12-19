"""Run Pass 1 (and optionally Pass 2 and render) on a fixture recording.

Modes:
  fixture  replay recorded responses from tests/fixtures/model_responses (no credentials)
  bedrock  call Bedrock and record every response into tests/fixtures/model_responses

Example:
  uv run python scripts/run_understanding.py tests/fixtures/halwa-01/recording.json \
      --mode bedrock --profile winterhacks3 --stages extraction,resolution,render --out work/halwa-live

Only IDs, counts, token usage and diagnostic codes are printed; transcript text stays in the
output directory.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from andaaz.extraction import extract_claims
from andaaz.model import FixtureClient, ModelRequest
from andaaz.render import render_recipe
from andaaz.resolution import resolve_graph
from andaaz.runtime import LocalStore, RunContext
from andaaz.schemas import Association, RecordingInput

RESPONSES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "model_responses"


class RecordingJsonClient(FixtureClient):
    """FixtureClient whose live path goes through ``live.complete_json`` (forced tool + schema).

    ``FixtureClient`` in record mode calls ``live.complete`` and so never sends the JSON schema.
    This wrapper records the validated tool payload as the response text, in the same file format,
    so a plain ``FixtureClient`` replays it offline.
    """

    def complete_json(self, request: ModelRequest, schema):
        path = self._path(request)
        if path.exists() or self.live is None:
            return super().complete_json(request, schema)
        parsed, resp = self.live.complete_json(request, schema)
        payload = None
        for block in (resp.raw or {}).get("output", {}).get("message", {}).get("content", []):
            if "toolUse" in block:
                payload = block["toolUse"].get("input")
        text = json.dumps(payload, ensure_ascii=False) if payload is not None else resp.text
        self.directory.mkdir(parents=True, exist_ok=True)
        record = {
            "text": text,
            "model_id": resp.model_id,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "latency_ms": resp.latency_ms,
            "stop_reason": resp.stop_reason,
        }
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1))
        self._track(request, resp)
        return parsed, resp


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("recording")
    ap.add_argument("--mode", choices=["fixture", "bedrock"], default="fixture")
    ap.add_argument("--profile", default=None)
    ap.add_argument("--stages", default="extraction,resolution,render")
    ap.add_argument("--associations", default=None, help="JSON list of verified associations")
    ap.add_argument("--out", default="work/understanding")
    args = ap.parse_args()

    recording = RecordingInput.model_validate(json.loads(Path(args.recording).read_text()))
    live = None
    if args.mode == "bedrock":
        from andaaz.bedrock import BedrockClient

        live = BedrockClient(profile=args.profile)
    client = RecordingJsonClient(RESPONSES, live=live, record=live is not None)
    out = Path(args.out)
    ctx = RunContext(
        recording_id=recording.recording_id,
        run_id=out.name,
        store=LocalStore(out),
        model=client,
        offline=live is None,
    )
    associations = []
    if args.associations:
        associations = [
            Association.model_validate(a) for a in json.loads(Path(args.associations).read_text())
        ]
    stages = set(args.stages.split(","))

    claims = extract_claims(ctx, recording)
    print(
        "extraction:",
        ctx.save(claims),
        f"claims={len(claims.payload.claims)}",
        f"questions={len(claims.payload.questions)}",
        f"failed={claims.payload.failed_spans}",
        "diagnostics=",
        sorted({d.code for d in claims.diagnostics}),
    )
    if "resolution" in stages:
        graph = resolve_graph(ctx, recording, claims.payload, associations)
        print(
            "resolution:",
            ctx.save(graph),
            f"actions={len(graph.payload.actions)}",
            f"entities={len(graph.payload.entities)}",
            "diagnostics=",
            sorted({d.code for d in graph.diagnostics}),
        )
        if "render" in stages:
            recipe = render_recipe(ctx, recording, claims.payload, graph.payload, None, associations)
            print("render:", ctx.save(recipe), f"steps={len(recipe.payload.steps)}")
    for run in client.usage():
        print("usage:", run.model_dump_json())


if __name__ == "__main__":
    main()
