"""Referring expressions: words that point at an ingredient instead of naming it.

"ussi ko daal denge", "ye sab", "isko", "it", "everything" are never ingredient names. The class
is closed and checked in code, in Devanagari and in roman Hindi, on top of the model's own
``referring`` flag. A referring argument is resolved, in order:

1. coreference: the most recent ingredient named by an earlier claim in the same stretch of the
   recording (``Referent(basis="coreference", claim_id=...)``);
2. vision: what the frames show at that moment (``basis="visual"``; done by the pipeline);
3. otherwise it stays unresolved and render says "the ingredient the cook points to (not named)".
"""

from __future__ import annotations

import re

from andaaz.schemas import Argument, Claim, ClaimKind, Referent

# pointing words and the particles that ride along with them ("ussi ko", "इसी में", "ye sab")
REFERRING_WORDS = {
    # roman Hindi
    "ye",
    "yeh",
    "ya",
    "yahi",
    "yehi",
    "wo",
    "woh",
    "vo",
    "voh",
    "wahi",
    "vahi",
    "is",
    "isi",
    "issi",
    "isko",
    "isse",
    "ise",
    "iska",
    "iski",
    "iske",
    "us",
    "usi",
    "ussi",
    "uso",
    "usko",
    "usse",
    "use",
    "uska",
    "uski",
    "uske",
    "in",
    "inko",
    "un",
    "unko",
    "sab",
    "sabko",
    "saara",
    "sara",
    "saari",
    "sari",
    "sabhi",
    "jo",
    # Devanagari
    "ये",
    "यह",
    "यही",
    "वो",
    "वह",
    "वही",
    "इस",
    "इसी",
    "इसे",
    "इसको",
    "इसका",
    "इसकी",
    "इसके",
    "उस",
    "उसी",
    "उसे",
    "उसको",
    "उसका",
    "उसकी",
    "उसके",
    "इन",
    "इनको",
    "उन",
    "उनको",
    "सब",
    "सबको",
    "सारा",
    "सारी",
    "सभी",
    "जो",
    # English
    "it",
    "this",
    "that",
    "these",
    "those",
    "them",
    "everything",
    "all",
    "same",
    "one",
    "rest",
    "stuff",
    "thing",
    "things",
    "contents",
    "content",
}
PARTICLES = {
    "ko",
    "se",
    "me",
    "mein",
    "main",
    "ka",
    "ki",
    "ke",
    "wala",
    "wali",
    "wale",
    "hi",
    "bhi",
    "the",
    "of",
    "को",
    "से",
    "में",
    "का",
    "की",
    "के",
    "वाला",
    "वाली",
    "वाले",
    "ही",
    "भी",
    "in",
    "jar",
    "pan",
    "bowl",
}
_TOKEN = re.compile(r"[\w\u0900-\u097F]+")


def is_referring(text: str | None) -> bool:
    """True when the words only point: every token is a pointing word or a particle, at least one points."""
    tokens = [t.lower() for t in _TOKEN.findall(text or "")]
    if not tokens:
        return False
    return any(t in REFERRING_WORDS for t in tokens) and all(t in REFERRING_WORDS | PARTICLES for t in tokens)


# A name needs at least one content word. Unknown regional names are valid.
_NON_NAMES = (
    REFERRING_WORDS
    | PARTICLES
    | {
        "मैं",
        "हम",
        "इसमें",
        "उसमें",
        "also",
        "too",
        "i",
        "we",
        "a",
        "an",
        "some",
        "little",
        "bit",
        "थोड़ा",
        "थोड़ा",
        "थोड़ी",
        "थोड़ी",
        "थोड़े",
        "इतना",
        "इतनी",
        "इतने",
        "सा",
        "सी",
        "से",
        "thoda",
        "thodi",
        "itna",
        "sa",
        "si",
        "और",
        "तो",
        "बस",
        "more",
        "only",
    }
)


def can_name_ingredient(text: str | None) -> bool:
    return any(t.lower() not in _NON_NAMES and not t.isnumeric() for t in _TOKEN.findall(text or ""))


def ingredient_name(arg: Argument) -> str | None:
    """A resolved reference can supply a name. A grammatical fragment cannot supply an alias."""
    if arg.referent:
        if arg.referent.basis == "unresolved":
            return None
        return arg.normalized if can_name_ingredient(arg.normalized) else None
    if argument_refers(arg) or not can_name_ingredient(arg.text):
        return None
    return arg.normalized if can_name_ingredient(arg.normalized) else arg.text


def argument_refers(arg) -> bool:
    return bool(getattr(arg, "referring", False)) or is_referring(arg.text)


COREFERENCE_WINDOW_MS = 90_000
NAMING_ROLES = {"ingredient", "mixture", "portion"}


TRANSFER_WORDS = {"add", "put", "pour", "mix", "daal", "dal", "daalna", "transfer"}
QUANTIFIERS = {"sab", "sabko", "sabhi", "सब", "सबको", "सभी", "सारा", "everything", "all"}


def _add_unspoken_object(c: Claim) -> None:
    """ "ये डाल रही हूँ" read with no object: the pointing word is the object. Give it an explicit
    referring argument so it is resolved (earlier claim, then the video) instead of rendered blank."""
    if c.kind not in {ClaimKind.action_mention, ClaimKind.instruction} or not c.predicate:
        return
    if c.predicate.strip().lower() not in TRANSFER_WORDS:
        return
    if c.uncertainty.competing_meanings or any(x.role in {"ingredient", "portion"} for x in c.arguments):
        return
    words = [w.lower() for w in _TOKEN.findall(c.original_text)]
    pointer = next((w for w in words if w in REFERRING_WORDS and w not in QUANTIFIERS), None)
    if pointer is None:
        return
    c.arguments.append(Argument(role="ingredient", text=pointer, referring=True))


def resolve_referents(
    claims: list[Claim], start_ms: dict[str, int], dish_words: set[str] | None = None
) -> list[tuple[str, str]]:
    """Fill ``referent`` on every referring argument; returns (claim id, how) for diagnostics."""
    dish_words = {w.lower() for w in (dish_words or set())}

    def t(c: Claim) -> int:
        return min((start_ms.get(s.evidence_id, 0) for s in c.sources), default=0)

    ordered = sorted(claims, key=lambda c: (t(c), c.id))
    named = {
        (x.normalized or "").strip().lower()
        for c in claims
        for x in c.arguments
        if x.role in NAMING_ROLES and not argument_refers(x) and ingredient_name(x) and x.normalized
    }
    out: list[tuple[str, str]] = []
    for c in ordered:
        _add_unspoken_object(c)
    for i, c in enumerate(ordered):
        for a in c.arguments:
            if a.role not in NAMING_ROLES or not argument_refers(a):
                continue
            a.referring = True
            at = t(c)
            if a.role == "mixture":
                # "इसे भूनो": the contents of the pan, not one ingredient
                a.normalized, a.candidates, a.referent = None, [], None
                continue
            antecedent = None
            # the model's reading of the antecedent counts only if the recording names that ingredient
            for cand in a.candidates:
                low = cand.strip().lower()
                if (
                    low
                    and low not in dish_words
                    and any(
                        low == n or low in n.split(" with ") or re.search(rf"\b{re.escape(low)}\b", n)
                        for n in named
                    )
                ):
                    a.normalized = cand.strip()
                    a.candidates = []
                    a.referent = Referent(basis="coreference", claim_id=None, at_ms=at)
                    out.append(
                        (c.id, f"coreference (model candidate '{cand.strip()}', named in the recording)")
                    )
                    antecedent = True
                    break
            if antecedent:
                continue
            for prev in reversed(ordered[:i]):
                if at - t(prev) > COREFERENCE_WINDOW_MS:
                    break
                if prev.kind in {ClaimKind.prohibition, ClaimKind.summary, ClaimKind.outcome}:
                    continue
                for pa in prev.arguments:
                    name = ingredient_name(pa)
                    if (
                        pa.role == "ingredient"
                        and not argument_refers(pa)
                        and name
                        and name.lower() not in dish_words
                        and not is_referring(pa.normalized)
                    ):
                        antecedent = (prev, name)
                        break
                if antecedent:
                    break
            if antecedent is not None:
                a.normalized = antecedent[1]
                a.candidates = []
                a.referent = Referent(basis="coreference", claim_id=antecedent[0].id, at_ms=at)
                out.append((c.id, f"coreference to {antecedent[0].id}"))
            else:
                a.normalized = None  # never a pronoun, never the model's guess
                a.referent = Referent(basis="unresolved", at_ms=at)
                out.append((c.id, "unresolved"))
    return out
