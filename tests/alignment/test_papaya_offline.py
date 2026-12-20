"""Papaya replays offline from recorded model responses; alignment supplies the supported clip."""
import json
import re
from pathlib import Path
from unittest.mock import patch

from andaaz.media_pipeline import merge_recording
from andaaz.model import FixtureClient
from andaaz.pipeline import run_text_pipeline
from andaaz.runtime import LocalStore, RunContext
from andaaz.schemas import FrameIndex, LinkStatus, RecordingInput, SourceManifest

FIX = Path(__file__).parents[1] / "fixtures" / "papaya-01"


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_papaya_steps_get_supported_clips_offline(tmp_path):
    speech = RecordingInput.model_validate(_load("speech.json")["payload"])
    disc = RecordingInput.model_validate(_load("discovery.json")["payload"])
    raw = _load("manifest.json")
    man = SourceManifest.model_validate(raw.get("payload", raw))
    rec = merge_recording(
        man,
        speech,
        FrameIndex(recording_id=man.recording_id, rate_fps=2.0, frames=[]),
        disc,
        title="Papaya ka halwa",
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
        res = run_text_pipeline(ctx, rec)
    recipe = res.recipe.payload
    assert recipe.model_dump(mode="json") == _load("recipe.json")
    assoc = {a.association_id: a for a in res.alignment.payload.associations}
    clips = [c for s in recipe.steps for c in s.replay]
    assert clips and all(assoc[c.association_id].status == LinkStatus.supported for c in clips)
    assert "sugar" not in {line.name for line in recipe.ingredients}
    assert not any(s.beginner_wording.startswith("Add the sugar") for s in recipe.steps)
    assert any("Do not add" in s.beginner_wording and "sugar" in s.beginner_wording for s in recipe.steps)
    assert all("VD-125500-b027-0" not in clip.evidence_ids for clip in clips)
    assert any("ingredient unconfirmed" in clip.label for clip in clips)


def test_papaya_recipe_passes_the_output_guards():
    from andaaz.render import grammar_issues

    recipe = _load("recipe.json")
    words = [s["beginner_wording"] for s in recipe["steps"]]
    # 1. no vessel or tool is ever added as an ingredient
    assert not any(w.startswith(("Add the pan", "Add pan", "Add the jar", "Add the spoon")) for w in words)
    # 2. the milk step is there, with an amount and never an invented weight
    assert any(re.match(r"Add (about |\d).* milk\b", w) and " g " not in w for w in words)
    # 3. ingredients the cook names appear as ingredient lines, quantity-unresolved if need be
    names = {i["name"] for i in recipe["ingredients"]}
    assert not any({"seed", "seeds", "peel"} & set(name.lower().split()) for name in names)
    assert {"papaya", "milk", "custard powder", "cardamom powder", "batasha", "ghee"} <= names
    assert any("custard powder" in w and "milk" in w for w in words)
    assert not names & {"pan", "jar", "spoon", "water", "everything", "it all"}
    # 4. imperative base forms, no template slips, one standing "do not add water"
    assert not [w for w in words if grammar_issues(w)]
    assert words.count("Do not add water.") == 1
