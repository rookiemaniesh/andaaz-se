"""Names come from words: camera-only materials never become ingredient lines; titles never None."""

import json
from pathlib import Path
from unittest.mock import patch

from andaaz.media_pipeline import merge_recording
from andaaz.model import FixtureClient
from andaaz.pipeline import run_text_pipeline
from andaaz.render import recipe_title, render_recipe
from andaaz.runtime import LocalStore, RunContext
from andaaz.schemas import (
    Action,
    Entity,
    ExecutionStatus,
    FrameIndex,
    Movement,
    ObservationEvidence,
    QuantityRole,
    QUnknown,
    RecordingInput,
    SourceManifest,
)

FIX = Path(__file__).parents[1] / "fixtures" / "papaya-01"


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _papaya(tmp_path, title=None):
    speech = RecordingInput.model_validate(_load("speech.json")["payload"])
    disc = RecordingInput.model_validate(_load("discovery.json")["payload"])
    raw = _load("manifest.json")
    man = SourceManifest.model_validate(raw.get("payload", raw))
    rec = merge_recording(
        man, speech, FrameIndex(recording_id=man.recording_id, rate_fps=2.0, frames=[]), disc, title=title
    )
    ctx = RunContext(
        recording_id=rec.recording_id,
        run_id="t",
        store=LocalStore(tmp_path),
        model=FixtureClient(FIX / "model_responses"),
        offline=True,
    )
    # Replay the exact prompt used to record the frozen model responses.
    with patch("andaaz.extraction.PROMPT_VERSION", "v3"):
        return ctx, rec, run_text_pipeline(ctx, rec)


def test_uploaded_recording_without_title_gets_one_from_the_narration(tmp_path):
    _, _, res = _papaya(tmp_path, title=None)
    assert res.recipe.payload.title == "Papaya ka halwa (papaya halwa)"


def test_title_fallbacks():
    empty = RecordingInput(recording_id="r", evidence=[])
    assert recipe_title(empty, []) == "Untitled recipe"
    assert recipe_title(empty.model_copy(update={"title": "  "}), ["ghee"]) == "Ghee recipe"
    gajar = empty.model_copy(update={"title": "Gajar halwa"})
    assert recipe_title(gajar, ["ghee"]) == "Gajar halwa (carrot halwa)"
    assert recipe_title(empty.model_copy(update={"title": "नारियल के लड्डू recipe"}), []) == (
        "Nariyal ke laddoo (coconut laddoo)"
    )


def test_camera_only_materials_are_step_details_and_open_issues_not_ingredients(tmp_path):
    ctx, rec, res = _papaya(tmp_path, title="Papaya ka halwa")
    graph = res.graph.payload
    rid = rec.recording_id
    seen = [
        ObservationEvidence(id="VX-1", start_ms=72000, end_ms=74000, material_description="yellow paste"),
        ObservationEvidence(
            id="VX-2", start_ms=75000, end_ms=77000, material_description="yellow-orange egg"
        ),
    ]
    rec = rec.model_copy(update={"evidence": [*rec.evidence, *seen]})
    ents, acts = [], []
    for n, (label, ev) in enumerate(
        (("yellow paste", "VX-1"), ("yellow-orange egg", "VX-2"), ("cardamom pods", "VX-2")), 1
    ):
        eid = f"{rid}:seen-{n}"
        ents.append(Entity(id=eid, kind="ingredient_batch", label=label, sources=[ev]))
        aid = f"{rid}:act:{ev}:add-{n}"
        acts.append(
            Action(
                id=aid,
                predicate="add",
                evidence_ids=[ev],
                execution_status=ExecutionStatus.observed,
                execution_basis=["observed"],
                input_entity_ids=[eid],
                event_bounds_ms=(72000 + n, 74000),
                movements=[
                    Movement(
                        id=f"{aid}:m1",
                        batch_ref=eid,
                        role=QuantityRole.use,
                        amount=QUnknown(reason="not stated"),
                        evidence_ids=[ev],
                    )
                ],
            )
        )
    graph = graph.model_copy(
        update={"entities": [*graph.entities, *ents], "actions": [*graph.actions, *acts]}
    )
    recipe = render_recipe(ctx, rec, res.claims.payload, graph, None, []).payload

    names = [i.name for i in recipe.ingredients]
    assert {"papaya", "milk", "custard powder", "batasha"} <= set(names)  # spoken ones stay
    assert not set(names) & {"yellow paste", "yellow-orange egg", "cardamom pods"}
    text = " ".join(s.beginner_wording for s in recipe.steps)
    assert "Add the yellow paste (unnamed in narration)" in text
    assert "egg" not in text and "cardamom pods" not in text and "Add the unnamed material" in text
    unidentified = [i for i in recipe.open_issues if i.id.startswith("render:unidentified:")]
    # two materials seen in the same moment give one question, not two
    assert len(unidentified) == 1 and "at 1:12" in unidentified[0].description
