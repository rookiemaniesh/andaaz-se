"""Ingredient curation: ingredient lines are real ingredients, once each.

Applied to the reconciled graph, before replay:

- a referring label ("उसी", "it all") is never an entity: it is folded into what it refers to, or
  dropped;
- the dish itself ("coconut laddu", "papaya halwa") and composites ("milk with custard powder",
  "custard powder milk") are mixtures: shown in steps, never ingredient lines;
- verb or participle phrases ("कूट के", "crushed") and removed parts ("inside part", the seeds
  scooped out) are not ingredients;
- spellings of one ingredient ("coconut", "raw coconut", "coconut shavings") merge into one line
  with the preparation kept as a note, unless each has its own stated amount.
"""

from __future__ import annotations

import json
import re

from andaaz.referring import can_name_ingredient
from andaaz.schemas import Action, Entity, EntityKind, ExecutionStatus, QuantityRole

INGREDIENT = {EntityKind.ingredient_batch, EntityKind.portion}
PREP_WORDS = {
    "raw",
    "fresh",
    "dried",
    "dry",
    "desiccated",
    "grated",
    "shavings",
    "shaving",
    "shredded",
    "powder",
    "powdered",
    "pieces",
    "piece",
    "crushed",
    "chopped",
    "sliced",
    "diced",
    "whole",
    "ground",
    "roasted",
    "melted",
    "pods",
    "seeds",
    "flakes",
    "paste",
    "pulp",
    "mashed",
    "boiled",
    "cut",
    "peeled",
    "warm",
    "hot",
    "cold",
    "full-fat",
    "fruit",
    "ripe",
    "small",
    "big",
    "large",
    "fine",
    "coarse",
}
# Used to distinguish a removed part from the whole food in a multi-object action.
PART_LABELS = {
    "inside part",
    "middle part",
    "inner part",
    "seeds",
    "seed",
    "peel",
    "skin",
    "core",
    "stem",
    "stalk",
    "husk",
    "shell",
    "rind",
    "pit",
    "stone",
    "inside",
    "middle",
}
PARTICIPLE_TAIL = {"के", "कर", "करके", "हुआ", "हुए", "हुई", "ke", "kar", "karke", "hua", "hue", "hui"}
REMOVAL = {"remove", "discard", "throw", "throw away", "scoop out", "take out seeds", "deseed", "peel off"}


def removal_targets(predicate: str | None, labels: dict[str, str]) -> set[str]:
    """Identify removed objects while keeping the parent in 'remove the pit from the fruit'."""
    from andaaz.render import base_phrase

    verb = base_phrase((predicate or "").lower().replace("_", " "))
    if verb not in REMOVAL and verb != "take out":
        return set()
    parts = {key for key, label in labels.items() if set(label.lower().split()) & PART_LABELS}
    if parts or verb in {"take out", "deseed"}:
        return parts
    return set(labels) if len(labels) == 1 or verb in {"discard", "throw away"} else set()


_TOK = re.compile(r"[\w\u0900-\u097F-]+")


def _toks(label: str) -> list[str]:
    return [t.lower() for t in _TOK.findall(label)]


RESULT_WORDS = {"ball", "balls", "dough", "batter", "mixture", "mix", "बॉल", "बॉल्स", "गोले"}


LOOKS = {
    "white",
    "brown",
    "yellow",
    "orange",
    "red",
    "green",
    "golden",
    "dark",
    "light",
    "pale",
    "creamy",
    "thick",
    "thin",
    "granules",
    "granular",
    "paste",
    "liquid",
    "material",
    "substance",
    "pieces",
    "flakes",
    "mixture",
    "food",
    "small",
    "of",
    "yellow-orange",
    "orange-yellow",
    "reddish-brown",
    "powder",
}


def is_appearance(label: str) -> bool:
    """ "white granules", "thick yellow paste": what it looks like, not what it is."""
    toks = _toks(label)
    return bool(toks) and all(t in LOOKS for t in toks)


def is_dish(label: str, dish_words: set[str]) -> bool:
    """The dish, or a form the dish takes while it is made ("balls", "dough")."""
    return any(t in dish_words or t in RESULT_WORDS for t in _toks(label))


IDLE_VERBS = {"go", "come", "see", "look", "watch", "show", "tell", "say", "start", "begin", "let's go"}
CONNECTOR_WORDS = {"with", "and", "plus", "mixed", "in", "of"}
PLACE_WORDS = {"in", "on", "inside", "from", "at", "to", "into", "onto"}
IRREGULAR_PARTICIPLES = {"stuck", "left", "kept", "put", "held", "spilt", "spilled", "lying"}
CLAUSE_WORDS = {"है", "हैं", "हुआ", "हुई", "हुए", "था", "थी", "थे", "रहा", "रही", "रहे", "जो", "जितना"}


def is_participle(label: str) -> bool:
    toks = _toks(label)
    if not toks:
        return False
    if toks[-1] in PARTICIPLE_TAIL:
        return True
    if CLAUSE_WORDS & set(toks):  # "जो भी जार में लगा हुआ है": a clause, not a name
        return True
    if len(toks) >= 2 and toks[0].isascii() and toks[1] in PLACE_WORDS and (
        toks[0].endswith(("ed", "ing")) or toks[0] in IRREGULAR_PARTICIPLES
    ):
        return True  # "stuck in jar", "left in the pan": where something is, not what it is
    return len(toks) == 1 and toks[0].isascii() and toks[0].endswith("ed") and toks[0] not in {"seed"}


def is_composite(label: str, others: list[str]) -> bool:
    low = label.lower()
    if re.search(r"\b(with|and|plus|mixed)\b|&|\+|वाला|वाली|वाले|मिला", low):
        return True
    inside = [o for o in others if o and o.lower() != low and re.search(rf"\b{re.escape(o.lower())}\b", low)]
    if len(inside) >= 2:
        return True
    # "custard powder milk": another ingredient plus words that are not a preparation of it
    rest = [t for t in _toks(low) if inside and t not in _toks(inside[0]) and t not in PREP_WORDS]
    return bool(inside) and len(rest) >= 1 and all(t.isascii() for t in rest)


def _base(label: str) -> tuple[str, ...]:
    return tuple(t for t in _toks(label) if t not in PREP_WORDS)


def curate(
    actions: list[Action], entities: list[Entity], dish_words: set[str], diag, claims: dict | None = None
) -> list[Entity]:
    dish_words = {w.lower() for w in dish_words}
    ing = [e for e in entities if e.kind in INGREDIENT]
    labels = [e.label for e in ing]
    remap: dict[str, str | None] = {}
    notes: dict[str, list[str]] = {}

    # Resolve discarded parts before merging their names with the parent ingredient.
    names = {e.id: e.label for e in ing}
    removed: set[str] = set()
    used: set[str] = set()
    for action in actions:
        if action.execution_status == ExecutionStatus.negated:
            continue
        inputs = set(action.input_entity_ids) | {m.batch_ref for m in action.movements}
        targets = removal_targets(action.predicate, {i: names[i] for i in inputs if i in names})
        removed.update(targets)
        used.update(inputs - targets)

    def output_only(e: Entity) -> bool:
        made = any(e.id in a.output_entity_ids for a in actions)
        used = any(
            e.id in a.input_entity_ids or any(m.batch_ref == e.id for m in a.movements) for a in actions
        )
        return made and not used

    # "white granules" whose raw terms carry the cook's word ("dried coconut shavings"): use her word
    for e in ing:
        if is_appearance(e.label):
            spoken = next((t for t in e.raw_terms if t.strip() and not is_appearance(t)), None)
            if spoken:
                diag("curation.named_from_speech", f"'{e.label}' is the spoken '{spoken}'", [e.id])
                e.label = spoken.strip()
    labels = [e.label for e in ing]
    components: list[Entity] = []
    for e in ing:
        why = None
        if not can_name_ingredient(e.label):
            why = "referring words are not a name"
            remap[e.id] = None
        elif is_dish(e.label, dish_words):
            why = "the dish itself is the result, not an ingredient"
            e.kind = EntityKind.mixture
        elif e.id not in used and (e.id in removed or e.label.strip().lower() in PART_LABELS):
            why = "a part that is removed, not an ingredient"
            e.kind = EntityKind.material_version
        elif is_composite(e.label, labels):
            why = "a combination of ingredients is a mixture"
            e.kind = EntityKind.mixture
            components.append(e)
        elif is_participle(e.label):
            why = "a preparation word, not an ingredient"
            remap[e.id] = None
        elif output_only(e):
            why = "made in this recipe (an output), not an ingredient"
            e.kind = EntityKind.mixture
        if why:
            diag("curation.not_an_ingredient", f"'{e.label}': {why}", [e.id])

    # "custard powder milk": the spoken component that is not otherwise listed is an ingredient
    known = {t for x in ing if x not in components for t in _toks(x.label)}
    # a combination named only in the narration ("कस्टर्ड पाउडर वाला दूध") and never made an entity
    for a in actions:
        for cid in a.claim_ids:
            c = (claims or {}).get(cid)
            for x in c.arguments if c else []:
                if x.role not in {"ingredient", "mixture"} or x.referring or not x.normalized:
                    continue
                if not re.search(r"वाला|वाली|वाले|मिला|\bwith\b|\band\b", f"{x.text} {x.normalized}"):
                    continue
                if not (set(_toks(x.normalized)) & known):
                    continue
                if any(m.label == x.normalized for m in components):
                    continue
                mix = Entity(
                    id=f"{a.id}:mix",
                    kind=EntityKind.mixture,
                    label=x.normalized,
                    sources=[s.evidence_id for s in c.sources],
                )
                entities.append(mix)
                a.input_entity_ids.append(mix.id)
                components.append(mix)
    for mix in components:
        # the named parts that are already ingredients go into the step that adds the combination
        parts = [
            x
            for x in ing
            if x not in components
            and x.id not in remap
            and _toks(x.label)
            and set(_toks(x.label)) <= set(_toks(mix.label))
        ]
        for a in actions:
            if mix.id in a.input_entity_ids or any(m.batch_ref == mix.id for m in a.movements):
                a.input_entity_ids.extend(p.id for p in parts if p.id not in a.input_entity_ids)
        known_here = {t for p in parts for t in _toks(p.label)}
        rest = [
            t
            for t in _toks(mix.label)
            if t not in known and t not in known_here and t not in PREP_WORDS and t not in CONNECTOR_WORDS
        ]
        if not rest or not all(t.isascii() and t.isalpha() for t in rest) or len(rest) > 3:
            continue
        label = " ".join(rest)
        new = Entity(
            id=f"{mix.id}:part", kind=EntityKind.ingredient_batch, label=label, sources=list(mix.sources)
        )
        entities.append(new)
        known.update(rest)
        for a in actions:
            if mix.id in a.input_entity_ids or any(m.batch_ref == mix.id for m in a.movements):
                a.input_entity_ids.append(new.id)
        diag("curation.component_listed", f"'{label}' is named inside '{mix.label}'", [mix.id, new.id])

    # a seen addition whose step names the ingredient ("कस्टर्ड पाउडर वाला दूध" while white granules go
    # in): the seen amount belongs to the named ingredient that no other step adds
    said = {
        t
        for c in (claims or {}).values()
        for x in c.arguments
        if not x.referring
        for t in _toks(f"{x.text} {x.normalized or ''}")
    }
    by_id = {e.id: e for e in entities}
    if claims:
        for a in actions:
            moved = [by_id[m.batch_ref] for m in a.movements if m.batch_ref in by_id]
            if not moved or any(set(_toks(e.label)) <= said for e in moved):
                continue
            named = [
                by_id[i]
                for i in a.input_entity_ids
                if i in by_id
                and by_id[i].kind in INGREDIENT
                and by_id[i].id not in remap
                and not any(m.batch_ref == i for b in actions for m in b.movements)
            ]
            if len(named) != 1 or len(moved) != 1:
                continue
            for m in a.movements:
                m.batch_ref = named[0].id
            diag(
                "curation.seen_is_named",
                f"seen '{moved[0].label}' is the named '{named[0].label}' of this step",
                [moved[0].id, named[0].id],
            )

    # merge spellings of one ingredient, keeping the preparation as a note
    stocked = {
        m.batch_ref
        for a in actions
        for m in a.movements
        if m.role in {QuantityRole.starting_stock, QuantityRole.declared_total} and m.amount.kind != "unknown"
    }
    live = [e for e in entities if e.kind in INGREDIENT and e.id not in remap]
    groups: dict[tuple[str, ...], list[Entity]] = {}
    for e in live:
        b = _base(e.label)
        if b:
            groups.setdefault(b, []).append(e)
    for base, members in groups.items():
        if len(members) < 2 or sum(1 for m in members if m.id in stocked) > 1:
            continue
        keep = min(members, key=lambda m: (len(_toks(m.label)), m.id not in stocked, m.id))
        if _base(keep.label) != tuple(_toks(keep.label)):
            keep.label = " ".join(base)  # "raw coconut" + "coconut shavings" -> "coconut"
        for m in members:
            extra = [t for t in _toks(m.label) if t in PREP_WORDS]
            if extra:
                notes.setdefault(keep.id, []).append(" ".join(extra))
            if m is not keep:
                remap[m.id] = keep.id
                keep.raw_terms = sorted({*keep.raw_terms, m.label, *m.raw_terms})
                keep.sources = list(dict.fromkeys([*keep.sources, *m.sources]))
                diag(
                    "curation.merged",
                    f"'{m.label}' is the same ingredient as '{keep.label}'",
                    [m.id, keep.id],
                )
    for eid, ns in notes.items():
        ent = next(e for e in entities if e.id == eid)
        prep = sorted(set(ns))
        if ent.preparation_state:
            prep = sorted({ent.preparation_state, *prep})
        ent.preparation_state = ", ".join(prep)[:80] or None

    if remap:
        _apply(actions, remap)
    return [e for e in entities if e.id not in remap]


def _apply(actions: list[Action], remap: dict[str, str | None]) -> None:
    for a in actions:
        data = a.model_dump(mode="json")
        data["input_entity_ids"] = list(
            dict.fromkeys(r for x in data["input_entity_ids"] if (r := remap.get(x, x)) is not None)
        )
        data["output_entity_ids"] = list(
            dict.fromkeys(r for x in data["output_entity_ids"] if (r := remap.get(x, x)) is not None)
        )
        if data.get("destination_id") in remap:
            data["destination_id"] = remap[data["destination_id"]]
        data["movements"] = [
            m for m in data["movements"] if remap.get(m["batch_ref"], m["batch_ref"]) is not None
        ]
        text = json.dumps(data, ensure_ascii=False)
        for old, new in remap.items():
            if new is not None:
                text = text.replace(json.dumps(old), json.dumps(new))
        fresh = Action.model_validate(json.loads(text), context={"trusted_artifact": True})
        for k in Action.model_fields:
            setattr(a, k, getattr(fresh, k))
