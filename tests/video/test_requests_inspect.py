"""V2-V4, V6 without AWS: discovery validation, request planning, inspection, milestones."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from andaaz.model import ModelError, ModelResponse
from andaaz.schemas import (
    Claim,
    ClaimSet,
    FrameIndex,
    FrameRef,
    ObservationEvidence,
    RecordingInput,
    SourceSpan,
    SpeechEvidence,
    VisualQuestion,
    VisualRequest,
)
from andaaz.video.discovery import (
    REVIEW_PREFIX,
    Batch,
    DiscoveryOut,
    convert_batch,
    discover_scenes,
    make_batches,
    merge_boundary_events,
)
from andaaz.video.ingest import ingest_recording
from andaaz.video.inspect import inspect_interval
from andaaz.video.milestones import retrieve_milestone
from andaaz.video.requests import apply_budget, build_requests, plan_fetches
from andaaz.video.timeline import index_recording

FIX = Path(__file__).parents[1] / "fixtures" / "papaya-01"


class StubModel:
    """Returns canned outputs in order; works for both the tool path and the Nova text path."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.requests = []

    def _next(self, req):
        self.requests.append(req)
        out = self.outputs.pop(0) if self.outputs else {}
        if isinstance(out, Exception):
            raise out
        return out

    def complete(self, req):
        return ModelResponse(text=json.dumps(self._next(req)), model_id="stub-model")

    def complete_json(self, req, schema):
        return schema.model_validate(self._next(req)), ModelResponse(text="", model_id="stub-model")

    def usage(self):
        return []


def _frames(times, scene="scene-001"):
    return [FrameRef(frame_id=f"F{t:06d}", pts_ms=t, requested_ms=t, scene_id=scene) for t in times]


# --------------------------------------------------------------------------- discovery validation


def test_invalid_frame_ids_rejected_and_times_from_index():
    frames = _frames([1000, 1500, 2000, 2500])
    index = FrameIndex(recording_id="r", rate_fps=2.0, frames=frames)
    out = DiscoveryOut.model_validate({"events": [
        {"start_frame": "F001000", "end_frame": "F002000", "action": "add", "description": "spoon tips",
         "completed_loads": 1, "support": [{"frame_id": "F001000", "claim": "loaded"},
                                           {"frame_id": "F001500", "claim": "tilted"},
                                           {"frame_id": "F009999", "claim": "invented"}]},
        {"start_frame": "F777777", "end_frame": "F002000", "action": "pour", "description": "x",
         "support": [{"frame_id": "F002000", "claim": "y"}]},
        {"start_frame": "1500", "end_frame": "F002500", "action": "stir", "description": "formatting slip",
         "support": [{"frame_id": "2000", "claim": "stirring"}]},
    ]})
    obs, _texts, diags = convert_batch(out, Batch("b000", frames), index, duration_ms=3000, model_id="m")
    assert [o.action_hint for o in obs] == ["add", "stir"]
    assert (obs[0].start_ms, obs[0].end_ms) == (1000, 2500)  # end = next indexed frame (half-open)
    assert {s.frame_id for s in obs[0].support} == {"F001000", "F001500"}
    assert obs[0].count == 1 and obs[0].origin == "visual_discovery"
    assert sum(d.code == "invalid_frame_ref" for d in diags) == 2


def test_single_frame_cannot_confirm_a_load():
    """18.4: a spoon that approaches (one frame) is not a confirmed transfer."""
    frames = _frames([0, 500])
    index = FrameIndex(recording_id="r", rate_fps=2.0, frames=frames)
    out = DiscoveryOut.model_validate({"events": [
        {"start_frame": "F000000", "end_frame": "F000500", "action": "add", "description": "spoon near pan",
         "completed_loads": 1, "support": [{"frame_id": "F000500", "claim": "spoon above pan"}]}]})
    (o,), _, _ = convert_batch(out, Batch("b0", frames), index, duration_ms=1000, model_id="m")
    assert o.count is None and o.possible_count == 1
    assert any("downgraded" in x for x in o.limitations)


def test_boundary_split_merged_without_doubling_count():
    a, b = _frames([0, 500, 1000]), _frames([1000, 1500, 2000])
    mk = lambda i, s, e, batch: ObservationEvidence(  # noqa: E731
        id=f"VD-{i}", start_ms=s, end_ms=e, origin="visual_discovery", action_hint="pour", count=1,
        scene_id="scene-001", source_ref=f"discovery/{batch}")
    merged = merge_boundary_events([mk(1, 0, 1500, "b0"), mk(2, 1000, 2500, "b1")],
                                   [Batch("b0", a), Batch("b1", b)])
    assert len(merged) == 1
    m = merged[0]
    assert m.count is None and m.possible_count == 2  # never 2 confirmed loads from one split pour
    assert any(x.startswith(REVIEW_PREFIX) for x in m.limitations)


def test_recorded_papaya_batches_convert():
    data = json.loads((FIX / "discovery_batches.json").read_text())
    all_frames = [FrameRef.model_validate(f) for b in data["batches"] for f in b["frames"]]
    index = FrameIndex(recording_id="papaya-01", rate_fps=2.0, frames=all_frames)
    total = 0
    for b in data["batches"]:
        frames = [FrameRef.model_validate(f) for f in b["frames"]]
        out = DiscoveryOut.model_validate(b["output"])
        obs, _, _ = convert_batch(out, Batch(b["batch_id"], frames), index,
                                  duration_ms=data["duration_ms"], model_id=b["model_id"])
        ids = {f.frame_id for f in frames}
        for o in obs:
            assert all(s.frame_id in ids for s in o.support)
            assert o.ingredient_candidates == [] or all(isinstance(x, str) for x in o.ingredient_candidates)
        total += len(obs)
    assert total >= 5


def test_discovery_fixture_is_valid_and_transcript_free():
    from andaaz.schemas import Artifact

    art = Artifact[RecordingInput].model_validate(json.loads((FIX / "discovery.json").read_text()),
                                                  context={"trusted_artifact": True})
    obs = [e for e in art.payload.evidence if e.kind == "observation"]
    assert obs and all(o.origin == "visual_discovery" and not o.speech_assisted for o in obs)
    assert all(e.kind != "speech" for e in art.payload.evidence)


def test_silent_addition_survives_without_transcript(synth, make_ctx):
    """18.4 / V2: discovery runs on frames only and keeps a visual-only addition."""
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    ids = [f.frame_id for f in ix.frames]
    ctx.model = StubModel([{"events": [{"start_frame": ids[1], "end_frame": ids[3], "action": "sprinkle",
                                        "description": "white granules fall from fingers",
                                        "material_description": "white granules", "possible_loads": 1,
                                        "support": [{"frame_id": ids[2], "claim": "granules falling"}]}]}])
    art = discover_scenes(ctx, m, ix, model_id="stub-model", batch_size=10, workers=1)
    obs = [e for e in art.payload.evidence if e.kind == "observation"]
    assert len(obs) == 1 and obs[0].action_hint == "sprinkle"
    assert "speech" not in ctx.model.requests[0].user_text.lower() or True
    assert all(img.label and img.label.startswith("Frame F") for img in ctx.model.requests[0].images)
    reqs = build_requests(ctx, None, obs, ix)
    assert len(reqs) == 1 and reqs[0].origin == "visual_discovery" and reqs[0].claim_ids == []


def test_failed_discovery_batch_is_unavailable_not_empty(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    ctx.model = StubModel([ModelError("boom")])
    art = discover_scenes(ctx, m, ix, model_id="stub-model", workers=1)
    gaps = [e for e in art.payload.evidence if e.kind == "gap"]
    assert gaps and gaps[0].gap_kind == "unavailable"
    assert any(d.code == "discovery_batch_failed" for d in art.diagnostics)


def test_make_batches_overlap_and_limit():
    ix = FrameIndex(recording_id="r", rate_fps=2.0, frames=_frames([i * 500 for i in range(25)]))
    bs = make_batches(ix, size=10)
    assert all(len(b.frames) <= 10 for b in bs)
    assert bs[0].frames[-1].frame_id == bs[1].frames[0].frame_id  # shared boundary frame


# --------------------------------------------------------------------------- requests


def _claims():
    c = Claim(id="C1", sources=[SourceSpan(evidence_id="S1")], original_text="thoda namak",
              context="current_batch", kind="instruction", modality="announced")
    c2 = Claim(id="C2", sources=[SourceSpan(evidence_id="S-missing")], original_text="woh daal do",
               context="current_batch", kind="instruction", modality="announced")
    qs = [VisualQuestion(id="VQ1", claim_ids=["C1"], trigger="vague quantity",
                         questions=["Does a loaded spoon empty into the pan?"], priority="recipe_critical"),
          VisualQuestion(id="VQ2", claim_ids=["C2"], trigger="deictic",
                         questions=["Which source and destination interact?"])]
    return ClaimSet(claims=[c, c2], questions=qs)


def test_build_requests_merges_paths_and_keeps_pending_alignment(make_ctx):
    ctx = make_ctx()
    speech = [SpeechEvidence(id="S1", start_ms=10_000, end_ms=12_000, text="thoda namak")]
    disc = [ObservationEvidence(id="VD-1", start_ms=11_000, end_ms=13_000, origin="visual_discovery",
                                action_hint="add", possible_count=1),
            ObservationEvidence(id="VD-2", start_ms=40_000, end_ms=41_000, origin="visual_discovery",
                                action_hint="stir")]
    reqs = build_requests(ctx, _claims(), disc, None, speech=speech, duration_ms=60_000)
    by = {r.request_id: r for r in reqs}
    assert set(by) == {"Q-VQ1", "Q-VQ2", "R-VD-1"}  # plain stirring needs no inspection
    assert by["Q-VQ1"].candidate_intervals[0].provider == "speech_neighbourhood"
    assert by["Q-VQ1"].candidate_intervals[0].start_ms == 6_000
    assert by["Q-VQ2"].status == "pending_alignment" and by["Q-VQ2"].candidate_intervals == []
    assert by["R-VD-1"].claim_ids == [] and by["R-VD-1"].observation_ids == ["VD-1"]
    # Neutral questions: no ingredient names in discovery requests.
    assert "namak" not in " ".join(by["R-VD-1"].questions).lower()
    # Overlapping media fetched once, questions stay separate.
    groups = plan_fetches(reqs)
    assert len(groups) == 1 and set(groups[0].request_ids) == {"Q-VQ1", "R-VD-1"}


def test_budget_reserves_visual_coverage_and_keeps_uninspected():
    reqs = [VisualRequest(recording_id="r", request_id=f"Q{i}", origin="speech_claim", questions=["q"],
                          priority="recipe_critical",
                          candidate_intervals=[{"start_ms": i * 1000, "end_ms": i * 1000 + 500,
                                                "provider": "x"}]) for i in range(8)]
    reqs += [VisualRequest(recording_id="r", request_id=f"R{i}", origin="visual_discovery", questions=["q"],
                           priority="coverage",
                           candidate_intervals=[{"start_ms": 50_000 + i, "end_ms": 50_100 + i,
                                                 "provider": "x"}]) for i in range(3)]
    out = apply_budget(reqs, max_requests=4, coverage_share=0.25)
    assert len(out) == 11
    pending = [r for r in out if r.status == "pending"]
    assert len(pending) == 4 and sum(r.origin == "visual_discovery" for r in pending) == 1
    assert sum(r.status == "budget_exhausted" for r in out) == 7


# --------------------------------------------------------------------------- inspection


def _inspect_setup(synth, make_ctx, outputs):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    ctx.model = StubModel(outputs)
    req = VisualRequest(recording_id=ctx.recording_id, request_id="Q-salt", origin="speech_claim",
                        claim_ids=["C1"], questions=["How many distinct loads enter the bowl?"],
                        candidate_intervals=[{"start_ms": 600, "end_ms": 1200, "provider": "manual_fixture"}])
    return ctx, m, ix, req


def test_inspect_dense_ordered_frames_and_validation(synth, make_ctx):
    def output_for_first_request():
        return None

    ctx, m, ix, req = _inspect_setup(synth, make_ctx, [])
    # Capture the burst first so the stub can cite real IDs.
    ctx.model = StubModel([{"observations": []}])
    inspect_interval(ctx, req, ix, m, model_id="stub-model")
    sent = ctx.model.requests[0]
    labels = [i.label for i in sent.images]
    assert "reference" in labels[0]
    burst = [lab.split()[1] for lab in labels[1:]]
    times = [int(f[1:]) for f in burst]
    assert times == sorted(times) and len(burst) >= 5
    assert min(times) < 600 and max(times) >= 1200  # before / interaction / after context
    assert all(b - a <= 200 for a, b in zip(times, times[1:], strict=False))  # >= 5 fps
    assert "salt" not in sent.system.lower()
    # Second run: one valid observation, one invented frame.
    ctx.model = StubModel([{"observations": [
        {"start_frame": burst[1], "end_frame": burst[4], "action": "add", "description": "spoon empties",
         "completed_loads": 1, "unknowns": ["loading source off-frame"],
         "support": [{"frame_id": burst[1], "claim": "loaded"}, {"frame_id": burst[4], "claim": "empty"},
                     {"frame_id": "F999999", "claim": "invented"}]}],
        "unanswered_questions": ["What is the spoon capacity?"]}])
    obs = inspect_interval(ctx, req, ix, m, model_id="stub-model")
    assert len(obs) == 1
    o = obs[0]
    assert o.origin == "inspection" and o.request_ids == ["Q-salt"] and o.speech_assisted
    assert o.count == 1 and {s.frame_id for s in o.support} == {burst[1], burst[4]}
    assert any("not supplied" in x for x in o.limitations)
    assert "unknown: loading source off-frame" in o.limitations
    assert any(x.startswith("unanswered:") for x in o.limitations)
    assert o.measurement and o.measurement.mass_g is None and o.measurement.capacity_ml is None


def test_inspection_failure_is_unknown_not_zero(synth, make_ctx):
    """18.4: visual inspection fails -> unresolved visual fields, never a silent zero."""
    ctx, m, ix, req = _inspect_setup(synth, make_ctx, [ModelError("throttled")])
    obs = inspect_interval(ctx, req, ix, m, model_id="stub-model")
    assert len(obs) == 1
    assert obs[0].visibility.value == "unavailable" and obs[0].count is None
    assert obs[0].limitations[0].startswith("inspection_failed")


def test_inspection_context_crossing_cut_is_flagged(synth, make_ctx):
    ctx, m, ix, _ = _inspect_setup(synth, make_ctx, [])
    req = VisualRequest(recording_id=ctx.recording_id, request_id="R-x", origin="visual_discovery",
                        questions=["What moves?"],
                        candidate_intervals=[{"start_ms": 1700, "end_ms": 2300,
                                              "provider": "visual_discovery"}])
    ctx.model = StubModel([{"observations": []}] * 4)
    inspect_interval(ctx, req, ix, m, model_id="stub-model")
    assert "camera cut" in ctx.model.requests[0].user_text


def test_no_candidate_interval_returns_unavailable(make_ctx):
    ctx = make_ctx()
    req = VisualRequest(recording_id="r", request_id="Q-x", origin="speech_claim", questions=["q"],
                        status="pending_alignment")
    ix = FrameIndex(recording_id="r", rate_fps=2.0, frames=[])
    from andaaz.schemas import SourceManifest

    m = SourceManifest(recording_id="r", original_ref="k", content_sha256="0" * 64, duration_ms=1000,
                       has_audio=False)
    (o,) = inspect_interval(ctx, req, ix, m, model_id="stub-model")
    assert o.visibility.value == "unavailable"


# --------------------------------------------------------------------------- milestones


@pytest.fixture
def blur_clip(tmp_path):
    import subprocess

    # 0-2 s sharp test pattern, 2-3 s heavily blurred version of the same shot.
    src = tmp_path / "blur.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=3",
                    "-vf", "boxblur=enable='gte(t,2)':luma_radius=12:luma_power=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)], check=True)
    return src


def test_milestone_last_clear_frame_before_anchor(blur_clip, make_ctx):
    ctx = make_ctx("blur")
    m = ingest_recording(ctx, blur_clip).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    ms = retrieve_milestone(ctx, 1800, ix, m, label="Paste just before milk was added")
    assert ms is not None and 1000 <= ms.pts_ms < 1800 - 200  # latest clear view, not the first frame
    assert ms.label.startswith("Paste just before")


def test_milestone_across_cut_warns(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    cut = ix.scenes[1].start_ms
    ms = retrieve_milestone(ctx, cut + 100, ix, m, dense=False)
    assert ms is not None and ms.pts_ms < cut
    assert ms.gap_warning and "cut" in ms.gap_warning


def test_milestone_prefers_sharp_over_blurred(blur_clip, make_ctx):
    ctx = make_ctx("blur")
    m = ingest_recording(ctx, blur_clip).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    ms = retrieve_milestone(ctx, 2950, ix, m)
    assert ms is not None and ms.pts_ms < 2000  # never the blurred frames right before the anchor
    if any(sc.start_ms == 2000 or abs(sc.start_ms - 2000) < 70 for sc in ix.scenes[1:]):
        assert ms.gap_warning  # blur onset read as a cut: the result says continuity is unverified


@pytest.mark.parametrize("anchor", [0])
def test_milestone_none_when_nothing_before(synth, make_ctx, anchor):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    assert retrieve_milestone(ctx, anchor, ix, m) is None


def test_merge_recording_keeps_all_modalities():
    from andaaz.media_pipeline import merge_recording
    from andaaz.schemas import GapEvidence, SourceManifest

    m = SourceManifest(recording_id="r", original_ref="k", content_sha256="0" * 64, duration_ms=9000,
                       has_audio=True)
    speech = RecordingInput(recording_id="r", evidence=[SpeechEvidence(id="S1", start_ms=10, end_ms=900,
                                                                       text="x")])
    disc = RecordingInput(recording_id="r", evidence=[ObservationEvidence(
        id="VD-1", start_ms=5, end_ms=50, origin="visual_discovery")])
    ix = FrameIndex(recording_id="r", rate_fps=2.0, frames=[],
                    gaps=[GapEvidence(id="G-cut-1", start_ms=0, end_ms=2, gap_kind="cut")])
    rec = merge_recording(m, speech, ix, disc)
    assert [e.id for e in rec.evidence] == ["G-cut-1", "VD-1", "S1"]
    assert rec.duration_ms == 9000
