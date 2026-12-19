"""Local runner.

    andaaz run tests/fixtures/halwa-01/recording.json --fixtures tests/fixtures/model_responses
    andaaz run <recording.json> --fixtures <dir> --live --profile winterhacks3   # call and record
    andaaz run-video <video> --recording-id papaya-01 --live --profile winterhacks3 \
        --bucket <transcribe-bucket>                                         # media + text pipeline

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
    associations = None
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


def _run_video(args: argparse.Namespace) -> int:
    from andaaz.media_pipeline import run_media_pipeline
    from andaaz.speech.transcribe import TranscribeConfig

    raw = json.loads(Path(args.transcript_raw).read_text(encoding="utf-8")) if args.transcript_raw else None
    session = None
    if args.live:
        import boto3

        from andaaz.bedrock import BedrockClient

        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        client = RecordingFixtureClient(Path(args.fixtures), live=BedrockClient(session=session),
                                        record=True)
    else:
        client = FixtureClient(Path(args.fixtures))
        if raw is None:
            print("offline run-video needs --transcript-raw (recorded Transcribe JSON)", file=sys.stderr)
            return 2
    ctx = RunContext(recording_id=args.recording_id, run_id=args.run_id, store=LocalStore(Path(args.out)),
                     model=client, offline=not args.live)
    cfg = TranscribeConfig(bucket=args.bucket) if args.bucket else None
    media = run_media_pipeline(ctx, Path(args.video), transcribe_cfg=cfg, session=session, raw_transcript=raw,
                               rate_fps=args.rate_fps, title=args.title)
    kinds: dict[str, int] = {}
    for e in media.recording.evidence:
        kinds[e.kind] = kinds.get(e.kind, 0) + 1
    print("evidence:", json.dumps(kinds, sort_keys=True))
    print(f"recording: {Path(args.out) / ctx.run_key('recording.json')}")
    result = run_text_pipeline(
        ctx,
        media.recording,
        None,
        wording_pass=args.wording,
        manifest=media.manifest.payload,
        frame_index=media.index.payload,
    )
    p = result.recipe.payload
    print(f"recipe: {Path(args.out) / result.keys['recipe']}")
    print(f"claims={len(result.claims.payload.claims)} actions={len(result.graph.payload.actions)} "
          f"steps={len(p.steps)} open_issues={len(p.open_issues)} partial={p.partial}")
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
    rv = sub.add_parser("run-video", help="video -> transcribe + discovery -> text pipeline")
    rv.add_argument("video")
    rv.add_argument("--recording-id", required=True)
    rv.add_argument("--title", default=None)
    rv.add_argument("--live", action="store_true", help="call AWS and record responses")
    rv.add_argument("--profile", default=None)
    rv.add_argument("--region", default="us-east-1")
    rv.add_argument("--bucket", default=None, help="private us-east-1 bucket for Transcribe input/output")
    rv.add_argument("--transcript-raw", default=None, help="recorded Transcribe JSON (skips the live job)")
    rv.add_argument("--fixtures", default="work/model_responses")
    rv.add_argument("--rate-fps", type=float, default=2.0)
    rv.add_argument("--out", default="work")
    rv.add_argument("--run-id", default="local")
    rv.add_argument("--wording", action="store_true")
    args = ap.parse_args(argv)
    if args.command == "run-video":
        return _run_video(args)
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
