"""Evidence checks at the graph and final recipe boundaries."""

from __future__ import annotations

import re
from itertools import pairwise

from andaaz.alignment.lexicon import INGREDIENT_SYNONYMS
from andaaz.lexicon import FOODS
from andaaz.quantities import display_quantity
from andaaz.render import _contains_word, is_transfer
from andaaz.schemas import (
    ActionGraph,
    Claim,
    ClaimContext,
    ClaimKind,
    ClaimSet,
    IngredientLine,
    IngredientUse,
    Modality,
    OpenIssue,
    QUnknown,
    RecipeOutput,
    RecipeStep,
    RecordingInput,
    SourceSpan,
    SpeechEvidence,
)


def _negative(c: Claim) -> bool:
    return c.kind == ClaimKind.prohibition or c.modality in {Modality.negated, Modality.prohibited}


def guard_quantities(claims: ClaimSet, graph: ActionGraph) -> None:
    """A measure copied from a prohibition is not evidence for a neighbouring action."""
    blocked = [
        (s, display_quantity(c.quantity))
        for c in claims.claims
        if _negative(c) and c.quantity
        for s in c.sources
    ]
    if not blocked:
        return

    def overlaps(s: SourceSpan, t: SourceSpan) -> bool:
        return s.evidence_id == t.evidence_id and not (
            s.char_end is not None
            and t.char_start is not None
            and s.char_end <= t.char_start
            or t.char_end is not None
            and s.char_start is not None
            and t.char_end <= s.char_start
        )

    for c in claims.claims:
        if not c.quantity or _negative(c):
            continue
        value = display_quantity(c.quantity)
        if all(any(overlaps(s, t) and value == v for t, v in blocked) for s in c.sources):
            c.quantity = None
    by_id = {c.id: c for c in claims.claims}
    for action in graph.actions:
        supported = {
            display_quantity(c.quantity)
            for cid in action.claim_ids
            if (c := by_id.get(cid)) and c.quantity and not _negative(c)
        }
        for m in action.movements:
            value = display_quantity(m.amount)
            sources = m.amount.sources or action.evidence_ids
            if (
                value not in supported
                and sources
                and all(any(t.evidence_id == sid and v == value for t, v in blocked) for sid in sources)
            ):
                m.amount = QUnknown(reason="amount belongs to a prohibition")


def _link(step: RecipeStep, line: IngredientLine, ids: list[str]) -> None:
    if not any(u.batch_id == line.batch_id for u in step.ingredients):
        step.ingredients.append(
            IngredientUse(
                batch_id=line.batch_id,
                name=line.name,
                quantity=QUnknown(reason="amount not stated"),
                display="",
                provenance="unresolved",
                evidence_ids=ids,
            )
        )


def check_ingredient_uses(recording: RecordingInput, claims: ClaimSet, recipe: RecipeOutput) -> None:
    """Restore only explicitly supported uses. Surface other missing instructions for review."""
    steps = [s for s in recipe.steps if s.status == "required" and s.execution_status != "negated"]
    by_source = {w.evidence_id: s for s in steps for w in s.original_wording}
    refused = {(a.normalized or a.text).lower() for c in claims.claims if _negative(c) for a in c.arguments}
    # A speaker can end a segment on a noun and start the next one with the verb.
    foods = {**INGREDIENT_SYNONYMS, **{en: en for en in INGREDIENT_SYNONYMS.values()}}
    foods.update({alias: en for word, (roman, en) in FOODS.items() for alias in (word, roman, en)})
    for claim in claims.claims:
        for arg in claim.arguments:
            if arg.role == "ingredient" and arg.normalized and not arg.referring:
                foods.setdefault(arg.text.lower(), arg.normalized.lower())
    speech = sorted(
        (e for e in recording.evidence if isinstance(e, SpeechEvidence)), key=lambda e: e.start_ms
    )
    for left, right in pairwise(speech):
        step = by_source.get(right.id)
        if not step or left.speaker != right.speaker or right.start_ms - left.end_ms > 2000:
            continue
        text = left.text.lower().strip().rstrip(",，")
        tail = max((w for w in foods if text == w or text.endswith(" " + w)), key=len, default="")
        name = foods.get(tail)
        if not name or name in refused:
            continue
        if re.search(
            r"नहीं|मत |निकाल|हटा|फेंक|\b(?:not|no|never|without|instead|remove|discard|skip)\b",
            re.split(r"[।.!?,]| और | and ", text)[-1] + " " + right.text,
            re.I,
        ):
            continue
        if not re.search(r"डाल|मिला|छिड़क|\b(?:add|pour|sprinkle)\b", right.text, re.I):
            continue
        if any(_contains_word(right.text, word) for word in foods):
            continue
        existing = next((i for i in recipe.ingredients if _contains_word(i.name, name)), None)
        if existing and (
            "(optional)" in existing.display
            or any(_contains_word(s.beginner_wording, existing.name) for s in steps)
        ):
            continue
        if not any(
            c.context == ClaimContext.current_batch
            and c.modality in {Modality.announced, Modality.reported_completed, Modality.observed}
            and not _negative(c)
            and not any(a.role == "ingredient" and not a.referring for a in c.arguments)
            and is_transfer(c.predicate or "")
            and any(s.evidence_id == right.id for s in c.sources)
            for c in claims.claims
        ):
            continue
        ids = [left.id, right.id]
        line = existing or IngredientLine(
            batch_id=f"{recipe.recording_id}:spoken:{left.id}",
            name=name,
            raw_terms=[tail],
            total=QUnknown(reason="amount not stated"),
            display="",
            provenance="derived",
            evidence_ids=ids,
            notes=["Name and addition heard in consecutive speech segments."],
        )
        if not existing:
            recipe.ingredients.append(line)
        if re.match(r"^(Add|Pour|Sprinkle|Put) (it|this)\b", step.beginner_wording):
            step.beginner_wording = re.sub(
                r"\b(it|this)\b", f"the {line.name}", step.beginner_wording, count=1
            )
        elif not _contains_word(step.beginner_wording, line.name):
            step.beginner_wording = f"Add the {line.name}. {step.beginner_wording}"
        _link(step, line, ids)

    for line in recipe.ingredients:
        if "(optional)" in line.display or any(
            _contains_word(s.beginner_wording, line.name)
            or any(u.batch_id == line.batch_id for u in s.ingredients)
            for s in steps
        ):
            continue
        # A measured component may have displaced the rest of a named mixture in the instruction.
        for c in claims.claims:
            if _negative(c) or c.context != ClaimContext.current_batch or not is_transfer(c.predicate or ""):
                continue
            ids = [s.evidence_id for s in c.sources]
            step = next((by_source[i] for i in ids if i in by_source), None)
            if not step or not re.fullmatch(
                r"(Add|Pour|Put) (?:[^.!?]|[.](?=\d))+[.]?", step.beginner_wording
            ):
                continue
            mixtures = [a.normalized for a in c.arguments if a.role == "mixture" and a.normalized]
            if any(
                u.name != line.name
                and _contains_word(mix, line.name)
                and _contains_word(mix, u.name)
                and step.beginner_wording.rstrip(".").lower().endswith(u.name.lower())
                for mix in mixtures
                for u in step.ingredients
            ):
                addition = step.beginner_wording.rstrip(".")
                step.beginner_wording = f"{addition} mixed with the {line.name}."
                _link(step, line, ids)
                break
        else:
            recipe.open_issues.append(
                OpenIssue(
                    id=f"{line.batch_id}:usage",
                    subject_id=line.batch_id,
                    field="usage",
                    description=f"Check when to use {line.name}. No matching instruction was found.",
                    evidence_ids=line.evidence_ids,
                )
            )
