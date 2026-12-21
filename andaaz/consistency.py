"""Evidence checks at the graph and final recipe boundaries."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from andaaz import numwords
from andaaz.alignment.lexicon import INGREDIENT_SYNONYMS
from andaaz.extraction import hedge_word, preparation_verb
from andaaz.lexicon import FOODS
from andaaz.quantities import display_quantity
from andaaz.referring import argument_refers, can_name_ingredient, ingredient_name
from andaaz.render import _contains_word, _food_parts, _resolution, is_transfer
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
    OriginalWording,
    QApprox,
    QExact,
    QHouseholdCount,
    QInterval,
    QQualitative,
    QUnknown,
    RecipeOutput,
    RecipeStep,
    RecordingInput,
    SourceSpan,
    SpeechEvidence,
)


def _negative(c: Claim) -> bool:
    return c.kind == ClaimKind.prohibition or c.modality in {Modality.negated, Modality.prohibited}


def _spoken_measure(q: QQualitative, quote: str):
    """Recover a single quoted number and unit, never estimate a vague amount."""
    phrase = q.phrase.strip()
    if not phrase or phrase not in quote:
        return q
    hedge = hedge_word(phrase) or hedge_word(quote)
    bare = phrase.lower().replace(hedge, " ") if hedge else phrase
    words = [w for w in numwords.tokens(bare) if w not in {"के", "की", "का"}]
    if len(words) == 3 and words[0] in {"half", "quarter"} and words[1] == "a":
        words.pop(1)
    span = len(words) == 4 and words[1] in {"to", "से"}
    if (len(words) != 2 and not span) or words[0] in {"a", "an"}:
        return q
    values = numwords.candidate_values(words[0])
    if len(values) != 1:
        return q
    value = values.pop()
    unit = {
        "कप": "cup",
        "टीस्पून": "tsp",
        "टेबलस्पून": "tbsp",
        "चम्मच": "spoon",
        "chamach": "spoon",
        "spoons": "spoon",
        "cups": "cup",
    }.get(words[-1], words[-1])
    unit = numwords.canonical_metric_unit(unit) or unit
    if span and (unit == "spoon" or numwords.is_measure_unit(unit)):
        high = numwords.candidate_values(words[2])
        if len(high) == 1 and value < max(high):
            return QInterval(low=value, high=high.pop(), unit=unit, sources=q.sources)
        return q
    if unit == "spoon":
        return QHouseholdCount(
            value=value, unit=unit, qualifier="about" if hedge else None, sources=q.sources
        )
    if not numwords.is_measure_unit(unit):
        return q
    if hedge:
        return QApprox(value=value, unit=unit, qualifier="about", sources=q.sources)
    return QExact(value=value, unit=unit, sources=q.sources)


def guard_quantities(claims: ClaimSet, graph: ActionGraph) -> None:
    """Reject copied prohibitions before recovering explicit measurements in vague labels."""
    blocked = [
        (s, display_quantity(c.quantity))
        for c in claims.claims
        if _negative(c) and c.quantity
        for s in c.sources
    ]
    rejected = []
    refusals = [s for c in claims.claims if _negative(c) and not c.quantity for s in c.sources]
    recovered = {}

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
        # A trailing measure can be split off a refusal into the next clause.
        # A pronoun alone cannot establish a new owner for that measure.
        named = any(
            a.role in {"ingredient", "mixture", "portion"} and not argument_refers(a) and ingredient_name(a)
            for a in c.arguments
        )
        ambiguous = not named and all(
            any(
                t.evidence_id == s.evidence_id
                and (
                    overlaps(s, t)
                    or (
                        t.char_end is not None
                        and s.char_start is not None
                        and 0 <= s.char_start - t.char_end <= 1
                    )
                )
                for t in refusals
            )
            for s in c.sources
        )
        if ambiguous:
            rejected.extend((s, value) for s in c.sources)
        if ambiguous or all(any(overlaps(s, t) and value == v for t, v in blocked) for s in c.sources):
            c.quantity = None
        elif isinstance(c.quantity, QQualitative):
            old = c.quantity
            c.quantity = _spoken_measure(old, c.original_text)
            if c.quantity != old:
                recovered[(old.phrase, tuple(old.sources))] = c.quantity
    blocked.extend(rejected)
    by_id = {c.id: c for c in claims.claims}
    for action in graph.actions:
        supported = {
            display_quantity(c.quantity)
            for cid in action.claim_ids
            if (c := by_id.get(cid)) and c.quantity and not _negative(c)
        }
        for m in action.movements:
            if isinstance(m.amount, QQualitative):
                m.amount = recovered.get((m.amount.phrase, tuple(m.amount.sources)), m.amount)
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


def _following_name(
    step: RecipeStep | None,
    following: SpeechEvidence,
    foods: dict[str, str],
    recipe: RecipeOutput,
    refused: set[str],
):
    """Resolve an unnamed transfer followed immediately by a short naming fragment."""
    if not step or not re.fullmatch(
        r"(Add|Pour|Put|Sprinkle) (?:the ingredient \(not named\)|it|this)\.", step.beginner_wording
    ):
        return
    text = following.text.lower().strip(" .।,")
    if len(text.split()) > 6 or not (text in foods or re.match(r"^(?:ये|यह|वो|this is|that's|the) ", text)):
        return
    if re.search(r"नहीं|मत |डाल|कर |निकाल|\b(?:not|or|add|pour|remove|without)\b", text):
        return
    names = {name for word, name in foods.items() if _contains_word(text, word)}
    matches = [line for line in recipe.ingredients if line.name.lower() in names]
    if len(matches) != 1 or len(names) != 1 or names & refused or "(optional)" in matches[0].display:
        return
    line = matches[0]
    step.beginner_wording = f"{step.beginner_wording.split()[0]} the {line.name}."
    if not any(w.evidence_id == following.id for w in step.original_wording):
        step.original_wording.append(OriginalWording(evidence_id=following.id, text=following.text))
    step.unresolved = [
        u
        for u in step.unresolved
        if u not in {"The cook did not name what is added here.", "Ingredient not specified", "ingredient"}
    ]
    _link(step, line, [w.evidence_id for w in step.original_wording])


def _mentioned_foods(text: str) -> set[str]:
    found = set(_food_parts(text))
    found.update(en for word, (_, en) in FOODS.items() if _contains_word(text, word))
    for alias, name in INGREDIENT_SYNONYMS.items():
        if (_contains_word(text, alias) or _contains_word(text, name)) and not any(
            _contains_word(part, name) for part in found
        ):
            found.add(name)
    return found


@dataclass(frozen=True)
class Preparation:
    mixture: str
    cue: SpeechEvidence
    verb: str


def preparation_plans(
    recording: RecordingInput, claims: ClaimSet, graph: ActionGraph
) -> dict[str, Preparation]:
    """Link a measured component to a later mixture transfer before rendering."""
    speech = {e.id: e for e in recording.evidence if isinstance(e, SpeechEvidence)}
    active = {
        c.id: c
        for c in claims.claims
        if c.context == ClaimContext.current_batch
        and not _negative(c)
        and c.modality not in {Modality.optional, Modality.conditional, Modality.unclear}
    }
    # Include locally named ingredients even if the shared food lexicon lacks them.
    local_names = {
        ingredient_name(a).lower()
        for c in active.values()
        for a in c.arguments
        if a.role == "ingredient" and not argument_refers(a) and ingredient_name(a)
    }
    plans = {}
    for action in graph.actions:
        if not is_transfer(action.predicate) or action.execution_status == "negated":
            continue
        group = [active[i] for i in action.claim_ids if i in active]
        mixtures = {
            (a.normalized, s.evidence_id)
            for c in group
            for a in c.arguments
            if a.role == "mixture" and a.normalized and not a.referring
            for s in c.sources
            if s.evidence_id in speech and len(a.normalized.split()) >= 2
        }
        if len(mixtures) != 1:
            continue
        mixture, end = mixtures.pop()
        parts = set(_food_parts(mixture))
        parts.update(
            n
            for n in sorted(local_names, key=len, reverse=True)
            if _contains_word(mixture, n) and n != mixture and not any(_contains_word(p, n) for p in parts)
        )
        if len(parts) != 2:
            continue
        starts = [
            s.evidence_id
            for c in group
            if c.quantity
            and c.quantity.kind in {"approximate", "exact", "household_count", "interval"}
            and any(a.role == "ingredient" and not a.referring and a.normalized in parts for a in c.arguments)
            for s in c.sources
            if s.evidence_id in speech
        ]
        if len(starts) != 1:
            continue
        left, right = speech[starts[0]], speech[end]
        cues = [
            e
            for e in speech.values()
            if left.start_ms < e.start_ms < right.start_ms
            and left.speaker == e.speaker == right.speaker
            and preparation_verb(e.text)
        ]
        if len(cues) != 1:
            continue
        cue = cues[0]
        verb = preparation_verb(cue.text)
        evidence = [c for c in active.values() if any(s.evidence_id == cue.id for s in c.sources)]
        # A minority reading can supply the operation, never override contrary material evidence.
        if not (
            claims.preparation_candidates.get(cue.id) == verb
            or any(c.predicate == verb or is_transfer(c.predicate or "") for c in evidence)
        ):
            continue
        named = {
            a.normalized
            for c in evidence
            for a in c.arguments
            if a.role == "ingredient" and a.normalized and not argument_refers(a) and ingredient_name(a)
        }
        named.update(_mentioned_foods(cue.text))
        if named - parts:
            continue
        plans[action.id] = Preparation(mixture, cue, verb)
    return plans


def prepare_drafts(plans: dict[str, Preparation], claims: ClaimSet, recipe: RecipeOutput) -> None:
    for step in list(recipe.steps):
        if step.status != "required" or len(step.action_ids) != 1:
            continue
        plan = plans.get(step.action_ids[0])
        if plan:
            cue = OriginalWording(evidence_id=plan.cue.id, text=plan.cue.text)
            _restore_preparation(
                step, plan.mixture, recipe.ingredients, claims.claims, cue, recipe.steps, plan.verb
            )


def _restore_preparation(
    step: RecipeStep,
    mixture: str,
    lines: list[IngredientLine],
    claims: list[Claim],
    cue: OriginalWording | None = None,
    steps: list[RecipeStep] | None = None,
    planned_verb: str | None = None,
):
    """Expand a bare mixture addition only when its own evidence includes a preparation verb."""
    parts = [line for line in lines if _contains_word(mixture, line.name)]
    if len(parts) != 2 or not re.fullmatch(r"Add (?:[^.!?]|[.](?=\d))+[.]?", step.beginner_wording):
        return
    wording = step.original_wording + (
        [cue] if cue and not any(w.evidence_id == cue.evidence_id for w in step.original_wording) else []
    )
    text = " ".join(w.text for w in wording)
    operation = planned_verb or preparation_verb(text)
    if not operation:
        return
    # The late fallback must not associate a different mixture with this transfer either.
    for w in wording:
        if preparation_verb(w.text) and _mentioned_foods(w.text) - {line.name for line in parts}:
            return
    verb = operation.capitalize()
    ids = [w.evidence_id for w in wording]
    measured = [
        (line, c.quantity)
        for line in parts
        for c in claims
        if not _negative(c)
        and c.context == ClaimContext.current_batch
        and c.quantity
        and c.quantity.kind in {"exact", "approximate", "household_count", "interval"}
        and any(s.evidence_id in ids for s in c.sources)
        and any(a.role == "ingredient" and a.normalized == line.name and not a.referring for a in c.arguments)
    ]
    if len(measured) > 1:
        return
    base, amount = measured[0] if measured else (parts[1], None)
    other = next(line for line in parts if line != base)
    target = step.beginner_wording[4:].rstrip(".")
    if target not in {
        mixture,
        f"the {mixture}",
        f"the {other.name}" if planned_verb else mixture,
        f"the {other.name} and {base.name}",
        f"the {base.name} and {other.name}",
        f"the {base.name}",
        f"{display_quantity(amount)} of {base.name}" if amount else base.name,
    }:
        return
    if any(u.quantity.kind != "unknown" and u.name != base.name for u in step.ingredients):
        return
    portion = f"{display_quantity(amount)} of {base.name}" if amount else f"the {base.name}"
    if verb == "Dissolve" and mixture.endswith(base.name):
        instruction = f"Dissolve the {other.name} in {portion}."
    else:
        endpoint = " until dissolved" if verb == "Dissolve" else ""
        instruction = f"Mix the {other.name} with {portion}{endpoint}."
    # Reuse an existing preparation linked to the same speech instead of
    # synthesizing a second one. Keep each step's own action IDs and replay.
    linked = [
        s
        for s in steps or []
        if s is not step
        and s.branch_group_id == step.branch_group_id
        and s.status == "required"
        and s.execution_status != "negated"
        and s.beginner_wording.startswith(verb + " ")
        and any(w.evidence_id in ids for w in s.original_wording)
    ]
    if linked:
        prep = linked[0]
        if (
            len(linked) != 1
            or prep.beginner_wording != f"{verb} the mixture."
            or abs(prep.order - step.order) != 1
            or prep.ingredients
            or step.id in prep.prerequisites
        ):
            return
        if prep.order > step.order:
            i, j = steps.index(step), steps.index(prep)
            steps[i], steps[j] = prep, step
            prep.order, step.order = step.order, prep.order
        prep.original_wording.extend(w for w in wording if w not in prep.original_wording)
        amounts = [msg for msg in step.unresolved if msg.startswith("Amount of ")]
        prep.unresolved.extend(amounts)
        step.unresolved = [msg for msg in step.unresolved if msg not in amounts]
        step.beginner_wording = "Add the mixture."
        prep.beginner_wording = instruction
        prep.ingredients, step.ingredients = step.ingredients, []
        for use in prep.ingredients:
            key = f"quantity:{use.batch_id}"
            if key in step.field_evidence:
                prep.field_evidence[key] = step.field_evidence.pop(key)
        step = prep
    else:
        step.original_wording = wording
        step.beginner_wording = f"{instruction} Add the mixture."
    for u in step.ingredients:
        if u.name == mixture:
            step.field_evidence.pop(f"quantity:{u.batch_id}", None)
    step.ingredients = [u for u in step.ingredients if u.name != mixture]
    step.unresolved = [msg for msg in step.unresolved if msg != f"Amount of {mixture} not stated."]
    for line in parts:
        _link(step, line, ids)
    if not amount:
        return
    use = next(u for u in step.ingredients if u.batch_id == base.batch_id)
    use.quantity = amount
    use.display = display_quantity(amount)
    use.provenance = "spoken"
    use.resolution = _resolution(amount, bool(step.replay), bool(step.stop_condition))
    use.evidence_ids = list(amount.sources)
    step.field_evidence[f"quantity:{base.batch_id}"] = list(amount.sources)


def check_ingredient_uses(recording: RecordingInput, claims: ClaimSet, recipe: RecipeOutput) -> None:
    """Restore only explicitly supported uses. Surface other missing instructions for review."""
    invalid = {line.batch_id for line in recipe.ingredients if not can_name_ingredient(line.name)}
    recipe.ingredients = [line for line in recipe.ingredients if line.batch_id not in invalid]
    for step in recipe.steps:
        for use in list(step.ingredients):
            if use.batch_id in invalid or not can_name_ingredient(use.name):
                step.ingredients.remove(use)
                step.field_evidence.pop(f"quantity:{use.batch_id}", None)
                # A named vessel's contents are a valid transfer object, not a new food.
                ids = {w.evidence_id for w in step.original_wording}
                contents = {
                    a.normalized
                    for c in claims.claims
                    if not _negative(c)
                    and c.context == ClaimContext.current_batch
                    and is_transfer(c.predicate or "")
                    and any(s.evidence_id in ids for s in c.sources)
                    for a in c.arguments
                    if a.role in {"ingredient", "mixture", "portion"}
                    and re.fullmatch(r"contents of (?:the )?[\w -]+", a.normalized or "", re.I)
                }
                if (
                    len(contents) == 1
                    and not step.ingredients
                    and step.status == "required"
                    and step.execution_status != "negated"
                    and "contents" in use.name.lower()
                    and _contains_word(step.beginner_wording, use.name)
                    and re.fullmatch(r"(?:Add|Transfer|Pour) [^.!?]+[.]?", step.beginner_wording)
                    and use.quantity.kind in {"unknown", "qualitative"}
                ):
                    material = next(iter(contents))
                    step.beginner_wording = re.sub(
                        re.escape(use.name) + r"(?:\s*\([^)]*amount not specified\))?",
                        material,
                        step.beginner_wording,
                        count=1,
                        flags=re.I,
                    )
                    step.unresolved = [msg for msg in step.unresolved if use.name not in msg]
                    continue
                step.unresolved.append("Ingredient identity needs review.")
                if _contains_word(step.beginner_wording, use.name):
                    step.beginner_wording = "Check the ingredient and action in the recording."
    steps = [s for s in recipe.steps if s.status == "required" and s.execution_status != "negated"]
    by_source = {w.evidence_id: s for s in steps for w in s.original_wording}
    refused = {(a.normalized or a.text).lower() for c in claims.claims if _negative(c) for a in c.arguments}
    # A speaker can end a segment on a noun and start the next one with the verb.
    foods = {**INGREDIENT_SYNONYMS, **{en: en for en in INGREDIENT_SYNONYMS.values()}}
    foods.update({alias: en for word, (roman, en) in FOODS.items() for alias in (word, roman, en)})
    for claim in claims.claims:
        for arg in claim.arguments:
            if arg.role == "ingredient" and arg.normalized and not arg.referring and ingredient_name(arg):
                foods.setdefault(arg.text.lower(), arg.normalized.lower())
    speech = sorted(
        (e for e in recording.evidence if isinstance(e, SpeechEvidence)), key=lambda e: e.start_ms
    )
    for left, right in pairwise(speech):
        step = by_source.get(right.id)
        gap = right.start_ms - left.end_ms
        if gap > 2000:
            continue
        # A direct identification can also be an immediate answer from a second speaker.
        if left.speaker == right.speaker or (
            0 <= gap <= 1000 and re.match(r"^(ये|यह|this is) ", right.text, re.I)
        ):
            _following_name(by_source.get(left.id), right, foods, recipe, refused)
        if not step or left.speaker != right.speaker:
            continue
        text = left.text.lower().strip().rstrip(",，")
        tail = max((w for w in foods if text == w or text.endswith(" " + w)), key=len, default="")
        name = foods.get(tail)
        if not can_name_ingredient(name) or name in refused:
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

    # An unnamed action can split a preparation across two steps. Only borrow
    # its words inside the same speaker's existing mixture evidence interval.
    preparation_cues = {}
    positions = {e.id: i for i, e in enumerate(speech)}
    for index, step in enumerate(steps):
        if "the ingredient (not named)" not in step.beginner_wording:
            continue
        if index and len(step.original_wording) == 1 and not step.ingredients:
            prev = steps[index - 1]
            cue = step.original_wording[0]
            pos = positions.get(cue.evidence_id)
            bounds = [positions[w.evidence_id] for w in prev.original_wording if w.evidence_id in positions]
            if (
                pos is not None
                and bounds
                and min(bounds) < pos < max(bounds)
                and prev.branch_group_id == step.branch_group_id
                and all(s.speaker == speech[pos].speaker for s in speech[min(bounds) : max(bounds) + 1])
                and re.search(r"घोल|मिला|मिक्स|\b(?:dissolv|mix|whisk|blend)", cue.text, re.I)
            ):
                preparation_cues[prev.id] = cue
        step.beginner_wording = re.sub(
            r"[^.!?]*the ingredient \(not named\)[^.!?]*[.!?]?",
            " Check which ingredient the cook adds here.",
            step.beginner_wording,
        ).strip()
        step.unresolved.append("Ingredient identity needs review.")

    # One span may support both preparation and transfer. Select the addition
    # explicitly instead of letting the last step overwrite the first.
    for c in claims.claims:
        if _negative(c) or c.context != ClaimContext.current_batch or not is_transfer(c.predicate or ""):
            continue
        for a in c.arguments:
            if a.role != "mixture" or not a.normalized or a.referring:
                continue
            ids = {source.evidence_id for source in c.sources}
            targets = [
                s
                for s in steps
                if s.beginner_wording.startswith("Add ")
                and any(w.evidence_id in ids for w in s.original_wording)
            ]
            if len(targets) == 1:
                target = targets[0]
                _restore_preparation(
                    target,
                    a.normalized,
                    recipe.ingredients,
                    claims.claims,
                    preparation_cues.get(target.id),
                    recipe.steps,
                )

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
