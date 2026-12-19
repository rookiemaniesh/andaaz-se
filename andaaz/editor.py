"""Verified editor pass: a model edits the rendered draft steps, code checks every edit.

The editor sees the draft steps with stable IDs (D1, D2, ...), protected amounts as placeholders
(``[[Q1]]``), the claims each step rests on and the ingredient list. It may merge, split, reword,
drop meaningless steps, add a connecting step a claim supports, and move a step by one position.
Code then checks each edited step and falls back to the draft wording wherever a check fails:

- every step cites at least one draft step or claim;
- no ingredient outside the ingredient list or the cited drafts, no new number or amount;
- every placeholder of a surviving draft appears exactly once, in a step that cites that draft;
- every prohibition and condition survives;
- no pronoun the cited drafts did not already have;
- a step added from a claim names that claim's action and food.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from pydantic import BaseModel

from andaaz.model import ModelError, ModelRequest
from andaaz.prompts import load_prompt
from andaaz.runtime import RunContext
from andaaz.schemas import (
    ActionGraph,
    Claim,
    ClaimKind,
    ClaimSet,
    Diagnostic,
    OriginalWording,
    RecipeOutput,
    RecipeStep,
    RecordingInput,
    Severity,
    Stage,
)

EDITOR_PROMPT = "editor"
MAX_UNUSED_CLAIMS = 20

_PLACEHOLDER = re.compile(r"\[\[Q\d+\]\]")
_NEGATION = re.compile(r"\b(not|no|never|don't|without|avoid)\b", re.I)
_CONDITION = re.compile(r"\b(until|if|unless|when|once|only)\b", re.I)
_PRONOUN = re.compile(r"\b(it|them|this|these|those|its)\b", re.I)
_NUMBER = re.compile(
    r"\d+(?:[.,/]\d+)?|\b(one|two|three|four|five|six|seven|eight|nine|ten|twenty|hundred|half|quarter|"
    r"dozen|couple|double|twice|few|several|little|pinch|handful)\b",
    re.I,
)
_UNITS = (
    r"(?:g|gm|grams?|kg|ml|l|litres?|liters?|cups?|spoonfuls?|spoons?|tablespoons?|teaspoons?|tbsp|tsp|"
    r"minutes?|mins?|seconds?|hours?|pieces?|loads?)"
)
_AMOUNT = re.compile(rf"(?:about |around |~)?\d+(?:[.,/]\d+)?(?:\s*{_UNITS}\b)?(?:\s*\([^)]*\))?", re.I)
_PAREN = re.compile(r"\([^)]*\)")
_COAT = re.compile(r"^\s*(roll|coat|dust)\b.*\bin\b", re.I)
_SHAPE = re.compile(r"\b(shape|form|make|roll)\b.*\bballs?\b", re.I)
# foods the editor might name that the lexicon does not list
COMMON_FOODS = {
    "salt",
    "water",
    "oil",
    "butter",
    "flour",
    "cream",
    "honey",
    "nuts",
    "raisins",
    "cashews",
    "pistachios",
    "saffron",
    "khoya",
    "mawa",
    "condensed milk",
    "egg",
    "eggs",
    "curd",
    "yogurt",
    "vanilla",
    "chocolate",
    "cocoa",
    "semolina",
    "coconut",
    "jaggery",
    "sugar",
    "milk",
    "ghee",
    "cardamom",
    "rice",
    "papaya",
    "batasha",
    "custard powder",
    "rice flour",
    "almonds",
    "dates",
}


class EditedStep(BaseModel):
    text: str
    sources: list[str] = []


class DroppedDraft(BaseModel):
    id: str
    reason: str = ""


class EditorResult(BaseModel):
    steps: list[EditedStep] = []
    dropped: list[DroppedDraft] = []


@dataclass
class _Draft:
    did: str
    index: int
    step: RecipeStep
    masked: str
    holders: dict[str, str]  # placeholder -> protected text
    claims: list[Claim]
    time_ms: int
    negated: bool = False
    conditions: list[str] = field(default_factory=list)


def editor_enabled() -> bool:
    return os.environ.get("ANDAAZ_EDITOR", "1") not in {"0", "false", "off"}


def _diag(code: str, severity: Severity, message: str, ids: list[str] | None = None) -> Diagnostic:
    return Diagnostic(code=code, severity=severity, message=message, ids=ids or [], stage=Stage.render)


def _foods(text: str, vocabulary: list[str]) -> set[str]:
    found, rest = set(), f" {re.sub(r'[^a-z ]', ' ', text.lower())} "
    for f in vocabulary:
        if f" {f} " in rest:
            found.add(f)
            rest = rest.replace(f" {f} ", " ")
    return found


def _vocabulary(recipe: RecipeOutput) -> list[str]:
    from andaaz.lexicon import FOODS
    from andaaz.render import EXTRA_FOODS

    words = {en.lower() for _, en in FOODS.values()} | {w.lower() for w in EXTRA_FOODS} | COMMON_FOODS
    words |= {line.name.lower() for line in recipe.ingredients}
    return sorted(words, key=len, reverse=True)


def _mask(text: str, uses: list[str], counter: list[int]) -> tuple[str, dict[str, str]]:
    holders: dict[str, str] = {}

    def hold(m: re.Match) -> str:
        counter[0] += 1
        key = f"[[Q{counter[0]}]]"
        holders[key] = m.group(0)
        return key

    for disp in sorted({u for u in uses if u and u in text}, key=len, reverse=True):
        text = re.sub(re.escape(disp), hold, text)
    text = _PAREN.sub(lambda m: m.group(0) if _PLACEHOLDER.fullmatch(m.group(0)) else hold(m), text)
    parts = _PLACEHOLDER.split(text)
    keys = _PLACEHOLDER.findall(text)
    out = _AMOUNT.sub(hold, parts[0])
    for k, p in zip(keys, parts[1:], strict=True):
        out += k + _AMOUNT.sub(hold, p)
    return out, holders


def _drafts(
    recipe: RecipeOutput, claims: ClaimSet, graph: ActionGraph, recording: RecordingInput
) -> list[_Draft]:
    by_claim = {c.id: c for c in claims.claims}
    by_action = {a.id: a for a in graph.actions}
    start = {ev.id: ev.start_ms for ev in recording.evidence}
    counter = [0]
    out: list[_Draft] = []
    for i, s in enumerate(recipe.steps):
        cids: list[str] = []
        for aid in s.action_ids:
            for cid in by_action[aid].claim_ids if aid in by_action else []:
                if cid not in cids:
                    cids.append(cid)
        evs = {w.evidence_id for w in s.original_wording}
        if s.status == "prohibited" or not cids:
            for c in claims.claims:
                if (
                    c.id not in cids
                    and {sp.evidence_id for sp in c.sources} & evs
                    and (c.kind == ClaimKind.prohibition or not cids)
                ):
                    cids.append(c.id)
        cl = [by_claim[c] for c in cids if c in by_claim]
        masked, holders = _mask(s.beginner_wording, [u.display for u in s.ingredients], counter)
        times = [start[e] for e in evs if e in start] + [
            start[sp.evidence_id] for c in cl for sp in c.sources if sp.evidence_id in start
        ]
        out.append(
            _Draft(
                did=f"D{i + 1}",
                index=i,
                step=s,
                masked=masked,
                holders=holders,
                claims=cl,
                time_ms=min(times) if times else 10**12,
                negated=s.status == "prohibited" or bool(_NEGATION.search(_PLACEHOLDER.sub(" ", masked))),
                conditions=sorted({m.lower() for m in _CONDITION.findall(_PLACEHOLDER.sub(" ", masked))}),
            )
        )
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s\[\]]", " ", text.lower())).strip()


def dedupe_prohibitions(drafts: list[_Draft]) -> tuple[list[_Draft], list[_Draft]]:
    """The same "Do not …" said twice is one rule: keep the first, drop repeats (deterministic)."""
    seen: set[str] = set()
    keep, gone = [], []
    for d in drafts:
        key = _norm(d.masked).replace(" the ", " ") if d.negated and not d.holders else None
        if key and key in seen:
            gone.append(d)
            continue
        if key:
            seen.add(key)
        keep.append(d)
    return keep, gone


def _quote(c: Claim) -> dict:
    return {
        "id": c.id,
        "said": c.original_text[:160],
        "gist": (c.translation_en or c.predicate or "")[:120],
    }


def build_request(
    drafts: list[_Draft], unused: list[Claim], recipe: RecipeOutput, times: dict[str, int] | None = None
) -> ModelRequest:
    prompt = load_prompt(EDITOR_PROMPT)
    ingredients = [line.name for line in recipe.ingredients]
    draft = [{"id": d.did, "text": d.masked, "claims": [_quote(c) for c in d.claims[:4]]} for d in drafts]
    extra = [_quote(c) | {"time_s": (times or {}).get(c.id, 0) // 1000} for c in unused]
    user = (
        "<ingredients>\n" + json.dumps(ingredients, ensure_ascii=False) + "\n</ingredients>\n"
        "<draft>\n" + json.dumps(draft, ensure_ascii=False, indent=1) + "\n</draft>\n"
        "<unused_claims>\n" + json.dumps(extra, ensure_ascii=False, indent=1) + "\n</unused_claims>\n"
        "Return the edited steps as JSON."
    )
    return ModelRequest(
        stage=Stage.render,
        prompt_version=prompt.id,
        system=prompt.text,
        user_text=user,
        role="reason",
        max_tokens=4000,
    )


@dataclass
class _Item:
    text: str
    drafts: list[_Draft]
    claims: list[Claim]
    edited: bool


def verify_step(
    item: EditedStep,
    drafts: dict[str, _Draft],
    claim_pool: dict[str, Claim],
    allowed_foods: set[str],
    vocabulary: list[str],
) -> tuple[bool, str]:
    """One edited step against its cited sources; ``(ok, reason)``."""
    text = item.text.strip()
    if not text:
        return False, "empty text"
    cited = [drafts[s] for s in item.sources if s in drafts]
    cited_claims = [claim_pool[s] for s in item.sources if s in claim_pool]
    if not item.sources or len(cited) + len(cited_claims) != len(item.sources):
        return False, "missing or unknown citation"
    own = {k for d in cited for k in d.holders}
    used = _PLACEHOLDER.findall(text)
    if any(k not in own for k in used) or len(used) != len(set(used)):
        return False, "placeholder not from a cited draft"
    bare = _PLACEHOLDER.sub(" ", text)
    source_text = " ".join(_PLACEHOLDER.sub(" ", d.masked) for d in cited)
    have = sorted(m.group(0).lower() for m in _NUMBER.finditer(source_text))
    for m in _NUMBER.finditer(bare):
        if m.group(0).lower() not in have:
            return False, f"new amount '{m.group(0)}'"
    named = _foods(bare, vocabulary)
    from_sources = _foods(source_text, vocabulary)
    for c in cited_claims:
        from_sources |= _foods(" ".join((a.normalized or a.text) for a in c.arguments), vocabulary)
        from_sources |= _foods(c.translation_en or "", vocabulary)
    for f in named - from_sources:
        if f not in allowed_foods:
            return False, f"new ingredient '{f}'"
    if any(d.negated for d in cited) and not _NEGATION.search(bare):
        return False, "prohibition lost"
    conds = {c for d in cited for c in d.conditions}
    if conds - {m.lower() for m in _CONDITION.findall(bare)}:
        return False, "condition lost"
    if _PRONOUN.search(bare) and not any(_PRONOUN.search(d.masked) for d in cited):
        return False, "unresolved pronoun"
    if not cited:  # a step added from claims must say what the claim says
        verbs = {(c.predicate or "").lower()[:4] for c in cited_claims if c.predicate}
        if not any(v and v in bare.lower() for v in verbs):
            return False, "added step does not match its claim's action"
        if not named or not named & from_sources:
            return False, "added step does not name its claim's food"
    return True, "ok"


def _merge_steps(rid: str, n: int, item: _Item, recording: RecordingInput, graph: ActionGraph) -> RecipeStep:
    text = item.text
    if item.drafts:
        base = item.drafts[0].step.model_copy(deep=True)
        for d in item.drafts[1:]:
            s = d.step
            base.action_ids += [a for a in s.action_ids if a not in base.action_ids]
            seen = {w.evidence_id for w in base.original_wording}
            base.original_wording += [w for w in s.original_wording if w.evidence_id not in seen]
            base.ingredients += [u for u in s.ingredients if u not in base.ingredients]
            for k, v in s.field_evidence.items():
                base.field_evidence.setdefault(k, [])
                base.field_evidence[k] += [e for e in v if e not in base.field_evidence[k]]
            base.unresolved += [u for u in s.unresolved if u not in base.unresolved]
            base.beginner_checks += [u for u in s.beginner_checks if u not in base.beginner_checks]
            base.replay += [r for r in s.replay if r not in base.replay]
            base.milestones += [m for m in s.milestones if m not in base.milestones]
            if base.status == "prohibited" and s.status != "prohibited":
                base.status, base.execution_status, base.execution_basis = (
                    s.status,
                    s.execution_status,
                    s.execution_basis,
                )
        if (
            any(d.step.status == "prohibited" for d in item.drafts)
            and _NEGATION.search(text)
            and all(d.step.status == "prohibited" or not d.step.action_ids for d in item.drafts)
        ):
            base.status = "prohibited"
    else:
        speech = {ev.id: ev for ev in recording.evidence}
        evs = [sp.evidence_id for c in item.claims for sp in c.sources]
        wording = []
        for e in dict.fromkeys(evs):
            ev = speech.get(e)
            if ev is not None and getattr(ev, "text", None):
                wording.append(OriginalWording(evidence_id=e, text=ev.text))
        cids = {c.id for c in item.claims}
        acts = [a for a in graph.actions if cids & set(a.claim_ids)]
        base = RecipeStep(
            id="x",
            order=0,
            original_wording=wording,
            beginner_wording="",
            action_ids=[a.id for a in acts],
            execution_status=acts[0].execution_status if acts else None,
            execution_basis=list(acts[0].execution_basis) if acts else [],
            field_evidence={"editor_claim": list(dict.fromkeys(evs))},
        )
    base.id = f"{rid}:estep:{n}"
    base.order = n
    base.beginner_wording = text
    return base


def run_editor(
    ctx: RunContext, recording: RecordingInput, claims: ClaimSet, graph: ActionGraph, recipe: RecipeOutput
) -> list[Diagnostic]:
    """Edit ``recipe.steps`` in place; returns ``editor.*`` diagnostics."""
    diags: list[Diagnostic] = []
    if not recipe.steps:
        return diags
    all_drafts = _drafts(recipe, claims, graph, recording)
    drafts, repeats = dedupe_prohibitions(all_drafts)
    for d in repeats:
        diags.append(
            _diag(
                "editor.duplicate_prohibition",
                Severity.info,
                f"repeat of a rule dropped: {d.did}",
                [d.step.id],
            )
        )
    by_did = {d.did: d for d in drafts}
    used_claims = {c.id for d in all_drafts for c in d.claims}
    start = {ev.id: ev.start_ms for ev in recording.evidence}
    ctime = {
        c.id: min((start[sp.evidence_id] for sp in c.sources if sp.evidence_id in start), default=0)
        for c in claims.claims
    }
    unused = sorted(
        (
            c
            for c in claims.claims
            if c.id not in used_claims
            and c.kind in {ClaimKind.action_mention, ClaimKind.instruction, ClaimKind.outcome}
        ),
        key=lambda c: ctime.get(c.id, 0),
    )[:MAX_UNUSED_CLAIMS]
    pool = {c.id: c for d in drafts for c in d.claims} | {c.id: c for c in unused}
    vocabulary = _vocabulary(recipe)
    allowed = {line.name.lower() for line in recipe.ingredients} | {
        t.lower() for line in recipe.ingredients for t in line.raw_terms
    }

    result: EditorResult | None = None
    if ctx.model is not None and editor_enabled():
        try:
            from andaaz.structured_items import complete_items

            result = complete_items(
                ctx.model, build_request(drafts, unused, recipe, ctime), EditorResult
            ).value
        except (ModelError, ValueError) as exc:
            diags.append(_diag("editor.failed", Severity.warning, f"editor unavailable: {str(exc)[:160]}"))

    items: list[_Item] = []
    accepted = fallback = 0
    if result is not None:
        placed: set[str] = set()
        for es in result.steps:
            ok, why = verify_step(es, by_did, pool, allowed, vocabulary)
            keys = _PLACEHOLDER.findall(es.text)
            if ok and placed & set(keys):
                ok, why = False, "placeholder used twice"
            if not ok:
                fallback += 1
                diags.append(
                    _diag("editor.step_rejected", Severity.info, f"'{es.text[:60]}': {why}", es.sources)
                )
                continue
            placed |= set(keys)
            items.append(
                _Item(
                    es.text.strip(),
                    [by_did[s] for s in es.sources if s in by_did],
                    [pool[s] for s in es.sources if s in pool and s not in by_did],
                    True,
                )
            )
        # a surviving draft keeps all its placeholders, else every step citing it falls back
        for d in drafts:
            citing = [it for it in items if d in it.drafts]
            if citing and any(k not in " ".join(it.text for it in citing) for k in d.holders):
                for it in citing:
                    if it in items:
                        items.remove(it)
                        fallback += 1
                        diags.append(
                            _diag(
                                "editor.step_rejected",
                                Severity.info,
                                f"'{it.text[:60]}': lost a protected amount of {d.did}",
                                [d.did],
                            )
                        )
        accepted = len(items)
        dropped_ok = {x.id for x in result.dropped}
    else:
        dropped_ok = set()

    covered = {d.did for it in items for d in it.drafts}
    for d in drafts:
        if d.did in covered:
            continue
        if d.did in dropped_ok and not d.holders and not d.negated and not d.conditions:
            diags.append(
                _diag(
                    "editor.dropped",
                    Severity.info,
                    f"{d.did} '{d.masked[:60]}' dropped as empty",
                    [d.step.id],
                )
            )
            continue
        if result is not None:
            fallback += 1
            diags.append(
                _diag("editor.fallback", Severity.info, f"{d.did} kept in draft wording", [d.step.id])
            )
        items.append(_Item(d.masked, [d], [], False))

    # order: by the earliest draft each item cites; claim-only items by time among the drafts
    def anchor(it: _Item) -> tuple:
        if it.drafts:
            return (min(d.index for d in it.drafts), 0)
        t = min(ctime.get(c.id, 0) for c in it.claims)
        before = [d.index for d in drafts if d.time_ms <= t]
        return (max(before) if before else -1, 1)

    # video order first; the editor may only swap two neighbours (never a coating before shaping)
    final = sorted(items, key=anchor)
    pos = {id(it): k for k, it in enumerate(items) if it.edited}
    swapped = 0
    k = 0
    while k < len(final) - 1:
        a, b = final[k], final[k + 1]
        if (
            id(a) in pos
            and id(b) in pos
            and pos[id(b)] + 1 == pos[id(a)]
            and not (_COAT.search(b.text) and _SHAPE.search(a.text) and not _COAT.search(a.text))
        ):
            final[k], final[k + 1] = b, a
            swapped += 1
            k += 2
            continue
        k += 1
    if swapped:
        diags.append(_diag("editor.reordered", Severity.info, f"{swapped} neighbouring step pair(s) swapped"))

    rid = recording.recording_id
    new_steps: list[RecipeStep] = []
    old_to_new: dict[str, str] = {}
    for n, it in enumerate(final, 1):
        filled = it.text
        for d in it.drafts:
            for k, v in d.holders.items():
                filled = filled.replace(k, v)
        it.text = filled
        step = _merge_steps(rid, n, it, recording, graph)
        new_steps.append(step)
        for d in it.drafts:
            old_to_new.setdefault(d.step.id, f"{rid}:step:{n}")
    for d in repeats:  # references to a dropped repeat go to the rule it repeats
        twin = next(
            (
                x
                for x in drafts
                if x.negated
                and _norm(x.masked).replace(" the ", " ") == _norm(d.masked).replace(" the ", " ")
            ),
            None,
        )
        if twin is not None and twin.step.id in old_to_new:
            old_to_new[d.step.id] = old_to_new[twin.step.id]
    old_ids = {s.id for s in recipe.steps}
    recipe.steps = new_steps
    raw = recipe.model_dump_json()
    raw = re.sub(
        r'"([^"]+:step:\d+)"',
        lambda m: json.dumps(old_to_new.get(m.group(1), m.group(1))) if m.group(1) in old_ids else m.group(0),
        raw,
    )
    raw = raw.replace(f"{rid}:estep:", f"{rid}:step:")
    fresh = RecipeOutput.model_validate_json(raw, context={"trusted_artifact": True})
    recipe.steps = fresh.steps
    recipe.open_issues = fresh.open_issues
    diags.append(
        _diag(
            "editor.summary",
            Severity.info,
            f"drafts {len(all_drafts)}, steps {len(new_steps)}, "
            f"edited accepted {accepted}, fallback {fallback}"
            f"{', editor off' if result is None else ''}",
        )
    )
    return diags
