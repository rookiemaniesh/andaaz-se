"""Replay the recorded live Bedrock run on halwa-01 (tests/fixtures/model_responses) offline.

The recorded responses are keyed by request fingerprint. If a prompt or the Pass 1 claim format
changes, re-record with ``scripts/run_understanding.py --mode bedrock``; until then this test skips.
"""

from __future__ import annotations

import pytest

from andaaz.extraction import extract_claims
from andaaz.model import FixtureClient
from andaaz.render import render_recipe
from andaaz.resolution import resolve_graph

from .helpers import FIXTURES, load_associations, load_recording, make_ctx


def test_recorded_live_run_on_halwa(tmp_path):
    client = FixtureClient(FIXTURES / "model_responses")
    ctx = make_ctx(tmp_path, client)
    recording = load_recording()
    claims = extract_claims(ctx, recording)
    if claims.payload.failed_spans:
        pytest.skip("no recorded extraction response for the current prompt; re-record live")
    associations = load_associations()
    graph = resolve_graph(ctx, recording, claims.payload, associations)
    if any(d.code == "resolution.failed" for d in graph.diagnostics):
        pytest.skip("no recorded resolution response for the current claims; re-record live")
    recipe = render_recipe(ctx, recording, claims.payload, graph.payload, None, associations).payload

    by_ev = {c.sources[0].evidence_id: c for c in claims.payload.claims}
    assert by_ev["S2"].quantity.kind == "household_count" and by_ev["S2"].quantity.value == 2
    assert by_ev["S5"].quantity.kind == "exact" and by_ev["S5"].quantity.value == 100
    assert by_ev["S4"].scope.temporal == "now" and by_ev["S4"].scope.negated

    texts = [s.beginner_wording for s in recipe.steps]
    assert texts[0] == "Set aside 100 g of ghee for this batch."
    assert any("2 spoonfuls of ghee" in t and "capacity is unknown" in t for t in texts)
    assert any("until the rawness reduces" in t and "Keep sugar out at this stage." in t for t in texts)
    # "Baaki aakhir mein" must be either a planned step or a visible open issue, never silently lost
    rest_step = any("rest of" in t and "plan" in t for t in texts)
    rest_issue = any(i.subject_id == by_ev["S6"].id for i in recipe.open_issues)
    assert rest_step or rest_issue
