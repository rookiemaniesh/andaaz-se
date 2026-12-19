"""Local runner.

    andaaz run tests/fixtures/halwa-01/recording.json --fixtures tests/fixtures/model_responses
    andaaz run <recording.json> --fixtures <dir> --live --profile winterhacks3   # call and record

Artifacts are written through ``LocalStore`` under ``--out`` (default ``work``). Only IDs, counts,
diagnostic codes and token usage are printed; transcript text stays in the artifacts.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from andaaz.model import FixtureClient
from andaaz.pipeline import RecordingFixtureClient, run_text_pipeline
from andaaz.runtime import LocalStore, RunContext
from andaaz.schemas import Association, RecordingInput


def _run(args: argparse.Namespace) -> int:
    recording = RecordingInput.model_validate(json.loads(Path(args.recording).read_text(encoding="utf-8")))
    associations = []
    if args.associations:
        raw = json.loads(Path(args.associations).read_text(encoding="utf-8"))
        associations = [Association.model_validate(a) for a in raw]
    if args.live:
        from andaaz.bedrock import BedrockClient

        client = RecordingFixtureClient(
            Path(args.fixtures), live=BedrockClient(profile=args.profile), record=True
        )
    else:
        client = FixtureClient(Path(args.fixtures))
    ctx = RunContext(
        recording_id=recording.recording_id,
        run_id=args.run_id,
        store=LocalStore(Path(args.out)),
        model=client,
        offline=not args.live,
    )
    result = run_text_pipeline(ctx, recording, associations, wording_pass=args.wording)
    for stage, key in result.keys.items():
        print(f"{stage}: {Path(args.out) / key}")
    p = result.recipe.payload
    print(
        f"claims={len(result.claims.payload.claims)} actions={len(result.graph.payload.actions)} "
        f"steps={len(p.steps)} open_issues={len(p.open_issues)} partial={p.partial}"
    )
    codes = sorted(
        {d.code for d in result.graph.diagnostics + result.ledger.diagnostics if d.severity == "error"}
    )
    if codes:
        print("errors:", ", ".join(codes))
    for run in client.usage():
        print("usage:", run.model_dump_json())
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="andaaz")
    sub = ap.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the text pipeline on a recording JSON")
    run.add_argument("recording")
    run.add_argument(
        "--fixtures", default="tests/fixtures/model_responses", help="directory of recorded model responses"
    )
    run.add_argument("--live", action="store_true", help="call Bedrock for missing responses and record them")
    run.add_argument("--profile", default=None)
    run.add_argument("--associations", default=None, help="JSON list of verified associations")
    run.add_argument("--out", default="work")
    run.add_argument("--run-id", default="local")
    run.add_argument("--wording", action="store_true", help="optional verified wording pass")
    args = ap.parse_args(argv)
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
