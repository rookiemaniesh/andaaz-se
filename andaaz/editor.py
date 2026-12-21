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

A step only the camera saw (no cited speech, no claim) is dropped unless an accepted edit joins it to
something the cook said: whether the model keeps or drops such steps varies between runs, the
cook's words do not. A recording with no spoken step at all keeps what the camera saw.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from pydantic import BaseModel

from andaaz.model import ModelError, ModelRequest
from andaaz.prompts import load_prompt
from andaaz.referring import ingredient_name
from andaaz.render import is_transfer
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


MELTING = {"jaggery", "gur", "ghee", "butter", "sugar", "chocolate", "batasha"}
_MELT_WORDS = re.compile(
    r"पिघ|pighl|pighal|\bmelt|मेल्ट|गल(?:ा|ाना|ाने|ाओ|ाएं|ेगा|ेगी|\s)|\bgal(?:a|na|ne|ao)\b", re.I
)
_IT = re.compile(r"\bit\b", re.I)


def _objects(c: Claim) -> list[str]:
    return [
        (x.normalized or x.text).strip().lower()
        for x in c.arguments
        if x.role in {"ingredient", "mixture", "portion"} and (x.normalized or x.text)
    ]


def _said_by(drafts: dict[str, _Draft], pool: dict[str, Claim], sources: list[str]) -> str:
    cited = [
        c for s in sources for c in (drafts[s].claims if s in drafts else [pool[s]] if s in pool else [])
    ]
    masked = " ".join(drafts[s].masked for s in sources if s in drafts)
    return masked + " " + " ".join(c.translation_en or "" for c in cited)


def strip_new_condition(
    es: EditedStep, drafts: dict[str, _Draft], pool: dict[str, Claim]
) -> tuple[EditedStep, str | None]:
    """An "… and cook until melted" the sources never say is cut off rather than failing the whole step."""
    said = _said_by(drafts, pool, es.sources)
    for m in _CONDITION.finditer(es.text):
        w = m.group(0).lower()
        if w in {"only", "once"} or re.search(rf"\b{w}\b", said, re.I):
            continue
        head = es.text[: m.start()]
        head = re.sub(r"(,?\s+and\s+\w+)?\s*$", "", head)  # "… and cook" goes with its clause
        if len(head.split()) < 2:
            return es, None
        text = head.rstrip(" ,") + "."
        return EditedStep(
            text=text, sources=es.sources
        ), f"'{es.text}' → '{text}' (condition not in the sources)"
    return es, None


def resolve_pronoun(
    es: EditedStep, drafts: dict[str, _Draft], pool: dict[str, Claim], allowed: set[str]
) -> tuple[EditedStep, str | None]:
    """ "melt it" → "melt the jaggery" when the cited claims make the listed ingredient unambiguous
    (a melting verb prefers the one ingredient that melts); otherwise the text is left for the checks."""
    if not _IT.search(es.text):
        return es, None
    cited = [
        c for s in es.sources for c in (drafts[s].claims if s in drafts else [pool[s]] if s in pool else [])
    ]
    names = list(dict.fromkeys(o for c in cited for o in _objects(c) if o in allowed))
    if len(names) > 1 and re.search(r"\bmelt", es.text, re.I):
        names = [n for n in names if n in MELTING]
    if len(names) != 1:
        return es, None
    text = _IT.sub(f"the {names[0]}", es.text)
    return EditedStep(text=text, sources=es.sources), f"'it' read as '{names[0]}' from the cited claims"


@dataclass
class _Item:
    text: str
    drafts: list[_Draft]
    claims: list[Claim]
    edited: bool


def _word_before(text: str, key: str) -> str:
    words = re.findall(r"[\w\[\]]+", text[: text.find(key)])
    return words[-1].lower() if words else ""


def _destination(text: str) -> str | None:
    if not re.match(r"^(add|put|pour|transfer|sprinkle)\b", text, re.I):
        return None
    m = re.search(
        r"\b(?:into|onto|to|in)\s+(?:(?:the|a|an)\s+)?(.+?)(?:[.,;!]|\s+(?:and|then|until|with)\b|$)",
        text,
        re.I,
    )
    return m.group(1).lower() if m else None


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
    for d in cited:  # a note in brackets stays on the word it qualifies ("the sugar (a little)")
        for key, held in d.holders.items():
            if (
                held.startswith("(")
                and key in text
                and _word_before(text, key) != _word_before(d.masked, key)
            ):
                return False, "bracketed note moved off its word"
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
    if cited and bool(_NEGATION.search(bare)) != any(d.negated for d in cited):
        return False, "prohibition lost" if not _NEGATION.search(bare) else "new prohibition"
    transfers = [d for d in cited if any(is_transfer(c.predicate or "") for c in d.claims)]
    if len(transfers) > 1 and not set.intersection(
        *[{w.evidence_id for w in d.step.original_wording} for d in transfers]
    ):
        return False, "separate transfers"
    for d in cited:
        dest = _destination(d.masked)
        if dest and _destination(bare) != dest:
            return False, "changed destination"
    # A food elsewhere in the recipe cannot justify substituting it in this step.
    established = _foods(source_text, vocabulary) & allowed_foods
    evidence = {
        a.normalized.lower()
        for d in cited
        for c in d.claims
        for a in c.arguments
        if a.normalized and a.role in {"ingredient", "mixture", "portion"}
    }
    if established and (established - named or named - from_sources - evidence):
        return False, "changed ingredient"
    for f in named - from_sources:
        if f not in allowed_foods:
            return False, f"new ingredient '{f}'"
    conds = {c for d in cited for c in d.conditions}
    if conds - {m.lower() for m in _CONDITION.findall(bare)}:
        return False, "condition lost"
    said = (
        " ".join((c.translation_en or "") for d in cited for c in d.claims)
        + " "
        + " ".join((c.translation_en or "") for c in cited_claims)
    )
    new_conds = {m.lower() for m in _CONDITION.findall(bare)} - conds - {"only", "once"}
    if any(not re.search(rf"\b{w}\b", said, re.I) for w in new_conds):
        return False, "new condition"
    if _PRONOUN.search(bare) and not any(_PRONOUN.search(d.masked) for d in cited):
        return False, "unresolved pronoun"
    if not cited:  # a step added from claims must say what the claim says
        verbs = {(c.predicate or "").lower()[:4] for c in cited_claims if c.predicate}
        if not any(v and v in bare.lower() for v in verbs):
            return False, "added step does not match its claim's action"
        if not named or not named & from_sources:
            return False, "added step does not name its claim's food"
    return True, "ok"


def melt_steps(items: list[_Item], recipe: RecipeOutput, claims: ClaimSet, allowed: set[str]):
    """A melting ingredient that is used, with the cook saying it melts ("gud pighla"), gets its own
    "Melt the …" step citing that claim. Never without such a claim."""
    out: list[tuple[_Item, str]] = []
    said = " ".join(it.text.lower() for it in items)
    for line in recipe.ingredients:
        name = line.name.lower()
        if name not in MELTING or not re.search(rf"\b{re.escape(name)}\b", said):
            continue
        if re.search(rf"\bmelts?\b[^.]*\b{re.escape(name)}\b|\b{re.escape(name)}\b[^.]*\bmelts?\b", said):
            continue
        terms = {name, *(t.lower() for t in line.raw_terms)}
        support = [
            c
            for c in claims.claims
            if c.modality.value not in {"negated", "prohibited"}
            and _MELT_WORDS.search(f"{c.original_text} {c.predicate or ''}")
            and (
                set(_objects(c)) & terms
                or any(t in c.original_text.lower() for t in terms if not t.isascii())
            )
        ]
        if support:
            c = support[0]
            out.append((_Item(f"Melt the {name}.", [], [c], False), f"'Melt the {name}' from claim {c.id}"))
    return out


_REMOVAL = re.compile(r"^\s*(remove|scoop|discard|take out|throw)\b", re.I)
_PARTS = r"(seeds?|peel|skin|soft middle)"


def removed_parts_stay_removed(items: list[_Item], foods: list[str]) -> list[str]:
    """Once the seeds of the papaya are scooped out, a later "Grind the papaya seed" grinds the papaya:
    a removed part is never the object of a later cooking step."""
    notes: list[str] = []
    removed: dict[str, str] = {}  # part -> food it came from
    for it in items:
        low = it.text.lower()
        if _REMOVAL.search(low):
            food = next((f for f in foods if re.search(rf"\b{re.escape(f)}\b", low)), None)
            for part in re.findall(rf"\b{_PARTS}\b", low):
                if food:
                    removed[part.rstrip("s")] = food
            continue
        for part, food in removed.items():
            rx = re.compile(rf"\bthe (?:{re.escape(food)} )?{re.escape(part)}s?\b", re.I)
            if rx.search(it.text):
                new = rx.sub(f"the {food}", it.text)
                notes.append(f"'{it.text}' → '{new}' (the {part} was removed earlier)")
                it.text = new
    return notes


def _mentions(text: str, name: str) -> bool:
    return bool(re.search(rf"\b{re.escape(name)}\b", text, re.I))


def _adds(text: str, name: str) -> bool:
    m = re.match(r"^\s*(add|put|pour|take)\b(?P<obj>[^.]*?)(\b(to|into|in)\b|$|\.)", text, re.I)
    return bool(m and _mentions(m.group("obj"), name))


def place_melts(final: list[_Item], melts: list[_Item]) -> list[str]:
    """A code-made "Melt the X" goes where its claim's time puts it, but never after the first step that
    uses X; when that step follows directly, the two read as one: "Melt the X, then add …"."""
    notes: list[str] = []
    for m in melts:
        if m not in final:
            continue
        name = re.sub(r"^Melt the |\.$", "", m.text)
        others = [it for it in final if it is not m and not _NEGATION.search(it.text)]
        # "Add the jaggery" puts it in (melting comes after); "add the coconut to the jaggery" uses it
        adds = [it for it in others if _adds(it.text, name)]
        users = [it for it in others if _mentions(it.text, name) and it not in adds]
        if adds and final.index(m) < final.index(adds[0]):
            final.remove(m)
            final.insert(final.index(adds[0]) + 1, m)
            notes.append(f"'{m.text}' moved after the {name} goes in")
        if not users:
            continue
        first = users[0]
        if final.index(m) > final.index(first):
            final.remove(m)
            final.insert(final.index(first), m)
            notes.append(f"'{m.text}' moved before the first use of the {name}")
        k = final.index(m)
        nxt = final[k + 1] if k + 1 < len(final) else None
        if nxt is first and not re.search(r"\bmelts?\b", first.text, re.I):
            body = first.text[:1].lower() + first.text[1:]
            final[k + 1] = _Item(f"Melt the {name}, then {body}", first.drafts, first.claims + m.claims, True)
            final.pop(k)
            notes.append(f"'Melt the {name}' joined to the step that uses it")
    return notes


_OPTIONAL_TAIL = re.compile(r"^(?P<body>.*?)\s*\(optional\)\s*(?P<end>[.!]?)\s*$", re.I)


def optional_first(text: str) -> str:
    """ "Add the rice flour (…) (optional)." → "Optionally, add the rice flour (…)." """
    m = _OPTIONAL_TAIL.match(text)
    if not m or not m.group("body"):
        return text
    body = m.group("body")
    return f"Optionally, {body[:1].lower()}{body[1:]}{m.group('end') or '.'}"


_VAGUE = re.compile(
    r"^\s*(put|add|take|transfer|pour)\s+(everything|it all|all of it|(the\s+)?contents\s+of\s+the\s+\w+)"
    r"(\s+(to|into|in)\s+the\s+[\w ]+)?\s*\.?\s*$",
    re.I,
)
_GROUND = re.compile(r"^\s*(grind|blend|puree|mash)\s+the\s+([\w ]+?)\s*[.,]", re.I)
_CRUSH_POWDER = re.compile(r"\b(crush|pound|grind)\s+the\s+(\w+)\s+powder\b", re.I)


def tidy_objects(items: list[_Item], foods: list[str]) -> tuple[list[_Item], list[str]]:
    """Name what vague steps move, or drop them; once a food is ground it is "the mixture".

    - "Add the contents of the jar" after "Grind the papaya" → "Transfer the ground papaya to the pan."
    - "Put everything." with no named object → dropped (no amount, rule or condition is lost).
    - "Crush the cardamom powder" → "Crush the cardamom" (powder is what crushing makes).
    - "Add the milk to the papaya" after the papaya was ground → "… to the mixture"."""
    out: list[_Item] = []
    notes: list[str] = []
    ground: str | None = None
    crushed: set[str] = set()
    for it in items:
        text = it.text
        here = {m.group(2).lower() for m in _CRUSH_POWDER.finditer(text)}
        new = text
        for x in here:  # crushing makes the powder: before it, it is the cardamom itself
            new = re.sub(rf"\b{re.escape(x)} powder\b", x, new, flags=re.I)
        for x in crushed - here:  # after it, the powder is the crushed cardamom
            new = re.sub(rf"\bthe {re.escape(x)} powder\b", f"the crushed {x}", new, flags=re.I)
        crushed |= here
        if ground and re.match(r"^\s*(add|pour|put)\b", new, re.I):
            new = re.sub(rf"\b(to|into) the {re.escape(ground)}\b", r"\1 the mixture", new)
        if _VAGUE.match(new):
            protected = _PLACEHOLDER.search(new) or _NEGATION.search(new) or _CONDITION.search(new)
            if ground and re.search(r"contents", new, re.I):
                new = f"Transfer the ground {ground} to the pan."
            elif not protected:
                notes.append(f"'{text}' dropped: it names nothing to move")
                continue
        if new != text:
            notes.append(f"'{text}' → '{new}'")
            it.text = new
        g = _GROUND.match(it.text + " ")
        if g and g.group(2).lower() in foods:
            ground = g.group(2).lower()
        out.append(it)
    return out, notes


_PARTICLES = {"down", "up", "out", "off", "well", "again", "through", "over"}
_NO_MERGE_VERBS = {"add", "pour", "put", "sprinkle", "use", "mix", "take", "transfer"}


def _verb_object(text: str) -> tuple[str, str]:
    words = re.sub(r"[.!]+$", "", text.strip()).split()
    if not words:
        return "", ""
    rest = [w.lower() for w in words[1:] if w.lower() not in _PARTICLES and w.lower() not in {"the", "a"}]
    return words[0].lower(), " ".join(rest)


def merge_adjacent(items: list[_Item]) -> tuple[list[_Item], list[str]]:
    """Neighbouring steps with the same verb on the same object are one step: "Cook the mixture." +
    "Cook down the mixture." → "Cook down the mixture." Never across a prohibition, an addition or a
    different stop condition (any extra words, such as "until …", keep the steps apart)."""
    out: list[_Item] = []
    notes: list[str] = []
    for it in items:
        prev = out[-1] if out else None
        if prev is not None:
            v1, o1 = _verb_object(prev.text)
            v2, o2 = _verb_object(it.text)
            negated = any(_NEGATION.search(x.text) or any(d.negated for d in x.drafts) for x in (prev, it))
            stops = {
                json.dumps(d.step.stop_condition.model_dump(mode="json"), sort_keys=True)
                for x in (prev, it)
                for d in x.drafts
                if d.step.stop_condition is not None
            }
            if v1 and v1 == v2 and o1 == o2 and v1 not in _NO_MERGE_VERBS and not negated and len(stops) <= 1:
                keep = it.text if len(it.text) > len(prev.text) else prev.text
                notes.append(f"'{prev.text}' + '{it.text}' → '{keep}'")
                out[-1] = _Item(
                    keep,
                    prev.drafts + [d for d in it.drafts if d not in prev.drafts],
                    prev.claims + [c for c in it.claims if c not in prev.claims],
                    prev.edited or it.edited,
                )
                continue
        out.append(it)
    return out, notes


def _camera_only(d: _Draft) -> bool:
    return not d.claims and not d.step.original_wording and d.step.status != "prohibited"


def drop_camera_only(items: list[_Item]) -> tuple[list[_Item], list[str]]:
    """Steps the cook never spoke of are dropped unless an edit joined them to a spoken source (a draft with
    the cook's words, or a claim). Never a step with an amount, a rule or a condition; never when nothing
    in the recipe is spoken (a silent cook)."""
    if not any(not _camera_only(d) for it in items for d in it.drafts):
        return items, []
    keep: list[_Item] = []
    notes: list[str] = []
    for it in items:
        if (
            it.drafts
            and not it.claims
            and all(_camera_only(d) and not (d.holders or d.negated or d.conditions) for d in it.drafts)
        ):
            notes.append(f"'{it.text}' dropped: only the camera shows it, the cook never said it")
            continue
        keep.append(it)
    return keep, notes


_ADDING = re.compile(r"^\s*(add|put|pour|sprinkle)\b", re.I)
_KEEP_GOING = {
    "cook": "cooking",
    "stir": "stirring",
    "simmer": "simmering",
    "boil": "boiling",
    "fry": "frying",
    "roast": "roasting",
    "heat": "heating",
}
_VESSEL = re.compile(
    r"\b(?:(\w+)\s+)?(pan|pot|kadai|kadhai|karahi|wok|bowl|jar|tray|plate|vessel|saucepan|skillet|tawa)\b",
    re.I,
)
_OTHER_VESSEL = {"another", "other", "second", "third", "new", "different", "separate", "clean", "bigger"}


def _plain(it: _Item, amounts_ok: bool = False) -> bool:
    """No rule, no condition, no stop cue, nothing optional or conditional, and (unless the step is
    kept whole) no amount that a merge could lose."""
    filled = it.text
    for d in it.drafts:
        for k, v in d.holders.items():
            filled = filled.replace(k, v)
    bare = _PLACEHOLDER.sub(" ", it.text)  # a note such as "(amount not specified)" is not a rule
    return not (
        _NEGATION.search(bare)
        or _CONDITION.search(bare)
        or re.search(r"\boptional", filled, re.I)
        or any(
            d.negated
            or (d.holders and not amounts_ok)
            or d.conditions
            or d.step.stop_condition is not None
            or d.step.status != "required"
            for d in it.drafts
        )
    )


def _vessels(*items: _Item) -> set[str] | None:
    """The pans the steps name ("the pan", "the jar"); ``None`` when one of them is another pan."""
    seen: set[str] = set()
    for it in items:
        for m in _VESSEL.finditer(it.text):
            if (m.group(1) or "").lower() in _OTHER_VESSEL:
                return None
            seen.add(m.group(2).lower())
    return seen


def fold_additions(items: list[_Item]) -> tuple[list[_Item], list[str]]:
    """ "Cook the mixture." / "Add the rice flour." / "Cook the mixture." is one continuing cook with an
    addition: "Add the rice flour and keep cooking the mixture." Never across a prohibition, an amount
    in a cooking step, a stop condition or condition word, an optional step, or a change of pan."""
    out: list[_Item] = []
    notes: list[str] = []
    for it in items:
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            va, oa = _verb_object(a.text)
            vc, oc = _verb_object(it.text)
            vessels = _vessels(a, b, it)
            if (
                va in _KEEP_GOING
                and va == vc
                and oa == oc
                and _ADDING.match(b.text)
                and all(x.drafts for x in (a, b, it))
                and _plain(a)
                and _plain(it)
                and _plain(b, amounts_ok=True)
                and vessels is not None
                and len(vessels) <= 1
            ):
                tail = max((a.text, it.text), key=len)  # "Cook down the mixture." keeps its particle
                words = re.sub(r"[.!]+$", "", tail.strip()).split()
                text = (
                    f"{re.sub(r'[.!]+$', '', b.text.strip())} and keep "
                    f"{_KEEP_GOING[va]} {' '.join(words[1:])}."
                )
                notes.append(f"'{a.text}' + '{b.text}' + '{it.text}' → '{text}'")
                claims = a.claims + [c for x in (b, it) for c in x.claims if c not in a.claims]
                drafts = a.drafts + [d for x in (b, it) for d in x.drafts if d not in a.drafts]
                out[-2:] = [_Item(text, drafts, claims, True)]
                continue
        out.append(it)
    return out, notes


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
        own = {c.id for d in item.drafts for c in d.claims}
        extra = [sp.evidence_id for c in item.claims if c.id not in own for sp in c.sources]
        if extra:  # a joined claim-backed part ("Melt the jaggery, then …") cites its claim
            base.field_evidence["editor_claim"] = list(dict.fromkeys(extra))
            speech = {ev.id: ev for ev in recording.evidence}
            seen = {w.evidence_id for w in base.original_wording}
            for e in dict.fromkeys(extra):
                ev = speech.get(e)
                if e not in seen and ev is not None and getattr(ev, "text", None):
                    base.original_wording.append(OriginalWording(evidence_id=e, text=ev.text))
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


_PREPARATIONS = {
    "take out",
    "crush",
    "grind",
    "chop",
    "slice",
    "dice",
    "grate",
    "peel",
    "pound",
    "mince",
    "sift",
}


# A citation alone does not mean the edit still tells the cook to do the work.
_TRANSFORMS = (_PREPARATIONS - {"take out"}) | {
    "soak",
    "roast",
    "toast",
    "fry",
    "blend",
    "knead",
    "whisk",
    "mix",
    "dissolve",
    "melt",
    "boil",
    "simmer",
    "bake",
    "steam",
    "strain",
    "drain",
    "cool",
    "marinate",
    "reduce",
}
_EQUIVALENTS = {"reduce": "reduce|cook down", "crush": "crush|pound", "roast": "roast|toast"}


def _transfer_fallback(draft: _Draft, graph: ActionGraph) -> str | None:
    """Don't discard a transfer with a known endpoint as merely implied."""
    if draft.negated or draft.step.status != "required":
        return None
    transfers = [c for c in draft.claims if is_transfer(c.predicate or "")]
    if not transfers:
        return None
    if _destination(draft.masked):
        return draft.masked
    if not draft.masked.startswith("Add everything."):
        return None
    vessels = {e.label for e in graph.entities if e.kind == "container"}
    sources = {
        v
        for v in vessels
        for c in transfers
        if re.search(
            rf"\b(?:whatever is in|contents of|remaining in|left in) (?:the |our |my )?{re.escape(v)}\b",
            c.translation_en or "",
            re.I,
        )
    }
    if len(sources) == 1:
        return draft.masked.replace("everything", f"the remaining contents of the {sources.pop()}", 1)
    return None


def _lost_operation(draft: _Draft, text: str) -> bool:
    if draft.negated or not draft.masked:
        return False
    verb = draft.masked.lower().split()[0]
    if verb in {"mix", "dissolve"} and draft.step.ingredients:
        if not re.search(rf"\b{verb}\b", text, re.I):
            return True
        if "Add the mixture." in draft.masked and not re.search(r"\b(add|pour|transfer)\b", text, re.I):
            return True
    if verb in {"add", "pour", "transfer"} and draft.step.ingredients:
        return not re.search(r"\b(add|pour|transfer|put|stir in|fold in|sprinkle)\b", text, re.I)
    if draft.masked.lower().startswith("cook down "):
        verb = "reduce"
    elif verb not in _TRANSFORMS or not any(c.predicate == verb for c in draft.claims):
        return False
    return not re.search(rf"\b(?:{_EQUIVALENTS.get(verb, verb)})\b", text, re.I)


def _ground_actions(items: list[_Item], times: dict[str, int]) -> list[_Item]:
    """Check unnamed transfers and adjacent preparation dependencies before numbering."""
    kept = []
    for item in items:
        claims = item.claims + [c for d in item.drafts for c in d.claims]
        if (
            "the ingredient (not named)" in item.text
            and claims
            and all(c.kind in {ClaimKind.initial_state, ClaimKind.summary, ClaimKind.outcome} for c in claims)
            and not any(d.step.ingredients or d.step.execution_status == "observed" for d in item.drafts)
        ):
            continue
        kept.append(item)

    def foods(item, preparing):
        return {
            name.casefold(): times[c.id]
            for c in item.claims + [c for d in item.drafts for c in d.claims]
            if c.id in times
            and c.kind in {ClaimKind.action_mention, ClaimKind.instruction}
            and (c.predicate in _PREPARATIONS if preparing else is_transfer(c.predicate or ""))
            for a in c.arguments
            if a.role == "ingredient" and (name := ingredient_name(a))
        }

    for i in range(1, len(kept)):
        use, prep = kept[i - 1 : i + 1]
        if not any(prep.text.lower().startswith(verb + " ") for verb in _PREPARATIONS):
            continue
        if any(d.step.status != "required" or d.step.branch_group_id for d in use.drafts + prep.drafts):
            continue
        added, prepared = foods(use, False), foods(prep, True)
        if any(prepared[n] < added[n] for n in prepared.keys() & added.keys()):
            kept[i - 1], kept[i] = prep, use
    return kept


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
            es, cut = strip_new_condition(es, by_did, pool)
            if cut:
                diags.append(_diag("editor.condition_removed", Severity.info, cut, es.sources))
            es, how = resolve_pronoun(es, by_did, pool, allowed)
            if how:
                diags.append(_diag("editor.pronoun_resolved", Severity.info, how, es.sources))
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
            wording = " ".join(it.text for it in citing)
            lost = _lost_operation(d, wording)
            if citing and (lost or any(k not in wording for k in d.holders)):
                reason = "operation" if lost else "protected amount"
                for it in citing:
                    if it in items:
                        items.remove(it)
                        fallback += 1
                        diags.append(
                            _diag(
                                "editor.step_rejected",
                                Severity.info,
                                f"'{it.text[:60]}': lost {reason} from {d.did}",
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
        transfer = _transfer_fallback(d, graph)
        if (
            d.did in dropped_ok
            and not transfer
            and not _lost_operation(d, "")
            and not d.holders
            and not d.negated
            and not d.conditions
        ):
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
        items.append(_Item(transfer or d.masked, [d], [], False))

    items, silent = drop_camera_only(items)
    for how in silent:
        diags.append(_diag("editor.camera_only_dropped", Severity.info, how))

    melts: list[_Item] = []
    for it, how in melt_steps(items, recipe, claims, allowed):
        items.append(it)
        melts.append(it)
        diags.append(_diag("editor.melt_added", Severity.info, how, [c.id for c in it.claims]))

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

    for how in place_melts(final, melts):
        diags.append(_diag("editor.melt_placed", Severity.info, how))
    final, merged = merge_adjacent(final)
    for how in merged:
        diags.append(_diag("editor.adjacent_merged", Severity.info, how))
    final, folded = fold_additions(final)
    for how in folded:
        diags.append(_diag("editor.addition_folded", Severity.info, how))
    for how in removed_parts_stay_removed(final, [line.name.lower() for line in recipe.ingredients]):
        diags.append(_diag("editor.removed_part", Severity.info, how))
    final, tidied = tidy_objects(final, [line.name.lower() for line in recipe.ingredients])
    for how in tidied:
        diags.append(_diag("editor.tidied", Severity.info, how))

    rid = recording.recording_id
    new_steps: list[RecipeStep] = []
    old_to_new: dict[str, str] = {}
    for it in final:
        filled = it.text
        for d in it.drafts:
            for k, v in d.holders.items():
                filled = filled.replace(k, v)
        it.text = optional_first(filled)
    final = _ground_actions(final, ctime)
    for n, it in enumerate(final, 1):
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
    # a dropped draft's references go to the step now nearest before it (else the first step)
    last = f"{rid}:step:1"
    for d in all_drafts:
        if d.step.id in old_to_new:
            last = old_to_new[d.step.id]
        else:
            old_to_new[d.step.id] = last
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
