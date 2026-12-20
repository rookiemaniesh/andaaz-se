"""Render a beginner recipe from claims, the occurrence graph, the ledger and verified associations.

Wording is template-based. Protected values (quantities, timing) are inserted from structured
fields through placeholders, so no number is ever written by a model. An optional wording pass may
rephrase the templates; it is accepted only if every placeholder, negation, condition, sequence word
and number survives unchanged, otherwise the template is kept (plan sections 8 and 15).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from decimal import Decimal

from andaaz.curation import is_participle
from andaaz.extraction import QUALIFIER_KINDS
from andaaz.model import ModelError, ModelRequest
from andaaz.prompts import load_prompt
from andaaz.quantities import display_quantity, is_exact
from andaaz.referring import argument_refers, can_name_ingredient, ingredient_name
from andaaz.runtime import RunContext
from andaaz.schemas import (
    Action,
    ActionGraph,
    Argument,
    Artifact,
    Association,
    AssociationRelation,
    Claim,
    ClaimContext,
    ClaimKind,
    ClaimSet,
    ClipRef,
    Diagnostic,
    DisplayedTextEvidence,
    EdgeType,
    Entity,
    ExecutionStatus,
    ExprAdd,
    ExprQuantity,
    ExprRef,
    ExprRemainder,
    ExprScale,
    ExprSub,
    ExprUnresolved,
    GapEvidence,
    HistoryEntry,
    IngredientLine,
    IngredientUse,
    LedgerResult,
    LinkStatus,
    Modality,
    Movement,
    ObservationEvidence,
    OpenIssue,
    OriginalWording,
    QuantityResolution,
    QuantityRole,
    QUnknown,
    RecipeOutput,
    RecipeStep,
    RecordingInput,
    SensoryCue,
    Severity,
    SourceIndexEntry,
    SpeechEvidence,
    Stage,
    Strict,
)

WORDING_PROMPT = "wording"
_METRIC = {"g", "kg", "mg", "ml", "l"}
_FRACTION_WORDS = {
    Decimal("0.5"): "half",
    Decimal("0.25"): "a quarter",
    Decimal("0.75"): "three quarters",
    Decimal("2"): "twice",
    Decimal("1"): "all",
}


# ---------------------------------------------------------------------------
# Quantities: the engine's ``display_quantity`` renders values; batch references get names here
# ---------------------------------------------------------------------------


def _num(d: Decimal) -> str:
    return format(d.normalize(), "f")


def format_quantity(q, labels: dict[str, str] | None = None, totals: dict[str, str] | None = None) -> str:
    """``display_quantity`` with batch IDs replaced by names (``totals`` = opening amount text)."""
    labels = labels or {}
    totals = totals or {}
    if q.kind == "relative":
        return _format_expr(q.expr, labels, totals)
    text = display_quantity(q)
    qualifier = getattr(q, "qualifier", None)
    if qualifier and qualifier.lower() not in text.lower():
        text += f", “{qualifier}”"  # keep the cook's own hedge word (lagbhag)
    return text


def _batch_phrase(batch_ref: str, labels: dict[str, str], totals: dict[str, str]) -> str:
    label = labels.get(batch_ref, "batch")
    total = totals.get(batch_ref)
    return f"the original {total} of {label}" if total else f"the {label}"


def _format_expr(expr, labels: dict[str, str], totals: dict[str, str]) -> str:
    if isinstance(expr, ExprRemainder):
        return f"the rest of {_batch_phrase(expr.batch_ref, labels, totals)}"
    if isinstance(expr, ExprRef):
        if expr.version in {"before_action", "current"}:
            return f"what remains of the {labels.get(expr.batch_ref, 'batch')}"
        if expr.version == "after_action":
            return f"what is left of the {labels.get(expr.batch_ref, 'batch')} afterwards"
        return _batch_phrase(expr.batch_ref, labels, totals)
    if isinstance(expr, ExprScale):
        word = _FRACTION_WORDS.get(expr.factor.normalize())
        inner = _format_expr(expr.operand, labels, totals)
        if word == "twice":
            return f"twice {inner}"
        if word:
            return f"{word} of {inner}"
        return f"{_num(expr.factor)} × {inner}"
    if isinstance(expr, ExprQuantity):
        return display_quantity(expr.quantity)
    if isinstance(expr, ExprAdd):
        return " plus ".join(_format_expr(o, labels, totals) for o in expr.operands)
    if isinstance(expr, ExprSub):
        return f"{_format_expr(expr.left, labels, totals)} minus {_format_expr(expr.right, labels, totals)}"
    if isinstance(expr, ExprUnresolved):
        note = (expr.note or "").split(":", 1)[-1].strip()
        return f"an amount relative to {note}" if note else "an amount relative to an unstated reference"
    return "amount not stated"


def _resolution(q, has_clip: bool, has_cue: bool) -> QuantityResolution:
    k = q.kind
    absolute = "unresolved"
    household = "not_applicable"
    if k in {"exact", "approximate", "interval", "lower_bound", "upper_bound"} and q.unit.lower() in _METRIC:
        absolute = "resolved"
    if k == "household_count":
        household = "resolved"
        if q.verified_capacity is not None:
            absolute = "resolved"
    if k in {"exact", "approximate", "household_count", "interval"} or k == "relative":
        status = "actionable"
    elif k in {"qualitative", "condition"}:
        status = "usable_with_reference" if (has_clip or has_cue or k == "condition") else "partial"
    else:
        status = "unresolved"
    return QuantityResolution(
        absolute_measurement=absolute,
        household_measurement=household,
        visual_reference="available" if has_clip else "unavailable",
        target_condition="stated" if has_cue else "not_stated",
        instructional_status=status,
    )


def _provenance(q, evidence: dict) -> str:
    if q.kind == "unknown":
        return "unresolved"
    if q.kind == "relative":
        return "derived"
    kinds = {getattr(evidence.get(s), "kind", None) for s in q.sources}
    if "speech" in kinds:
        return "spoken"
    if "displayed_text" in kinds:
        return "printed"
    if "observation" in kinds:
        return "observed"
    return "unresolved"


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


class _Template:
    """Beginner wording with protected values held behind ``[[Qn]]`` placeholders."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.tail: list[str] = []
        self.values: dict[str, str] = {}

    def protect(self, value: str) -> str:
        key = f"[[Q{len(self.values) + 1}]]"
        self.values[key] = value
        return key

    def add(self, sentence: str, *, tail: bool = False) -> None:
        s = sentence.strip()
        if s:
            (self.tail if tail else self.parts).append(s if s.endswith((".", "!", "?")) else s + ".")

    @property
    def masked(self) -> str:
        return " ".join(self.parts + self.tail)

    def fill(self, text: str | None = None) -> str:
        out = self.masked if text is None else text
        for k, v in self.values.items():
            out = out.replace(k, v)
        return out


def _strip_lead(text: str, *words: str) -> str:
    """Drop a leading connective the template already supplies ("if", "until", "when")."""
    pattern = r"^\s*(?:" + "|".join(words) + r")\s+"
    return re.sub(pattern, "", text, flags=re.I).strip()


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


_KEEP_ING = {"bring", "sing", "string", "ring", "swing", "spring", "sling", "wring"}
_IRREGULAR = {
    "put": "put",
    "added": "add",
    "made": "make",
    "took": "take",
    "gave": "give",
    "fried": "fry",
    "ground": "grind",
    "kept": "keep",
    "cut": "cut",
    "mixed": "mix",
    "poured": "pour",
    "stirred": "stir",
}
TRANSFER_VERBS = {
    "add",
    "pour",
    "put",
    "transfer",
    "drop",
    "sprinkle",
    "tip",
    "mix in",
    "fold in",
    "daal",
    "dalo",
}


def base_form(word: str) -> str:
    """Imperative base form of an English verb: "adding" -> "add", "stirring" -> "stir"."""
    w = word.strip()
    low = w.lower()
    if low in _IRREGULAR:
        return _IRREGULAR[low]
    if low.endswith("ing") and len(low) > 4 and low not in _KEEP_ING:
        stem = low[:-3]
        if len(stem) > 3 and stem[-1] == stem[-2] and stem[-1] in "bdgmnprt":
            stem = stem[:-1]  # stirr -> stir, chopp -> chop (add stays add)
        elif re.search(r"(^|[^aeiou])[aeiou][cksvz]$", stem) or stem.endswith(("dg", "rg", "ag")):
            stem += "e"  # mak -> make, us -> use, slic -> slice, judg -> judge
        return stem
    if low.endswith("ed") and len(low) > 4:
        stem = low[:-2]
        if stem[-1] == stem[-2] and stem[-1] in "bdgmnprt" and not stem.endswith("dd"):
            stem = stem[:-1]
        return stem
    return low


def base_phrase(phrase: str) -> str:
    """Base form of a phrase's leading verb: "adding water" -> "add water"."""
    parts = phrase.strip().split(" ", 1)
    if not parts[0]:
        return phrase
    head = base_form(parts[0])
    return head if len(parts) == 1 else f"{head} {parts[1]}"


def _verb(predicate: str) -> str:
    p = base_phrase(predicate.strip().lower().replace("_", " "))
    return {"saute": "Sauté", "sauté": "Sauté"}.get(p, _cap(p))


def is_transfer(predicate: str) -> bool:
    return base_phrase(predicate.strip().lower()) in TRANSFER_VERBS


# Common template slips; a step that trips one is reported (render.grammar) so it never ships unseen.
_GRAMMAR_CHECKS = [
    (re.compile(r"\b(do not|don't|never)\s+\w+ing\b", re.I), "negated gerund"),
    (re.compile(r"\b(\w+)\s+\1\b", re.I), "repeated word"),
    (
        re.compile(
            r"\b(add|pour|put|transfer)\s+(the\s+)?(pan|pot|kadhai|kadai|wok|bowl|jar|spoon|vessel|plate|"
            r"ladle|spatula|stirrer|container|tool|cooker|tawa)\b(?!\s+of)",
            re.I,
        ),
        "vessel as ingredient",
    ),
    (re.compile(r"^(Add|Pour|Put|Transfer|Take|Remove|Grind|Crush)\s*\.", re.I), "verb without object"),
    (re.compile(r"\bthe (everything|all|it|this|these|those)\b", re.I), "article before pronoun"),
    (re.compile(r"\.\.|\s[,.]"), "punctuation"),
]


_NO_ARTICLE = (
    "everything",
    "all ",
    "contents",
    "it ",
    "this ",
    "these ",
    "those ",
    "some ",
    "the ",
    "a ",
    "an ",
)


def noun_phrase(label: str) -> str:
    """ "the sugar", but "everything in the jar" and "some milk" keep their own determiner."""
    low = label.lower()
    return (
        label if low.startswith(_NO_ARTICLE) or low in {"it", "this", "everything", "all"} else f"the {label}"
    )


def grammar_issues(text: str) -> list[str]:
    return [name for rx, name in _GRAMMAR_CHECKS if rx.search(text)]


def _timing_phrase(claims: list[Claim]) -> str | None:
    for c in claims:
        target = (c.scope.relation_target or "").strip()
        if target:
            lowered = target.lower()
            if lowered.startswith(
                ("at ", "after ", "before ", "when ", "once ", "during ", "towards ", "in ", "by ")
            ):
                return target
            return f"(timing: {target})"
    return None


def _transfer_object(c: Claim) -> str | None:
    # A description can be useful in an instruction without naming a new food.
    for arg in c.arguments:
        if arg.role == "ingredient" and re.match(r"^contents of ", arg.normalized or "", re.I):
            return arg.normalized
    return _ingredient_word(c)


def _ingredient_word(c: Claim) -> str | None:
    for a in c.arguments:
        if a.role != "ingredient":
            continue
        if name := ingredient_name(a):
            return name
    return None


POINTED = "the ingredient the cook points to (not named)"
IDLE_VERBS = {
    "go",
    "come",
    "see",
    "look",
    "watch",
    "show",
    "tell",
    "say",
    "start",
    "begin",
    "present",
    "display",
}


_ABSTRACT = re.compile(r"\s+(flavou?r|taste|aroma|smell|colou?r|essence)$", re.I)
_UNNAMED = re.compile(r"\(not named\)|\(unnamed|unnamed material", re.I)
_PART_NAMES = {
    "inside part": "soft middle",
    "middle part": "soft middle",
    "whole middle part": "soft middle",
    "inner part": "soft middle",
    "core": "soft middle",
    "seed": "seeds",
    "seeds": "seeds",
    "peel": "peel",
    "skin": "peel",
}
MELTING = {"jaggery", "gur", "ghee", "butter", "sugar", "chocolate", "batasha", "cheese"}


def _tidy_objects(objects: list[str]) -> list[str]:
    """Drop abstract nouns ("cardamom flavor" is the cardamom), repeats, and all but one unnamed mention."""
    out: list[str] = []
    seen: set[str] = set()
    from andaaz.curation import is_participle

    for o in objects:
        o = _ABSTRACT.sub("", o)
        key = re.sub(r"^(the|some)\s+", "", o.lower()).strip()
        if key in seen or (len(objects) > 1 and is_participle(key)):
            continue  # "the stuck in jar" says where something is, not what it is
        seen.add(key)
        out.append(o)
    named = [o for o in out if not _UNNAMED.search(o)]
    unnamed = [o for o in out if _UNNAMED.search(o)]
    return named or unnamed[:1]


def _removed_parts(mentions: list[Claim], inputs: list[Entity]) -> list[str]:
    words = [
        (x.normalized or "").strip().lower()
        for c in mentions
        for x in c.arguments
        if x.role in {"ingredient", "portion", "source"} and not argument_refers(x)
    ] + [e.label.strip().lower() for e in inputs]
    words = [_PART_NAMES.get(w, "soft middle" if w in {"inside", "middle", "inner"} else w) for w in words]
    said = " ".join(c.original_text for c in mentions)
    if re.search(r"दाना|दाने|बीज|\bbeej\b|\bdaana\b|\bseeds?\b", said, re.I):
        words.insert(0, "seeds")  # "जो दाना दिख रहा है वो निकाल दे रही हूँ"
    if re.search(r"अंदर|बीच|\bandar\b|\bbeech\b|\binside\b|\bmiddle\b", said, re.I):
        words.append("soft middle")  # "जो अंदर का है वो हटा लेना है"
    parts = list(dict.fromkeys(_PART_NAMES.get(w, w) for w in words if w in _PART_NAMES.values()))
    return [f"the {p}" for p in parts]


def _melt_check(verb: str, objects: list[str]) -> tuple[str, list[str], str | None]:
    """Only fats and sugars melt: "Melt the coconut" becomes "Cook the coconut"; "Melt the jaggery and
    the coconut" becomes "Melt the jaggery and cook the coconut in it"."""
    if verb.lower() != "melt" or not objects:
        return verb, objects, None

    def melts(o: str) -> bool:
        return any(re.search(rf"\b{w}\b", o.lower()) for w in MELTING)

    yes = [o for o in objects if melts(o)]
    no = [o for o in objects if not melts(o)]
    if not no:
        return verb, objects, None
    if not yes:
        return "Cook", objects, None
    return verb, objects, f"Melt {' and '.join(yes)} and cook {' and '.join(no)} in it"


def _equipment_only(a: Action, entities: dict[str, Entity], claim_by_id: dict[str, Claim]) -> bool:
    if a.predicate.strip().lower() not in {"take", "pick", "use", "hold", "get", "keep", "set", "take out"}:
        return False
    if a.movements or a.output_entity_ids:
        return False
    kinds = [entities[e].kind.value for e in a.input_entity_ids if e in entities]
    if any(k not in {"container", "tool"} for k in kinds):
        return False
    named_food = any(
        x.role in {"ingredient", "portion", "mixture"} and not argument_refers(x)
        for c in (claim_by_id.get(cid) for cid in a.claim_ids)
        if c is not None
        for x in c.arguments
    )
    tools = kinds or [
        x.role
        for c in (claim_by_id.get(cid) for cid in a.claim_ids)
        if c is not None
        for x in c.arguments
        if x.role in {"container", "tool"}
    ]
    return bool(tools) and not named_food


_OFFERED = {Modality.optional, Modality.conditional}


def _names_of(ent: Entity) -> set[str]:
    return {ent.label.lower(), *(t.lower() for t in ent.raw_terms)}


def _only_offered(ent: Entity, claims: list[Claim], actions: list[Action]) -> bool:
    """Sugar in "aap chahe to chini ka upyog kar sakte hain" and nowhere else is an optional line."""
    names = _names_of(ent)
    mods = {
        c.modality
        for c in claims
        if c.context == ClaimContext.current_batch
        for x in c.arguments
        if x.role == "ingredient" and not argument_refers(x) and (x.normalized or "").lower() in names
    }
    done = any(
        a.execution_status in {ExecutionStatus.reported_completed, ExecutionStatus.observed}
        and (ent.id in a.input_entity_ids or any(m.batch_ref == ent.id for m in a.movements))
        for a in actions
    )
    return bool(mods) and mods <= _OFFERED and not done


_SAID_KINDS = {"exact", "approximate", "interval", "household_count", "qualitative"}


def _said_amount(names: list[str], claims: list[Claim], superseded: set[str]):
    """The one amount the cook says for this ingredient (``None`` if none or several differ)."""
    found = {}
    for c in claims:
        if c.id in superseded or c.quantity is None or c.quantity.kind not in _SAID_KINDS:
            continue
        if c.context != ClaimContext.current_batch or c.quantity_role in {
            QuantityRole.other,
            QuantityRole.habit,
        }:
            continue
        if c.kind == ClaimKind.prohibition or c.modality in {
            Modality.negated, Modality.prohibited, Modality.unclear,
        }:
            continue
        objs = [
            (x.normalized or x.text).strip().lower()
            for x in c.arguments
            if x.role in {"ingredient", "portion"} and not argument_refers(x)
        ]
        if len(objs) == 1 and objs[0] in names:
            found.setdefault(display_quantity(c.quantity), c.quantity)
    return next(iter(found.values())) if len(found) == 1 else None


def _spoken_ingredients(claims: list[Claim], superseded: set[str]):
    from andaaz.curation import RESULT_WORDS, is_participle, removal_targets
    from andaaz.lexicon import DISH_WORDS

    dish = {w.lower() for w in DISH_WORDS} | {str(v).lower() for v in DISH_WORDS.values()}
    refused = {
        (x.normalized or "").strip().lower()
        for c in claims
        if c.kind == ClaimKind.prohibition or c.modality in {Modality.negated, Modality.prohibited}
        for x in c.arguments
    }
    out: dict[str, Claim] = {}
    for c in claims:
        if c.id in superseded or c.context != ClaimContext.current_batch:
            continue
        if c.quantity_role in {QuantityRole.other, QuantityRole.habit} or c.modality == Modality.unclear:
            continue  # prices, habits and asides do not make an ingredient
        if c.kind in {ClaimKind.prohibition, ClaimKind.summary, ClaimKind.outcome} or c.modality in {
            Modality.negated,
            Modality.prohibited,
        }:
            continue
        names = {
            x.normalized.strip().lower()
            for x in c.arguments
            if x.normalized and x.role in {"ingredient", "portion", "mixture"}
        }
        removed = removal_targets(c.predicate, {name: name for name in names})
        for x in c.arguments:
            n = (x.normalized or "").strip().lower()
            if x.role not in {"ingredient", "mixture"} or argument_refers(x) or not n or not n.isascii():
                continue
            if n in removed or not can_name_ingredient(n) or not ingredient_name(x):
                continue
            if x.role == "mixture" or re.search(r"\b(with|and)\b", n):
                # "custard powder milk" / "milk with custard powder": its named parts are ingredients
                for part in _food_parts(n):
                    if part not in refused:
                        out.setdefault(part, c)
                continue
            if len(n.split()) > 3:
                continue
            toks = set(n.split())
            if n in refused or toks & (dish | RESULT_WORDS) or is_participle(n) or toks & APPEARANCE_WORDS:
                continue
            if re.search(r"\b(with|and|of|contents|water)\b", n):
                continue  # combinations, "contents of the jar", and water are not ingredient lines here
            out.setdefault(n, c)
    return list(out.items())


_KNOWN_FOODS = None


def _food_parts(name: str) -> list[str]:
    """Known food names inside a combination, longest first: "custard powder milk" → custard powder, milk."""
    global _KNOWN_FOODS
    if _KNOWN_FOODS is None:
        from andaaz.lexicon import FOODS

        _KNOWN_FOODS = sorted({en.lower() for _, en in FOODS.values()} | EXTRA_FOODS, key=len, reverse=True)
    found, rest = [], f" {name.lower()} "
    for f in _KNOWN_FOODS:
        if f" {f} " in rest:
            found.append(f)
            rest = rest.replace(f" {f} ", " ")
    return found


EXTRA_FOODS = {
    "custard powder",
    "milk",
    "sugar",
    "ghee",
    "jaggery",
    "rice flour",
    "cardamom",
    "batasha",
    "papaya",
    "coconut",
    "butter",
    "water",
    "salt",
    "semolina",
    "flour",
    "condensed milk",
    "milk powder",
}


def _dish_food(title: str | None) -> str | None:
    """ "Papaya ka halwa (papaya halwa)": the food the dish is named after."""
    from andaaz.lexicon import DISH_WORDS

    m = re.search(r"\(([^()]+)\)\s*$", title or "")
    if not m:
        return None
    dish = {w.lower() for w in DISH_WORDS} | {str(v).lower() for v in DISH_WORDS.values()}
    words = [w for w in m.group(1).lower().split() if w not in dish]
    parts = _food_parts(" ".join(words))
    return parts[0] if parts else None


def _listed(name: str, lines: list[IngredientLine]) -> bool:
    toks = set(name.split())
    for line in lines:
        for term in [line.name, *line.raw_terms]:
            t = set(term.lower().split())
            if t and (t <= toks or toks <= t):
                return True
    return False


_DONE_STATUS = {ExecutionStatus.reported_completed, ExecutionStatus.observed}


def _absorb(keep: RecipeStep, extra: RecipeStep) -> None:
    keep.action_ids = list(dict.fromkeys(keep.action_ids + extra.action_ids))
    have = {(w.evidence_id, w.text) for w in keep.original_wording}
    keep.original_wording += [w for w in extra.original_wording if (w.evidence_id, w.text) not in have]
    names = {i.name for i in keep.ingredients}
    keep.ingredients += [i for i in extra.ingredients if i.name not in names]
    keep.replay += [c for c in extra.replay if c not in keep.replay]
    keep.unresolved += [u for u in extra.unresolved if u not in keep.unresolved]
    if extra.execution_status in _DONE_STATUS and keep.execution_status not in _DONE_STATUS:
        keep.execution_status = extra.execution_status
    keep.execution_basis = list(dict.fromkeys(keep.execution_basis + extra.execution_basis))
    for k, v in extra.field_evidence.items():
        keep.field_evidence[k] = list(dict.fromkeys(keep.field_evidence.get(k, []) + v))


def _restates(
    prev: tuple[str, list[str]] | None, cur: tuple[str, list[str]], a: RecipeStep, b: RecipeStep
) -> bool:
    """A planned step followed by its execution, one naming a subset of the other's objects."""
    if prev is None or prev[0] != cur[0] or not prev[1] or not cur[1]:
        return False
    if a.execution_status in _DONE_STATUS and b.execution_status in _DONE_STATUS:
        return False
    p, c = set(prev[1]), set(cur[1])
    return p <= c or c <= p


def _announces_dish(a: Action, entities: dict[str, Entity], shaped: bool) -> bool:
    """ "aaj nariyal ke laddoo banayenge": the dish announced, not a step."""
    if (
        a.predicate.strip().lower() not in {"make", "prepare", "cook up"}
        or a.movements
        or a.output_entity_ids
    ):
        return False
    # "balls bana liye" (shaping, done) is a real step
    return not (shaped and a.execution_status in _DONE_STATUS)


def base_removal(predicate: str) -> bool:
    return predicate.strip().lower() in {"remove", "discard", "take out", "scoop out", "deseed", "peel"}


_ADJECTIVAL = {"raw", "fresh", "whole", "dry", "ripe", "warm", "hot", "cold", "fine", "coarse"}


def _prep_adjective(prep: str | None) -> str:
    """A preparation shown before the name only when it reads as an adjective ("grated", "raw")."""
    if not prep or "," in prep:  # merged spellings: the line lists them, a step cannot tell which
        return ""
    words = [w.strip() for w in prep.split() if w.strip()]
    adj = [w for w in words if w.endswith("ed") or w in _ADJECTIVAL]
    return f"{' '.join(dict.fromkeys(adj))} " if adj else ""


def _pointed(mentions: list[Claim]) -> list[Argument]:
    return [
        x
        for c in mentions
        for x in c.arguments
        if x.role in {"ingredient", "portion"}
        and argument_refers(x)
        and (x.referent is None or x.referent.basis in {"unresolved", "visual"})
        and not (x.referent and x.referent.basis == "visual" and x.normalized)
    ]


def prohibition_sentence(c: Claim) -> str:
    """Wording for a prohibited action. Keeps the temporal and conditional scope of the negation."""
    ing = _ingredient_word(c)
    pred = base_phrase((c.predicate or "add").lower())
    now = c.scope.temporal == "now"
    if pred == "add" and ing:
        text = f"Keep {ing} out at this stage" if now else f"Do not add {ing}"
    else:
        what = base_phrase(c.scope.negation_scope or " ".join(x for x in (pred, ing) if x))
        text = f"Do not {what}" + (" at this stage" if now else "")
    if c.scope.condition:
        text += f" if {_strip_lead(c.scope.condition, 'if', 'only if')}"
    if c.scope.applies_to:
        text += f" (applies to {c.scope.applies_to} only)"
    return text + "."


# ---------------------------------------------------------------------------
# Wording pass (optional, model-assisted, verified)
# ---------------------------------------------------------------------------

_NEGATIONS = re.compile(r"\b(not|no|never|don't|do not|without|avoid|out|nor|n't)\b", re.I)
_CONDITIONS = re.compile(r"\b(until|if|unless|when|once|only)\b", re.I)
_SEQUENCE = re.compile(
    r"\b(first|then|next|after|before|later|end|finally|stage|start|while|during|"
    r"rest|remaining)\b",
    re.I,
)
_NUMBER_WORDS = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|"
    r"thirty|forty|fifty|hundred|thousand|half|quarter|dozen|couple|double|twice|"
    r"single|few|several)\b",
    re.I,
)
_TIME_TEMP = re.compile(
    r"(minute|min\b|second|hour|°|degree|celsius|fahrenheit|low heat|medium heat|"
    r"high heat|low flame|medium flame|high flame|golden|brown)",
    re.I,
)


def wording_ok(template: str, candidate: str) -> tuple[bool, str]:
    """True if ``candidate`` keeps placeholders, numbers, negations, conditions and sequence."""
    ph = re.compile(r"\[\[Q\d+\]\]")
    if ph.findall(template) != ph.findall(candidate):
        return False, "placeholders changed"
    t_rest, c_rest = ph.sub(" ", template), ph.sub(" ", candidate)
    if sorted(re.findall(r"\d+(?:[.,]\d+)?", t_rest)) != sorted(re.findall(r"\d+(?:[.,]\d+)?", c_rest)):
        return False, "digits changed"
    for name, rx in (
        ("negation", _NEGATIONS),
        ("condition", _CONDITIONS),
        ("sequence", _SEQUENCE),
        ("number word", _NUMBER_WORDS),
        ("time/temperature/colour", _TIME_TEMP),
    ):
        t = sorted(m.lower() for m in rx.findall(t_rest))
        c = sorted(m.lower() for m in rx.findall(c_rest))
        if t != c:
            return False, f"{name} words changed"
    if not candidate.strip():
        return False, "empty"
    return True, "ok"


class WordingItem(Strict):
    step_id: str
    text: str


class WordingResult(Strict):
    steps: list[WordingItem]


def apply_wording_pass(
    ctx: RunContext, templates: dict[str, _Template]
) -> tuple[dict[str, str], list[Diagnostic]]:
    """Ask the fast model to smooth the templates; keep only verified rewrites."""
    diags: list[Diagnostic] = []
    out: dict[str, str] = {}
    if ctx.model is None or not templates:
        return out, diags
    prompt = load_prompt(WORDING_PROMPT)
    payload = [{"step_id": sid, "text": t.masked} for sid, t in templates.items()]
    req = ModelRequest(
        stage=Stage.render,
        prompt_version=prompt.id,
        system=prompt.text,
        user_text="<steps>\n"
        + json.dumps(payload, ensure_ascii=False, indent=1)
        + "\n</steps>\nReturn the rewritten steps with the submit_result tool.",
        role="fast",
        max_tokens=4000,
    )
    try:
        result, _ = ctx.model.complete_json(req, WordingResult)
    except ModelError as exc:
        diags.append(
            Diagnostic(
                code="render.wording_failed",
                severity=Severity.warning,
                message=f"wording pass failed: {str(exc)[:200]}",
                stage=Stage.render,
            )
        )
        return out, diags
    for item in result.steps:
        t = templates.get(item.step_id)
        if t is None:
            continue
        ok, why = wording_ok(t.masked, item.text)
        if ok:
            out[item.step_id] = t.fill(item.text)
        else:
            diags.append(
                Diagnostic(
                    code="render.wording_rejected",
                    severity=Severity.info,
                    message=f"rewrite rejected ({why}); template kept",
                    ids=[item.step_id],
                    stage=Stage.render,
                )
            )
    return out, diags


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------

_CLIP_KIND = {
    AssociationRelation.demonstrates: "demonstration",
    AssociationRelation.demonstrates_transfer: "demonstration",
    AssociationRelation.points_to: "pointing",
    AssociationRelation.shows_state_before: "state_before",
    AssociationRelation.shows_state_after: "state_after",
    AssociationRelation.summarizes: "group",
    AssociationRelation.part_of: "group",
    AssociationRelation.same_occurrence: "demonstration",
}


def _topo_order(actions: list[Action]) -> list[Action]:
    by_id = {a.id: a for a in actions}
    indeg = {a.id: 0 for a in actions}
    for a in actions:
        for b in a.before_ids:
            if b in indeg:
                indeg[b] += 1

    def key(aid: str) -> tuple:
        a = by_id[aid]
        # opening-stock declarations are preparation: they come first among ready actions
        return (0 if _is_stock_only(a) else 1, a.display_order if a.display_order is not None else 10**9, aid)

    ready = sorted([k for k, v in indeg.items() if v == 0], key=key)
    out: list[Action] = []
    while ready:
        aid = ready.pop(0)
        out.append(by_id[aid])
        for b in by_id[aid].before_ids:
            if b in indeg:
                indeg[b] -= 1
                if indeg[b] == 0:
                    ready.append(b)
                    ready.sort(key=key)
    # cycles (should have been removed by resolution): append the rest deterministically
    out += sorted((a for a in actions if a not in out), key=lambda a: key(a.id))
    return out


COAT_VERBS = {"coat", "dust", "garnish"}
SHAPE_VERBS = {"shape", "form", "roll", "make"}
_BALLS = re.compile(r"ball|laddo|laddu|ladoo|बॉल|लड्डू|गोल", re.I)


def _time_order(actions: list[Action], claim_by_id: dict[str, Claim], evidence: dict) -> list[Action]:
    """Steps in video time: the earliest speech span or matched observation behind each action, with
    graph precedence only breaking ties. A coating step always follows the shaping it coats."""
    topo = {a.id: i for i, a in enumerate(_topo_order(actions))}

    def when(a: Action) -> int:
        ts = [
            evidence[sp.evidence_id].start_ms
            for cid in a.claim_ids
            if cid in claim_by_id
            for sp in claim_by_id[cid].sources
            if sp.evidence_id in evidence
        ]
        ts += [evidence[e].start_ms for e in a.evidence_ids if e in evidence]
        if a.event_bounds_ms:
            ts.append(a.event_bounds_ms[0])
        return min(ts) if ts else 10**12

    # before-edges that survive resolution were checked against reliable timing; within them the
    # earliest evidence goes first and the model's display order only breaks ties
    by_id = {a.id: a for a in actions}
    t = {a.id: when(a) for a in actions}
    indeg = {a.id: 0 for a in actions}
    for a in actions:
        for b in a.before_ids:
            if b in indeg:
                indeg[b] += 1

    def key(aid: str) -> tuple:
        return (0 if _is_stock_only(by_id[aid]) else 1, t[aid], topo[aid])

    ready = sorted([k for k, v in indeg.items() if v == 0], key=key)
    out: list[Action] = []
    while ready:
        aid = ready.pop(0)
        out.append(by_id[aid])
        for b in by_id[aid].before_ids:
            if b in indeg:
                indeg[b] -= 1
                if indeg[b] == 0:
                    ready.append(b)
                    ready.sort(key=key)
    out += sorted((a for a in actions if a not in out), key=lambda a: key(a.id))

    def shapes(a: Action) -> bool:
        if a.predicate.strip().lower() not in SHAPE_VERBS:
            return False
        said = (
            " ".join(
                f"{x.text} {x.normalized or ''}"
                for cid in a.claim_ids
                if cid in claim_by_id
                for x in claim_by_id[cid].arguments
            )
            + " "
            + " ".join(claim_by_id[c].original_text for c in a.claim_ids if c in claim_by_id)
        )
        return bool(_BALLS.search(said))

    first_shape = next((i for i, a in enumerate(out) if shapes(a)), None)
    if first_shape is not None:
        early = [a for a in out[:first_shape] if a.predicate.strip().lower() in COAT_VERBS]
        if early:
            rest = [a for a in out if a not in early]
            at = rest.index(out[first_shape]) + 1
            out = rest[:at] + early + rest[at:]
    return out


def _is_stock_only(a: Action) -> bool:
    return bool(a.movements) and all(m.role == QuantityRole.starting_stock for m in a.movements)


# ---------------------------------------------------------------------------
# Names come from words, never from appearance
# ---------------------------------------------------------------------------

# words that describe how something looks, not what it is; a camera-only label made only of these
# may be shown as a description, anything else ("yellow-orange egg", "cardamom pods") is a guess
APPEARANCE_WORDS = {
    "yellow",
    "orange",
    "yellow-orange",
    "orange-yellow",
    "white",
    "brown",
    "golden",
    "red",
    "green",
    "dark",
    "light",
    "pale",
    "creamy",
    "thick",
    "thin",
    "small",
    "large",
    "big",
    "fine",
    "coarse",
    "smooth",
    "lumpy",
    "pieces",
    "piece",
    "chunks",
    "paste",
    "liquid",
    "powder",
    "granules",
    "mixture",
    "mass",
    "food",
    "of",
    "some",
    "material",
    "substance",
    "bits",
    "cubes",
    "slices",
    "grated",
    "chopped",
    "mashed",
    "sticky",
}
PLACEHOLDER_NAME = "unnamed material"
_WORD = r"(?<![\w\u0900-\u097F]){}(?![\w\u0900-\u097F])"


def _contains_word(text: str, word: str) -> bool:
    return bool(word) and re.search(_WORD.format(re.escape(word.lower())), text.lower()) is not None


def spoken_names(claims: ClaimSet) -> set[str]:
    """Every name the cook gave an ingredient (claims' ingredient arguments, translations included)."""
    out: set[str] = set()
    for c in claims.claims:
        for a in c.arguments:
            if a.role not in {"ingredient", "portion", "mixture"}:
                continue
            if argument_refers(a):  # "उसी" names nothing; a resolved referent names what it points at
                if a.referent is not None and a.referent.basis != "unresolved" and a.normalized:
                    out.add(a.normalized.strip().lower())
                continue
            out |= {x.strip().lower() for x in (a.text, a.normalized, *a.candidates) if x and x.strip()}
    return {x for x in out if x not in {"(omitted)", "it", "this", "everything"}}


def is_named(ent: Entity, names: set[str], said: list[str]) -> bool:
    """An entity is named when a claim names it or the speech / on-screen text contains one of its terms."""
    terms = {ent.label.lower(), *(t.lower() for t in ent.raw_terms)}
    if terms & names:
        return True
    # "custard powder" is named inside the spoken "custard powder milk"
    if any(len(t.split()) >= 2 and _contains_word(n, t) for t in terms for n in names):
        return True
    # "papaya fruit" is named by "papaya"; "cardamom pods" is not named by "cardamom powder"
    # a spoken appearance word ("paste") does not name a material ("yellow paste")
    single = [
        n for n in names if len(n.split()) == 1 and n.isascii() and len(n) >= 3 and n not in APPEARANCE_WORDS
    ]
    for t in terms:
        if any(_contains_word(t, n) for n in single) and all(
            w in APPEARANCE_WORDS or w in {"fruit", "whole"} or _contains_word(" ".join(names), w)
            for w in t.split()
        ):
            return True
    return any(_contains_word(text, t) for t in terms for text in said)


def appearance_label(label: str) -> str:
    """A camera-only label is shown only if it describes appearance; otherwise it is not guessed."""
    words = re.split(r"\s+", label.lower().strip())
    return label if words and all(w in APPEARANCE_WORDS for w in words) else PLACEHOLDER_NAME


def recipe_title(
    recording: RecordingInput, ingredient_names: list[str], claims: ClaimSet | None = None
) -> str:
    """The dish as titled at upload, else as the cook names it, else "<main ingredient> <dish>",
    else "Untitled recipe". Never None."""
    from andaaz.lexicon import DISH_WORDS, dish_phrase, title_from_words

    if recording.title and recording.title.strip():
        return title_from_words(recording.title) or recording.title.strip()
    speech = " ".join(e.text for e in recording.evidence if isinstance(e, SpeechEvidence))
    phrase = dish_phrase(speech)
    if phrase and len(phrase.split()) > 1:
        return title_from_words(phrase) or phrase
    dish = DISH_WORDS.get(phrase.lower()) if phrase else None
    main = None
    if dish and claims is not None:
        # the main ingredient is the one the cook names together with the dish, not the most mentioned
        for c in claims.claims:
            if any(_contains_word(c.original_text, w) for w, d in DISH_WORDS.items() if d == dish):
                main = next(
                    (
                        a.normalized
                        for a in c.arguments
                        if a.role == "ingredient"
                        and a.normalized
                        and not a.referring
                        and a.normalized.lower() not in DISH_WORDS
                    ),
                    None,
                )
                if main:
                    break
    main = main or (ingredient_names[0] if ingredient_names else None)
    if main and dish:
        return f"{main} {dish}".capitalize()
    if dish:
        return dish.capitalize()
    if main:
        return f"{main} recipe".capitalize()
    return "Untitled recipe"


def render_recipe(
    ctx: RunContext,
    recording: RecordingInput,
    claims: ClaimSet,
    graph: ActionGraph,
    ledger: LedgerResult | None,
    associations: list[Association],
    *,
    wording_pass: bool = False,
) -> Artifact[RecipeOutput]:
    diags: list[Diagnostic] = []
    evidence = {e.id: e for e in recording.evidence}
    claim_by_id = {c.id: c for c in claims.claims}
    superseded = {e.dst for e in graph.edges if e.type == EdgeType.supersedes}
    superseded |= {c.corrects for c in claims.claims if c.corrects}
    entities: dict[str, Entity] = {e.id: e for e in graph.entities}
    names = spoken_names(claims)
    said = [e.text for e in recording.evidence if isinstance(e, (SpeechEvidence, DisplayedTextEvidence))]
    unnamed = {
        e.id
        for e in graph.entities
        if e.kind.value in {"ingredient_batch", "portion"} and not is_named(e, names, said)
    }

    def seen_as(e: Entity) -> str:
        """How an unnamed material looked: its own label or an observation's description, if either
        is pure appearance ("white liquid"); never a guessed name ("milk", "egg")."""
        ev_ids = list(e.sources) + [
            x
            for a in graph.actions
            if e.id in a.input_entity_ids or any(m.batch_ref == e.id for m in a.movements)
            for x in a.evidence_ids
        ]
        looks = [e.label] + [
            evidence[x].material_description
            for x in ev_ids
            if isinstance(evidence.get(x), ObservationEvidence) and evidence[x].material_description
        ]
        for look in looks:
            if appearance_label(look) != PLACEHOLDER_NAME:
                return f"{look} (unnamed in narration)"
        return PLACEHOLDER_NAME

    labels = {e.id: (seen_as(e) if e.id in unnamed else e.label) for e in graph.entities}
    actions = list(graph.actions)
    action_by_id = {a.id: a for a in actions}

    # ---- opening stock per batch -------------------------------------------------
    stock: dict[str, list[tuple[Action, Movement]]] = defaultdict(list)
    for a in actions:
        if a.execution_status in {ExecutionStatus.negated}:
            continue
        for m in a.movements:
            if m.role == QuantityRole.starting_stock:
                stock[m.batch_ref].append((a, m))
    totals: dict[str, str] = {}
    for batch, items in stock.items():
        displays = {format_quantity(m.amount, labels) for _, m in items}
        if len(displays) == 1:
            totals[batch] = displays.pop()

    def ev_time(eid: str) -> int:
        e = evidence.get(eid)
        return e.start_ms if e is not None else 10**12

    def claim_time(cid: str) -> int:
        c = claim_by_id[cid]
        return ev_time(c.sources[0].evidence_id)

    def original_wording(claim_ids: list[str]) -> list[OriginalWording]:
        per_ev: dict[str, list[Claim]] = defaultdict(list)
        for cid in claim_ids:
            c = claim_by_id.get(cid)
            if c is None:
                continue
            for s in c.sources:
                per_ev[s.evidence_id].append(c)
        out = []
        for eid in sorted(per_ev, key=ev_time):
            ev = evidence.get(eid)
            if not isinstance(ev, SpeechEvidence | DisplayedTextEvidence):
                continue
            tr = getattr(ev, "translation_en", None)
            if not tr:
                trs = list(dict.fromkeys(c.translation_en for c in per_ev[eid] if c.translation_en))
                tr = " ".join(trs) or None
            out.append(OriginalWording(evidence_id=eid, text=ev.text, translation_en=tr))
        return out

    def clips_for(a: Action) -> tuple[list[ClipRef], list[str]]:
        clips: list[ClipRef] = []
        pending: list[str] = []
        cl = set(a.claim_ids)
        obs = {e for e in a.evidence_ids if isinstance(evidence.get(e), ObservationEvidence)}
        for assoc in associations:
            same_claims = not cl or not assoc.claim_ids or bool(set(assoc.claim_ids) & cl)
            linked = same_claims and (
                assoc.association_id in a.association_ids or bool(set(assoc.observation_ids) & obs)
            )
            if not linked:
                continue
            if assoc.status != LinkStatus.supported:
                pending.append(f"Candidate clip {assoc.association_id} is {assoc.status.value}; not shown.")
                continue
            interval = assoc.visual_interval_ms
            if interval is None:
                spans = [evidence[o] for o in assoc.observation_ids if o in evidence]
                if not spans:
                    continue
                interval = (min(s.start_ms for s in spans), max(s.end_ms for s in spans))
            if interval[1] <= interval[0]:
                continue
            label = f"Original demonstration ({assoc.relation.value.replace('_', ' ')})"
            if "ingredient" in assoc.unresolved:
                # Only show a concurrent motion, never a distant lookalike or a cancelled addition.
                speech = assoc.speech_interval_ms
                if (
                    a.execution_status == ExecutionStatus.negated
                    or not speech
                    or speech[1] <= interval[0]
                    or interval[1] <= speech[0]
                ):
                    continue
                label = "Transfer shown (ingredient unconfirmed)"
            clips.append(
                ClipRef(
                    start_ms=interval[0],
                    end_ms=interval[1],
                    kind=_CLIP_KIND.get(assoc.relation, "demonstration"),
                    label=label,
                    association_id=assoc.association_id,
                    evidence_ids=list(assoc.observation_ids),
                )
            )
        return clips, pending

    steps: list[RecipeStep] = []
    templates: dict[str, _Template] = {}
    order = 0

    # ---- preparation: set aside declared stock ---------------------------------
    used_batches = {
        m.batch_ref for a in actions for m in a.movements if m.role != QuantityRole.starting_stock
    }
    for batch in sorted(stock, key=lambda b: min(ev_time(e) for a, _ in stock[b] for e in a.evidence_ids)):
        items = stock[batch]
        if batch not in totals or batch not in used_batches:
            continue
        order += 1
        sid = f"{recording.recording_id}:step:{order}"
        t = _Template()
        t.add(
            f"Set aside {t.protect(totals[batch])} of {labels.get(batch, 'this ingredient')} for this batch"
        )
        claim_ids = list(dict.fromkeys(c for _, m in items for c in m.claim_ids))
        uses = [
            m for a in actions for m in a.movements if m.batch_ref == batch and m.role == QuantityRole.use
        ]
        templates[sid] = t
        first_m = items[0][1]
        steps.append(
            RecipeStep(
                id=sid,
                order=order,
                original_wording=original_wording(claim_ids),
                beginner_wording=t.fill(),
                action_ids=[a.id for a, _ in items],
                ingredients=[
                    IngredientUse(
                        name=labels.get(batch, batch),
                        batch_id=batch,
                        quantity=first_m.amount,
                        display=totals[batch],
                        provenance=_provenance(first_m.amount, evidence),
                        resolution=_resolution(first_m.amount, False, False),
                        evidence_ids=list(first_m.amount.sources),
                    )
                ],
                field_evidence={
                    "quantity": list(dict.fromkeys(e for _, m in items for e in m.amount.sources))
                },
                unresolved=["How this amount is split between uses is shown in the steps below."]
                if len(uses) > 1
                else [],
            )
        )

    # ---- action steps -----------------------------------------------------------
    pointing_issues: list[tuple[str, int]] = []
    ordered = _time_order(actions, claim_by_id, evidence)
    summary_children = {c for a in actions if a.is_summary for c in a.child_ids}
    step_for_action: dict[str, RecipeStep] = {}
    step_templates: dict[str, _Template] = {}
    handled: set[str] = set()  # named ingredients worked so far, for "Grind it" → "Grind the papaya"
    main_sentence: dict[str, str] = {}
    main_parts: dict[str, tuple[str, list[str]]] = {}
    for a in ordered:
        if _is_stock_only(a) or (a.is_summary and a.child_ids):
            continue
        if _equipment_only(a, entities, claim_by_id):
            continue  # "jar le lijiye": equipment, not a cooking step
        food_in = any(
            e in entities and entities[e].kind.value in {"ingredient_batch", "portion"}
            for e in a.input_entity_ids
        )
        if a.predicate.strip().lower() in {"move", "shift", "go"} and not a.movements and not food_in:
            continue  # "chaliye chulhe ki taraf": moving to the stove is not a cooking step
        if (
            a.predicate.strip().lower() in IDLE_VERBS
            and not a.movements
            and not a.input_entity_ids
            and not a.output_entity_ids
        ):
            continue  # "chaliye chulhe ki taraf": talk about the cook, not a cooking step
        order += 1
        sid = f"{recording.recording_id}:step:{order}"
        a_claims = [claim_by_id[c] for c in a.claim_ids if c in claim_by_id and c not in superseded]
        mentions = [c for c in a_claims if c.kind not in QUALIFIER_KINDS and c.kind != ClaimKind.prohibition]
        cue_claims = [c for c in a_claims if c.cue is not None]
        t = _Template()
        ingredients: list[IngredientUse] = []
        unresolved: list[str] = []
        field_evidence: dict[str, list[str]] = {"execution": list(a.evidence_ids)}
        clips, pending = clips_for(a)
        cue: SensoryCue | None = cue_claims[0].cue if cue_claims else None

        from andaaz.lexicon import intent_verb

        verb = intent_verb(a.predicate, [c.original_text for c in a_claims]) or _verb(a.predicate)
        shaped = a.predicate.strip().lower() in {"make", "form", "shape", "roll"} and any(
            re.search(r"ball|laddo|laddu|ladoo|बॉल|लड्डू|गोल", f"{x.text} {x.normalized or ''}", re.I)
            for c in a_claims
            for x in c.arguments
        )
        objects: list[str] = []
        caveats: list[str] = []
        for m in a.movements:
            if m.role not in {
                QuantityRole.use,
                QuantityRole.reserve,
                QuantityRole.refill,
                QuantityRole.release,
            }:
                continue
            ent = entities.get(m.batch_ref)
            if ent is not None and ent.kind.value in {"container", "tool"}:
                diags.append(
                    Diagnostic(
                        code="render.vessel_movement_skipped",
                        severity=Severity.warning,
                        message="a vessel or tool is never rendered as an ingredient",
                        ids=[m.id],
                        stage=Stage.render,
                    )
                )
                continue
            label = labels.get(m.batch_ref, "ingredient")
            disp = format_quantity(m.amount, labels, totals)
            evaluated = ledger.movement_amounts.get(m.id) if ledger is not None else None
            if evaluated is not None and m.amount.kind == "relative" and is_exact(evaluated):
                disp += f" ({display_quantity(evaluated)}, derived)"
                field_evidence[f"derived:{m.id}"] = list(m.amount.sources)
            if m.amount.kind == "unknown":
                objects.append(noun_phrase(label))
                unresolved.append(f"Amount of {label} not stated.")
            elif m.amount.kind == "qualitative":
                objects.append(
                    f"the {label} ({t.protect('“' + m.amount.phrase + '”')}; amount not specified)"
                )
            elif m.amount.kind == "relative":
                objects.append(t.protect(disp))
            else:
                main, paren = disp, ""
                split = re.match(r"^(.*?)( \([^()]*size unknown\))$", disp)
                if split:
                    main, paren = split.group(1), split.group(2)
                objects.append(f"{t.protect(main)} of {label}{paren}")
            if m.amount.kind == "household_count" and m.amount.verified_capacity is None:
                unit = m.amount.unit
                unresolved.append(f"{_cap(unit)} capacity unknown; no conversion to grams or millilitres.")
            if m.amount.kind == "qualitative":
                unresolved.append(f"Amount of {label} given only as {disp}.")
            ingredients.append(
                IngredientUse(
                    name=label,
                    batch_id=m.batch_ref,
                    quantity=m.amount,
                    display=disp,
                    provenance=_provenance(m.amount, evidence),
                    resolution=_resolution(m.amount, bool(clips), cue is not None),
                    evidence_ids=list(dict.fromkeys(m.evidence_ids + list(m.amount.sources))),
                )
            )
            field_evidence[f"quantity:{m.batch_ref}"] = list(m.amount.sources)
        transfer = is_transfer(a.predicate)
        vessel_in = None
        if not objects:
            inputs = [entities[e] for e in a.input_entity_ids if e in entities]
            food = [e for e in inputs if e.kind.value not in {"container", "tool"}]
            # a tool is what the cook works with, never the object ("Stir the spoon")
            from andaaz.curation import removal_targets

            targets = removal_targets(a.predicate, {e.id: e.label for e in food})
            parts = [e for e in food if e.id in targets]
            if parts:
                whole = [e for e in food if e not in parts]
                objects.append(
                    " and ".join(noun_phrase(labels[e.id]) for e in parts)
                    + (f" from {noun_phrase(labels[whole[0].id])}" if whole else "")
                )
                food = []
            for ent in food:
                objects.append(noun_phrase(f"{_prep_adjective(ent.preparation_state)}{labels[ent.id]}"))
            # a vessel is where things go, never what is added or worked: "Roast the carrot in the pan"
            vessel_in = next((e.label for e in inputs if e.kind.value == "container"), None)
        if not objects and transfer:
            from andaaz.curation import PART_LABELS

            objects += list(
                dict.fromkeys(
                    noun_phrase(w)
                    for c in mentions
                    if (w := _transfer_object(c))
                    and w.strip().lower() not in PART_LABELS
                    and not is_participle(w)
                )
            )
        if (
            not objects
            and transfer
            and any(
                argument_refers(x)
                and re.search(r"(?<![\w\u0900-\u097F])(sab|sabko|सब|सबको|सारा|everything|all)", x.text, re.I)
                for c in mentions
                for x in c.arguments
            )
        ):
            objects.append("everything")  # "उसमें सबको डाल देती हूँ": a quantifier, faithfully, not a name
        if (
            not objects
            and transfer
            and any(
                re.search(
                    r"(?<![\w\u0900-\u097F])(sab|sabko|सब|सबको|सारा)(?![\w\u0900-\u097F])", c.original_text
                )
                for c in mentions
            )
        ):
            objects.append("everything")  # "ये सब डाल देंगे" read with no object
        if not objects and not mentions:
            objects += _visual_objects(a, evidence)
        if not objects and not transfer and any(x.role == "mixture" for c in mentions for x in c.arguments):
            objects.append("the mixture")
        if not objects and base_removal(a.predicate):
            # "बीज निकाल दिए": the removed part was not kept as an entity, but it was named
            objects += list(
                dict.fromkeys(
                    noun_phrase(x.normalized)
                    for c in mentions
                    for x in c.arguments
                    if x.role in {"ingredient", "portion"}
                    and x.normalized
                    and not argument_refers(x)
                    and x.normalized.isascii()
                    and len(x.normalized.split()) <= 3
                )
            )[:2]
        if not objects and a.predicate.strip().lower() in {"take", "pick", "hold", "use", "keep", "set"}:
            objects += list(
                dict.fromkeys(
                    noun_phrase(x.normalized)
                    for c in mentions
                    for x in c.arguments
                    if x.role in {"container", "tool"}
                    and x.normalized
                    and x.normalized.isascii()
                    and len(x.normalized.split()) <= 3
                )
            )[:1]
        pointed = _pointed(mentions)
        if not objects and pointed:
            # "ussi ko daal denge" with nothing to resolve it to: say so, show the moment, never the pronoun
            looks = next(
                (
                    evidence[x.referent.observation_id].material_description
                    for x in pointed
                    if x.referent
                    and x.referent.basis == "visual"
                    and x.referent.observation_id in evidence
                    and getattr(evidence[x.referent.observation_id], "material_description", None)
                ),
                None,
            )
            # seen but not named: its appearance, never a guessed name
            objects.append(f"the {looks.strip().rstrip('.')} the cook adds (unnamed)" if looks else POINTED)
            at = (
                min(x.referent.at_ms for x in pointed if x.referent and x.referent.at_ms is not None)
                if any(x.referent and x.referent.at_ms is not None for x in pointed)
                else None
            )
            unresolved.append("The cook points to this ingredient without naming it; watch the clip.")
            if at is not None:
                ev = [s.evidence_id for c in mentions for s in c.sources]
                clips.append(
                    ClipRef(
                        start_ms=max(0, at - 1500),
                        end_ms=at + 3000,
                        kind="pointing",
                        label="Where the cook points to the ingredient",
                        focus_ms=at,
                        evidence_ids=list(dict.fromkeys(ev)),
                    )
                )
                pointing_issues.append((sid, at))
        if (
            not objects
            and not transfer
            and any(x.role == "ingredient" for c in mentions for x in c.arguments)
        ):
            objects.append("it")
        if not objects and not transfer and any(s.ingredients for s in steps):
            objects.append("the mixture")  # "Cook." after things went into the pan: cook what is in it
        moved = bool(a.movements) or transfer or (not mentions and bool(objects))
        if not objects and transfer:
            objects.append("the ingredient (not named)")
            unresolved.append("The cook did not name what is added here.")
        elif (
            not objects
            and a.destination_id in entities
            and entities[a.destination_id].kind.value != "container"
        ):
            objects.append(f"the {entities[a.destination_id].label}")
            moved = False
        if not objects and a.predicate.strip().lower() in {"move", "transfer", "shift", "put", "place"}:
            objects.append("the mixture")  # a bare "Move." says nothing to a cook
        if _announces_dish(a, entities, shaped):
            order -= 1
            continue
        if a.execution_status == ExecutionStatus.negated:
            # what the cook says not to add is what her words name, not what the model linked
            said_names = list(
                dict.fromkeys(
                    noun_phrase(x.normalized)
                    for c in mentions
                    for x in c.arguments
                    if x.role == "ingredient"
                    and x.normalized
                    and not argument_refers(x)
                    and x.normalized.isascii()
                )
            )
            if said_names:
                objects = said_names
        objects = _tidy_objects(objects)
        if base_removal(a.predicate):
            # "बीज और बीच का हिस्सा निकाल दिया": what is removed is the part, not the papaya
            parts = _removed_parts(mentions, [entities[e] for e in a.input_entity_ids if e in entities])
            if parts:
                objects = parts
        if not transfer and objects in (["it"], ["the mixture"]) and len(handled) == 1:
            objects = [noun_phrase(next(iter(handled)))]  # "Grind it" right after the papaya: the papaya
        verb, objects, melt_split = _melt_check(verb, objects)
        if a.predicate.strip().lower() in {"coat", "roll", "dust"} and objects and objects != ["the mixture"]:
            # "nariyal mein lapet diya": the balls are coated in the coconut, not the coconut coated
            melt_split = f"Roll the balls in {' and '.join(objects)}"
        sentence = f"{verb} {' and '.join(objects)}" if objects else verb
        if melt_split:
            sentence = melt_split
        if shaped:
            sentence = "Shape the mixture into balls"  # e.g. "balls bana rahi hoon"
        if a.execution_status == ExecutionStatus.negated:
            sentence = f"Do not {sentence[0].lower()}{sentence[1:]}"
        if a.destination_id and a.destination_id in entities and moved and transfer:
            sentence += f" into the {entities[a.destination_id].label}"
        elif vessel_in and not transfer:
            sentence += f" in the {vessel_in}"
        elif (
            not transfer
            and a.destination_id in entities
            and entities[a.destination_id].kind.value == "container"
        ):
            sentence += f" in the {entities[a.destination_id].label}"
        if cue is not None:
            cond = _strip_lead(cue.interpretation or cue.phrase, "until")
            sentence += f" until {cond}"
            field_evidence["stop_condition"] = [s.evidence_id for c in cue_claims for s in c.sources]
        timing = _timing_phrase(mentions)
        if timing:
            sentence += f" {t.protect(timing)}"
        t.add(sentence)
        for caveat in dict.fromkeys(caveats):
            t.add(caveat)
        # did / planned / seen is the step's execution_status badge, never a sentence
        status_text = None
        if a.execution_status == ExecutionStatus.conditional:
            conds = [c.scope.condition for c in mentions if c.scope.condition]
            status_text = (
                f"Only if {_strip_lead(conds[0], 'if', 'only if')}."
                if conds
                else "Conditional; the condition is not stated."
            )
        if status_text:
            t.add(status_text, tail=True)
        checks: list[str] = []
        if cue is not None:
            if cue.beginner_check:
                checks.append(f"Suggested beginner check (not from the cook): {cue.beginner_check}")
            if cue.status == "desired":
                unresolved.append("The cook did not specify a precise time or colour; judge by the cue.")
        for c in a_claims:
            unresolved += [u for u in c.uncertainty.missing_arguments if u not in unresolved]
        for uid in a.uncertainty_ids:
            unresolved.append(f"See open issue {uid}.")
        status = {"optional": "optional", "conditional": "conditional"}.get(
            a.execution_status.value, "required"
        )
        if a.execution_status == ExecutionStatus.negated:
            status = "prohibited"
        if status != "prohibited":
            for ent_id in a.input_entity_ids + [m.batch_ref for m in a.movements]:
                ent = entities.get(ent_id)
                if (
                    ent is not None
                    and ent.kind.value in {"ingredient_batch", "portion"}
                    and ent.id not in unnamed
                ):
                    handled.add(labels.get(ent.id, ent.label))
        step = RecipeStep(
            id=sid,
            order=order,
            original_wording=original_wording(a.claim_ids),
            beginner_wording="",
            action_ids=[a.id],
            ingredients=ingredients,
            stop_condition=cue,
            status=status,
            execution_status=a.execution_status,
            execution_basis=list(a.execution_basis),
            intended_outcome=a.intended_outcome,
            reported_outcome=a.reported_outcome,
            observed_outcome=a.observed_outcome,
            field_evidence=field_evidence,
            replay=clips,
            beginner_checks=checks,
            unresolved=list(dict.fromkeys(unresolved)),
            unavailable_reasons=pending
            + (
                []
                if clips or not any(isinstance(evidence.get(e), ObservationEvidence) for e in a.evidence_ids)
                else ["No verified clip for this step."]
            ),
            prerequisites=[],
        )
        if a.id in summary_children:
            step.branch_group_id = action_by_id[a.id].group_id
        prev = steps[-1] if steps else None
        if (
            prev is not None
            and status != "prohibited"
            and prev.status != "prohibited"
            and (
                main_sentence.get(prev.id, "").lower() == sentence.lower()
                or _restates(main_parts.get(prev.id), (verb, objects), prev, step)
            )
        ):
            if len(objects) > len(main_parts.get(prev.id, ("", []))[1]):
                # "Remove the soft middle" then "Remove the seeds and the soft middle": the fuller one
                step_templates[prev.id] = t
                main_sentence[prev.id] = sentence
                main_parts[prev.id] = (verb, objects)
            # the same instruction twice in a row ("Cook the coconut" said, then done): one step
            _absorb(prev, step)
            step_for_action[a.id] = prev
            order -= 1
            continue
        earlier = next(
            (x for x in steps if shaped and main_sentence.get(x.id, "").lower() == sentence.lower()), None
        )
        if earlier is not None:
            _absorb(earlier, step)  # "balls bana liye … sab laddoo ready": shaping is one step
            step_for_action[a.id] = earlier
            order -= 1
            continue
        main_sentence[sid] = sentence
        main_parts[sid] = (verb, list(objects))
        step_for_action[a.id] = step
        step_templates[sid] = t
        steps.append(step)

    # prerequisites from ordering
    for a in actions:
        for b in a.before_ids:
            if b in step_for_action and a.id in step_for_action:
                step_for_action[b].prerequisites.append(step_for_action[a.id].id)

    standing: dict[str, RecipeStep] = {}
    # ---- prohibitions -------------------------------------------------------------
    in_action = {c for a in actions for c in a.claim_ids}
    timed_steps = sorted(
        (
            (min((ev_time(e) for e in action_by_id[aid].evidence_ids), default=10**12), aid)
            for aid in step_for_action
        ),
        key=lambda x: x,
    )
    for c in claims.claims:
        if c.id in superseded or c.context not in {ClaimContext.current_batch, ClaimContext.unclear}:
            continue
        if not (c.kind == ClaimKind.prohibition or c.modality == Modality.prohibited):
            continue
        sentence = prohibition_sentence(c)
        host = next(
            (step_for_action[a.id] for a in actions if c.id in a.claim_ids and a.id in step_for_action), None
        )
        if host is None and c.scope.temporal == "now" and c.id not in in_action:
            t0 = claim_time(c.id)
            prior = [aid for start, aid in timed_steps if start <= t0]
            host = step_for_action[prior[-1]] if prior else None
        if host is None and sentence in standing:
            prev = standing[sentence]  # a repeated standing prohibition is one step with both sources
            prev.original_wording = _merge_wording(prev.original_wording, original_wording([c.id]), ev_time)
            prev.field_evidence["prohibition"].extend(s.evidence_id for s in c.sources)
            continue
        if host is not None:
            ing = _ingredient_word(c)
            restated = (
                host.status == "prohibited"
                and ing is not None
                and ing.lower() in step_templates[host.id].fill().lower()
            )
            if sentence not in step_templates[host.id].parts and not restated:
                step_templates[host.id].add(sentence)
            host.original_wording = _merge_wording(host.original_wording, original_wording([c.id]), ev_time)
            host.field_evidence.setdefault("prohibition", []).extend(s.evidence_id for s in c.sources)
            continue
        order += 1
        sid = f"{recording.recording_id}:step:{order}"
        t = _Template()
        t.add(sentence)
        step_templates[sid] = t
        step = RecipeStep(
            id=sid,
            order=order,
            original_wording=original_wording([c.id]),
            beginner_wording="",
            status="prohibited",
            field_evidence={"prohibition": [s.evidence_id for s in c.sources]},
        )
        standing[sentence] = step
        steps.append(step)

    templates.update(step_templates)
    rewritten: dict[str, str] = {}
    if wording_pass:
        rewritten, d = apply_wording_pass(ctx, templates)
        diags += d
    for s in steps:
        s.beginner_wording = rewritten.get(s.id) or templates[s.id].fill()
        for issue in grammar_issues(s.beginner_wording):
            diags.append(
                Diagnostic(
                    code="render.grammar",
                    severity=Severity.warning,
                    message=f"{issue} in beginner wording",
                    ids=[s.id],
                    stage=Stage.render,
                )
            )

    # ---- ingredient lines ---------------------------------------------------------
    ingredient_lines: list[IngredientLine] = []
    refused_names = {
        (x.normalized or "").strip().lower()
        for c in claims.claims
        if c.kind == ClaimKind.prohibition or c.modality in {Modality.negated, Modality.prohibited}
        for x in c.arguments
    } - {""}
    for ent in graph.entities:
        if ent.kind.value not in {"ingredient_batch", "portion"} or ent.id in unnamed:
            continue  # what was only seen is a step detail or an open issue, never an ingredient name
        # A later refusal can cancel a plan, but cannot undo a completed, unmeasured addition.
        if ent.label.lower() in refused_names and not any(
            a.execution_status in _DONE_STATUS
            and (
                (is_transfer(a.predicate) and ent.id in a.input_entity_ids)
                or any(m.batch_ref == ent.id and m.role == QuantityRole.use for m in a.movements)
            )
            for a in ordered
        ):
            continue
        items = stock.get(ent.id, [])
        notes: list[str] = []
        if items and ent.id in totals:
            q = items[0][1].amount
            display = totals[ent.id]
            ev_ids = list(dict.fromkeys(e for _, m in items for e in m.amount.sources))
        elif items:
            q = QUnknown(reason="conflicting stock declarations")
            display = "conflicting amounts declared"
            ev_ids = list(dict.fromkeys(e for _, m in items for e in m.amount.sources))
            notes.append("Different opening amounts were declared; see open issues.")
        else:
            q = QUnknown(reason="total not stated")
            display = ""  # nothing said: the name alone
            ev_ids = list(ent.sources)
        for a in ordered:
            for m in a.movements:
                if m.batch_ref != ent.id or m.role == QuantityRole.starting_stock:
                    continue
                state = {
                    ExecutionStatus.planned: "planned",
                    ExecutionStatus.observed: "seen",
                    ExecutionStatus.reported_completed: "reported",
                }.get(a.execution_status, a.execution_status.value)
                notes.append(f"{m.role.value}: {format_quantity(m.amount, labels, totals)} ({state})")
        uses = [
            m
            for a in ordered
            if a.execution_status != ExecutionStatus.negated
            for m in a.movements
            if m.batch_ref == ent.id and m.role == QuantityRole.use
        ]
        stated = [m for m in uses if m.amount.kind not in {"unknown", "relative"}]
        if not items and stated and len(stated) == len(uses):
            # the stated additions are the amount to have ready (shown as said, never summed)
            display = " + ".join(format_quantity(m.amount, labels, totals) for m in stated)
            ev_ids = list(dict.fromkeys([*ev_ids, *(e for m in stated for e in m.amount.sources)]))
        elif not items and not stated:
            said = _said_amount(
                [ent.label.lower(), *(t.lower() for t in ent.raw_terms)], claims.claims, superseded
            )
            if said is not None:
                display = format_quantity(said, labels, totals)
                ev_ids = list(dict.fromkeys([*ev_ids, *said.sources]))
                notes.append("amount as the cook said it; no step shows it being measured")
        if ent.preparation_state:
            notes.append(f"preparation: {ent.preparation_state}")
        if _only_offered(ent, claims.claims, graph.actions):
            display = "(optional)" if q.kind == "unknown" else f"{display} (optional)"
            notes.append("optional: the cook offers it as a choice")
        ingredient_lines.append(
            IngredientLine(
                batch_id=ent.id,
                name=ent.label,
                raw_terms=ent.raw_terms,
                total=q,
                display=display,
                provenance=_provenance(q, evidence),
                evidence_ids=ev_ids,
                notes=notes,
            )
        )

    # every ingredient the cook names for this batch gets a line, even if no step moves it
    for name, c in _spoken_ingredients(claims.claims, superseded):
        if _listed(name, ingredient_lines):
            continue
        optional = c.modality in {Modality.optional, Modality.conditional}
        said = _said_amount([name], claims.claims, superseded)
        shown = format_quantity(said, labels, totals) if said is not None else None
        ingredient_lines.append(
            IngredientLine(
                batch_id=f"{recording.recording_id}:spoken:{re.sub(r'[^a-z0-9]+', '-', name)}",
                name=name,
                raw_terms=[x.text for x in c.arguments if (x.normalized or "").lower() == name],
                total=QUnknown(reason="total not stated"),
                display=(f"{shown} (optional)" if shown else "(optional)")
                if optional
                else (shown or ""),
                provenance="spoken",
                evidence_ids=[s.evidence_id for s in c.sources],
                notes=["named by the cook; no step shows how much"]
                + (["optional: the cook offers it as a choice"] if optional else []),
            )
        )
        diags.append(
            Diagnostic(
                code="render.spoken_ingredient_listed",
                severity=Severity.info,
                message=f"'{name}' is named in speech but moved by no step; listed with no amount",
                ids=[c.id],
                stage=Stage.render,
            )
        )

    # the food the dish is named after is an ingredient even when the cook only points at it
    main = _dish_food(recipe_title(recording, [i.name for i in ingredient_lines], claims))
    if main and main != "water" and not _listed(main, ingredient_lines):
        ingredient_lines.insert(
            0,
            IngredientLine(
                batch_id=f"{recording.recording_id}:dish:{re.sub(r'[^a-z0-9]+', '-', main)}",
                name=main,
                total=QUnknown(reason="total not stated"),
                display="",
                provenance="spoken",
                notes=["named in the dish's name; the cook points to it without naming it in a step"],
            ),
        )

    # ---- history ------------------------------------------------------------------
    history = []
    for a in ordered:
        objs = [labels.get(m.batch_ref, m.batch_ref) for m in a.movements] or [
            labels.get(e, e) for e in a.input_entity_ids
        ]
        summary = f"{a.predicate} {', '.join(dict.fromkeys(objs))}".strip()
        history.append(
            HistoryEntry(
                action_id=a.id,
                summary=summary,
                execution_status=a.execution_status,
                event_bounds_ms=a.event_bounds_ms,
                evidence_ids=list(a.evidence_ids),
            )
        )

    # ---- open issues --------------------------------------------------------------
    issues: list[OpenIssue] = []
    for eid in sorted(unnamed):
        for a in ordered:
            if eid not in a.input_entity_ids and all(m.batch_ref != eid for m in a.movements):
                continue
            starts = [evidence[x].start_ms for x in a.evidence_ids if x in evidence]
            t = a.event_bounds_ms[0] if a.event_bounds_ms else (min(starts) if starts else None)
            at = f" at {t // 60000}:{t // 1000 % 60:02d}" if t is not None else ""
            issues.append(
                OpenIssue(
                    id=f"render:unidentified:{eid}",
                    subject_id=step_for_action[a.id].id if a.id in step_for_action else None,
                    field="ingredient",
                    description=f"Unidentified material used{at}: seen in the recording but not named by the "
                    "cook, so it is not listed as an ingredient.",
                )
            )
            break
    # a standing "do not add X" next to a step that adds X is surfaced, never left silently contradictory
    for st in steps:
        if st.status != "prohibited" or st.action_ids:
            continue
        said = st.beginner_wording.lower()
        for other in steps:
            if other.status == "prohibited" or not other.action_ids:
                continue
            for name in {labels.get(i.batch_id, "").lower() for i in other.ingredients} - {""}:
                key = f"render:contradiction:{other.order}:{name}"
                if (f"do not add {name}" in said or f"keep {name} out" in said) and key not in {
                    i.id for i in issues
                }:
                    seen = "the video seems to show it going in" if other.replay else "this step adds it"
                    issues.append(
                        OpenIssue(
                            id=key,
                            subject_id=other.id,
                            field="execution_status",
                            description=f"Is {name} added here? In step {other.order} {seen}, but the cook "
                            f"also says not to add {name} (step {st.order}). Watch the clip; if unsure, "
                            f"leave the {name} out.",
                        )
                    )
    for u in graph.uncertainties:
        issues.append(
            OpenIssue(
                id=u.id,
                subject_id=(u.dependent_ids or [None])[0],
                description=u.description,
                alternatives=[str(x.get("label") or x.get("description") or x) for x in u.alternatives],
            )
        )
    # unresolved amounts and ledger bookkeeping are already said in the step and the ingredient line;
    # they stay diagnostics, not questions for the cook
    for sid, at in pointing_issues:
        issues.append(
            OpenIssue(
                id=f"render:pointing:{sid}",
                subject_id=sid,
                field="ingredient",
                description=f"Which ingredient is added at {at // 60000}:{at // 1000 % 60:02d}? The cook "
                "points to it without naming it; watch the clip.",
            )
        )
    for a in ordered:
        if a.execution_status == ExecutionStatus.planned and a.movements:
            issues.append(
                OpenIssue(
                    id=f"{a.id}:plan",
                    subject_id=a.id,
                    field="execution_status",
                    description="Described as a plan; the recording does not show it being done.",
                    evidence_ids=list(a.evidence_ids),
                )
            )
    # suggested transcript corrections stay visible, with their source span
    step_of_claim = {
        c: step_for_action[a.id] for a in ordered if a.id in step_for_action for c in a.claim_ids
    }
    for c in claims.claims:
        for note in c.uncertainty.competing_meanings:
            if note.startswith("Possibly misheard: "):
                host = step_of_claim.get(c.id)
                issues.append(
                    OpenIssue(
                        id=f"{c.id}:asr",
                        subject_id=host.id if host else c.id,
                        field="transcript",
                        description=note + (f" (step {host.order})" if host else ""),
                        evidence_ids=[s.evidence_id for s in c.sources],
                    )
                )
    # clips that could not be confirmed are left out; one note for the whole recipe
    reviewed: dict[str, RecipeStep] = {}
    for assoc in associations:
        if assoc.status != LinkStatus.needs_review:
            continue
        host = next(
            (
                step_for_action[a.id]
                for a in ordered
                if a.id in step_for_action
                and (
                    set(assoc.claim_ids) & set(a.claim_ids)
                    or set(assoc.observation_ids) & set(a.evidence_ids)
                )
            ),
            None,
        )
        if host is not None:
            reviewed.setdefault(host.id, host)
    if reviewed:
        orders = sorted(s.order for s in reviewed.values())
        issues.append(
            OpenIssue(
                id="replay:unconfirmed",
                field="association",
                description=(
                    f"Some video clips for step{'s' if len(orders) > 1 else ''} "
                    f"{', '.join(map(str, orders))} could not be matched to the narration with confidence, "
                    "so they are not shown."
                ),
            )
        )
    if ledger is not None:
        for i, d in enumerate(ledger.conflicts, 1):
            issues.append(
                OpenIssue(
                    id=f"ledger:conflict:{i}", field="ledger", description=d.message, evidence_ids=list(d.ids)
                )
            )
    placed = {c for a in actions for c in a.claim_ids}
    for c in claims.claims:
        if c.id in placed or c.id in superseded or c.context != ClaimContext.current_batch:
            continue
        if c.kind in QUALIFIER_KINDS or c.kind == ClaimKind.prohibition or c.modality == Modality.prohibited:
            continue
        if c.quantity is None and c.kind not in {ClaimKind.instruction, ClaimKind.action_mention}:
            continue  # intros, outcomes and asides are not questions for the cook
        if c.kind == ClaimKind.action_mention and not any(
            x.role in {"ingredient", "portion"} and not argument_refers(x) for x in c.arguments
        ):
            continue
        issues.append(
            OpenIssue(
                id=f"{c.id}:unplaced",
                subject_id=c.id,
                field="occurrence",
                description=f"Not placed in any step: “{c.original_text}”"
                + (f" ({c.translation_en})" if c.translation_en else ""),
                evidence_ids=[s.evidence_id for s in c.sources],
            )
        )
    # one question per thing: the same mishearing or sentence from two claims is asked once
    seen_text: set[str] = set()

    def _key(i: OpenIssue) -> str:
        return re.sub(r"\s*\([^()]*\)|\s*\[[^\]]*\]", "", i.description).strip()

    issues = [i for i in issues if not (_key(i) in seen_text or seen_text.add(_key(i)))]
    if claims.failed_spans:
        issues.append(
            OpenIssue(
                id="extraction:failed",
                field="extraction",
                description="Some speech could not be processed; details there are missing.",
                evidence_ids=list(claims.failed_spans),
            )
        )

    # ---- source index -------------------------------------------------------------
    source_index: dict[str, SourceIndexEntry] = {}
    for ev in recording.evidence:
        if isinstance(ev, SpeechEvidence | DisplayedTextEvidence):
            text = ev.text
        elif isinstance(ev, ObservationEvidence):
            text = (
                "; ".join(x for x in (ev.action_hint, ev.material_description, ev.state_description) if x)
                or None
            )
        elif isinstance(ev, GapEvidence):
            text = f"{ev.gap_kind}" + (f": {ev.note}" if ev.note else "")
        else:
            text = None
        source_index[ev.id] = SourceIndexEntry(
            kind=ev.kind, start_ms=ev.start_ms, end_ms=ev.end_ms, text=text
        )

    partial = bool(claims.failed_spans) or bool(ledger and ledger.conflicts)
    model_runs = ctx.model.usage() if (ctx.model is not None and wording_pass) else []
    out = RecipeOutput(
        recording_id=recording.recording_id,
        title=recipe_title(recording, [i.name for i in ingredient_lines], claims),
        language=recording.language_hint,
        ingredients=ingredient_lines,
        steps=steps,
        history=history,
        ledger=ledger,
        open_issues=issues,
        source_index=source_index,
        diagnostics=diags,
        model_runs=model_runs,
        partial=partial,
    )
    prompt_version = load_prompt(WORDING_PROMPT).id if wording_pass else None
    env = ctx.envelope(Stage.render, prompt_version=prompt_version)
    return Artifact[RecipeOutput](envelope=env, payload=out, diagnostics=diags)


def _visual_objects(a: Action, evidence: dict) -> list[str]:
    """Describe a visual-only occurrence from its observations, keeping identity hedged."""
    out: list[str] = []
    for eid in a.evidence_ids:
        ob = evidence.get(eid)
        if not isinstance(ob, ObservationEvidence) or not ob.material_description:
            continue
        text = ob.material_description
        if ob.ingredient_candidates:
            text += f" (possibly {' or '.join(ob.ingredient_candidates)})"
        out.append(text)
    if len(set(out)) > 1:
        return ["the mixture"]  # several shifting descriptions: do not guess one of them
    return [f"the {x}" for x in out[:1]]


def _merge_wording(a: list[OriginalWording], b: list[OriginalWording], ev_time) -> list[OriginalWording]:
    seen = {w.evidence_id for w in a}
    merged = a + [w for w in b if w.evidence_id not in seen]
    return sorted(merged, key=lambda w: ev_time(w.evidence_id))
