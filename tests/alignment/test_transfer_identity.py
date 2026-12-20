"""An observed pour and an identified ingredient are separate facts."""

import pytest

from andaaz.alignment.index import RecordingIndex
from andaaz.alignment.verify import _ingredient_field, close_intentions
from andaaz.render import render_recipe
from andaaz.resolution import RGraph, build_graph
from andaaz.schemas import (
    Argument,
    Association,
    Claim,
    ClaimSet,
    ObservationEvidence,
    PendingIntention,
    SourceSpan,
)
from tests.understanding.helpers import make_ctx, speech_recording


def mention(sid, name, modality):
    return Claim(
        id=f"c{sid}",
        sources=[SourceSpan(evidence_id=sid)],
        original_text=name,
        kind="action_mention",
        predicate="pour",
        context="current_batch",
        modality=modality,
        arguments=[Argument(role="ingredient", text=name, normalized=name)],
    )


def pour(labels):
    return ObservationEvidence(
        id="V",
        start_ms=2700,
        end_ms=3600,
        action_hint="pour",
        material_description="yellow liquid",
        source_track="cup",
        target_track="pot",
        visibility="clear",
        ingredient_candidates=labels,
    )


@pytest.mark.parametrize(
    ("labels", "expected"), [([], "negated"), (["oil", "ghee"], "negated"), (["oil"], "observed")]
)
def test_later_refusal_only_cancels_an_unconfirmed_pour(tmp_path, labels, expected):
    rec = speech_recording("I will pour oil", "like this", "no more oil")
    rec.evidence.append(pour(labels))
    claims = [mention("S1", "oil", "announced"), mention("S3", "oil", "negated")]
    idx = RecordingIndex(rec, claims)
    field, _ = _ingredient_field(idx, idx.visual["V"], idx.claim_records["cS1"])
    link = Association(
        association_id="link",
        claim_ids=["cS1"],
        observation_ids=["V"],
        relation="demonstrates_transfer",
        status="supported",
        visual_interval_ms=(2700, 3600),
        unresolved=[] if field.status == "supported" else ["ingredient"],
    )
    intention = close_intentions(idx, [PendingIntention(claim_id="cS1")], [link])[0]
    assert intention.status == ("fulfilled" if expected == "observed" else "cancelled")
    proposal = RGraph.model_validate(
        {
            "entities": [{"local_id": "e", "kind": "ingredient_batch", "label": "oil"}],
            "occurrences": [
                {
                    "local_id": "a",
                    "predicate": "pour",
                    "claim_ids": ["cS1"],
                    "observation_ids": ["V"],
                    "execution_status": "observed",
                    "input_local_ids": ["e"],
                }
            ],
        }
    )
    graph, _ = build_graph(rec, ClaimSet(claims=claims), [link], proposal)
    assert graph.actions[0].execution_status == expected
    ctx = make_ctx(tmp_path, None, rec.recording_id)
    recipe = render_recipe(ctx, rec, ClaimSet(claims=claims), graph, None, [link]).payload
    assert ("oil" in {i.name for i in recipe.ingredients}) == (expected == "observed")


def test_refusing_more_does_not_erase_an_earlier_spoken_addition(tmp_path):
    rec = speech_recording("I poured vinegar", "I won't add more vinegar")
    claims = ClaimSet(
        claims=[mention("S1", "vinegar", "reported_completed"), mention("S2", "vinegar", "negated")]
    )
    proposal = RGraph.model_validate(
        {
            "occurrences": [
                {
                    "local_id": "a",
                    "predicate": "pour",
                    "claim_ids": ["cS1"],
                    "execution_status": "reported_completed",
                }
            ]
        }
    )
    graph, _ = build_graph(rec, claims, [], proposal)
    ctx = make_ctx(tmp_path, None, rec.recording_id)
    recipe = render_recipe(ctx, rec, claims, graph, None, []).payload
    assert [line.name for line in recipe.ingredients] == ["vinegar"]


def test_closer_named_addition_outweighs_distant_lookalike():
    rec = speech_recording("I poured oil", "now pouring ghee")
    rec.evidence.append(pour([]))
    claims = [mention("S1", "oil", "reported_completed"), mention("S2", "ghee", "reported_completed")]
    idx = RecordingIndex(rec, claims)
    distant, _ = _ingredient_field(idx, idx.visual["V"], idx.claim_records["cS1"])
    near, _ = _ingredient_field(idx, idx.visual["V"], idx.claim_records["cS2"])
    assert distant.status == "unresolved"
    assert near.status == "supported"
