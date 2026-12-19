"""Baselines on identical inputs reproduce the qualitative failures in plan 25.1 and 31.2."""

from andaaz.alignment import baselines as B
from andaaz.alignment.run import pipeline_prediction
from andaaz.alignment.verify import verify

from .conftest import load_case, no_new_evidence

FIXTURES = ("halwa", "kheer", "soup", "chaat", "pickle", "water")


def pipeline(ctx, case):
    return pipeline_prediction(
        verify(ctx, case.recording, case.claims, context=case.context, inspector=no_new_evidence)
    )


def totals(ctx):
    out = {}
    for name in FIXTURES:
        case = load_case(name)
        gold = case.expected["links"]
        preds = {
            "pipeline": pipeline(ctx, case),
            "nearest_midpoint": B.nearest_midpoint(case.recording, case.claims, case.context),
            "fixed_window_5s": B.fixed_window(case.recording, case.claims, case.context),
            "guarded_proxy": B.guarded_proxy(case.recording, case.claims, case.context),
        }
        for m, p in preds.items():
            s = B.score(p, gold)
            t = out.setdefault(m, B.Score())
            for f in ("eligible", "correct", "wrong", "missed", "open_total", "open_kept", "open_forced"):
                setattr(t, f, getattr(t, f) + getattr(s, f))
    return out


def test_comparison_on_identical_inputs(ctx):
    t = totals(ctx)
    p, n, w, g = t["pipeline"], t["nearest_midpoint"], t["fixed_window_5s"], t["guarded_proxy"]
    assert p.eligible == n.eligible == w.eligible == g.eligible
    assert p.wrong == 0 and p.open_forced == 0 and p.correct == p.eligible
    assert n.open_forced == n.open_total and n.missed == 0  # always forces a clip
    assert n.correct < p.correct and w.correct < p.correct
    assert g.open_forced >= 1  # the false cardamom association


def test_nearest_midpoint_misses_rice_and_forces_open_cases():
    case = load_case("kheer")
    pred = B.nearest_midpoint(case.recording, case.claims)
    assert pred["C-rice"] != "V-rice" and pred["C-cardamom"] is not None and pred["C-soak"] is not None


def test_window_availability_is_only_candidate_recall():
    case = load_case("kheer")
    gold = {c: o for c, o in case.expected["links"].items() if o}
    hit5, total = B.window_availability(case.recording, case.claims, gold, 5000)
    hit20, _ = B.window_availability(case.recording, case.claims, gold, 20000)
    assert hit5 < hit20 <= total


def test_guarded_proxy_reuses_the_unclear_sprinkle_when_targets_are_removed(ctx):
    case = load_case("kheer")
    assert B.guarded_proxy(case.recording, case.claims)["C-cardamom"] == "V-sprinkle"
    substitutions = pipeline_subs = 0
    for claim, target in case.expected["links"].items():
        if target is None:
            continue
        reduced = case.without(target)
        if B.guarded_proxy(reduced.recording, reduced.claims).get(claim) == "V-sprinkle":
            substitutions += 1
        pipeline_subs += pipeline(ctx, reduced).get(claim) is not None
    assert substitutions == 5 and pipeline_subs == 0


def test_pointing_proxy_ties_on_white_powders_and_overlap_breaks_them():
    case = load_case("chaat")
    gold = case.expected["links"]
    plain = B.score(B.guarded_proxy(case.recording, case.claims), gold)
    timed = B.score(B.guarded_proxy(case.recording, case.claims, overlap_tiebreak=True), gold)
    assert (plain.correct, plain.missed) == (6, 2) and timed.correct == 8


def test_stage_filter_baseline_propagates_a_swapped_label(ctx):
    case = load_case("pickle")
    case = case.replace_obs("V-salt1", phase="final").replace_obs("V-salt2", phase="marinate")
    proxy = B.guarded_proxy(case.recording, case.claims, case.context)
    assert proxy["C-salt1"] == "V-salt2" and proxy["C-salt2"] == "V-salt1"  # both wrong
    pipe = pipeline(ctx, case)
    assert pipe["C-salt1"] == "V-salt1" and pipe["C-salt2"] != "V-salt1"
