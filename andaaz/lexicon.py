"""Small Hindi kitchen lexicon: dish words, common ingredients, cooking verbs, title transliteration.

Deterministic and closed: it never names anything the cook did not say; it only spells what was
said (roman Hindi) and glosses it (English) for the title and the beginner wording.
"""

from __future__ import annotations

import re
from collections import Counter

# surface form -> canonical roman dish word
DISH_WORDS = {
    "halwa": "halwa",
    "halva": "halwa",
    "हलवा": "halwa",
    "kheer": "kheer",
    "खीर": "kheer",
    "ladoo": "laddoo",
    "laddoo": "laddoo",
    "laddu": "laddoo",
    "ladu": "laddoo",
    "लड्डू": "laddoo",
    "लड्डु": "laddoo",
    "लडडू": "laddoo",
    "barfi": "barfi",
    "burfi": "barfi",
    "बर्फी": "barfi",
    "curry": "curry",
    "sabzi": "sabzi",
    "सब्ज़ी": "sabzi",
    "सब्जी": "sabzi",
    "chutney": "chutney",
    "चटनी": "chutney",
    "raita": "raita",
    "रायता": "raita",
    "paratha": "paratha",
    "पराठा": "paratha",
    "dal": "dal",
    "दाल": "dal",
    "pulao": "pulao",
    "पुलाव": "pulao",
    "cake": "cake",
    "kadhi": "kadhi",
    "कढ़ी": "kadhi",
    "pakora": "pakora",
    "पकोड़ा": "pakora",
    "pakode": "pakora",
    "पकोड़े": "pakora",
    "jam": "jam",
    "जैम": "jam",
    "achar": "achar",
    "अचार": "achar",
    "chikki": "chikki",
    "चिक्की": "chikki",
    "peda": "peda",
    "पेड़ा": "peda",
    "kulfi": "kulfi",
    "कुल्फ़ी": "kulfi",
    "कुल्फी": "kulfi",
}

# common ingredients: surface -> (roman Hindi, English)
FOODS = {
    "नारियल": ("nariyal", "coconut"),
    "nariyal": ("nariyal", "coconut"),
    "पपीता": ("papita", "papaya"),
    "पपीते": ("papite", "papaya"),
    "पपाया": ("papaya", "papaya"),
    "papaya": ("papaya", "papaya"),
    "गाजर": ("gajar", "carrot"),
    "gajar": ("gajar", "carrot"),
    "सूजी": ("sooji", "semolina"),
    "बेसन": ("besan", "gram flour"),
    "आलू": ("aloo", "potato"),
    "लौकी": ("lauki", "bottle gourd"),
    "चावल": ("chawal", "rice"),
    "दूध": ("doodh", "milk"),
    "गुड़": ("gud", "jaggery"),
    "गुड": ("gud", "jaggery"),
    "आटा": ("aata", "wheat flour"),
    "आटे": ("aate", "wheat flour"),
    "मखाना": ("makhana", "fox nuts"),
    "केला": ("kela", "banana"),
    "केले": ("kele", "banana"),
    "सेब": ("seb", "apple"),
    "आम": ("aam", "mango"),
    "पनीर": ("paneer", "paneer"),
    "कद्दू": ("kaddu", "pumpkin"),
    "चुकंदर": ("chukandar", "beetroot"),
    "शकरकंद": ("shakarkand", "sweet potato"),
    "मूंग": ("moong", "moong"),
    "तिल": ("til", "sesame"),
    "मूंगफली": ("moongphali", "peanut"),
    "बादाम": ("badam", "almond"),
    "खजूर": ("khajoor", "dates"),
    "घी": ("ghee", "ghee"),
    "चीनी": ("cheeni", "sugar"),
    "इलायची": ("elaichi", "cardamom"),
    "रवा": ("rava", "semolina"),
    "अनानास": ("ananas", "pineapple"),
    "लौकि": ("lauki", "bottle gourd"),
}
CONNECTORS = {"के": "ke", "का": "ka", "की": "ki", "ke": "ke", "ka": "ka", "ki": "ki"}
TITLE_NOISE = {
    "recipe",
    "recipes",
    "रेसिपी",
    "विधि",
    "बनाने",
    "की",
    "how",
    "to",
    "make",
    "easy",
    "simple",
    "homemade",
    "tasty",
    "quick",
}

# Hindi cooking verbs (stems as heard) -> beginner English; also given to the wording pass
COOKING_GLOSSARY = {
    "भून": "roast (sauté, stirring)",
    "bhun": "roast (sauté, stirring)",
    "पका": "cook",
    "paka": "cook",
    "गला": "cook until soft",
    "gala": "cook until soft",
    "कद्दूकस": "grate",
    "kaddukas": "grate",
    "कूट": "crush",
    "koot": "crush",
    "kut": "crush",
    "छान": "strain",
    "chhaan": "strain",
    "chaan": "strain",
    "गाढ़ा": "thick",
    "gaadha": "thick",
    "सुखा": "cook down until dry",
    "sukha": "cook down until dry",
    "घोल": "dissolve",
    "ghol": "dissolve",
    "चला": "stir",
    "chala": "stir",
    "बेल": "roll out",
    "bel": "roll out",
    "तल": "deep-fry",
    "tal": "deep-fry",
    "सेक": "toast",
    "sek": "toast",
    "उबाल": "boil",
    "ubaal": "boil",
}
# predicate -> verb used when the cook's own word says what is really meant
INTENT_VERBS = {
    ("dry", "सुखा"): "Cook down",
    ("dry", "sukha"): "Cook down",
    ("melt", "गला"): "Cook until soft",
    ("melt", "gala"): "Cook until soft",
    ("make", "गाढ़ा"): "Cook until thick",
    ("fry", "भून"): "Roast",
    ("cook", "भून"): "Roast",
    ("cook", "गला"): "Cook until soft",
    ("dry", "भून"): "Roast",
}
WEAK_PREDICATES = {"dry", "melt", "make", "do", "cook", "heat", "soften", "fry"}

_W = r"(?<![\w\u0900-\u097F]){}(?![\w\u0900-\u097F])"


def has_word(text: str, word: str) -> bool:
    return bool(word) and re.search(_W.format(re.escape(word.lower())), (text or "").lower()) is not None


def intent_verb(predicate: str, quotes: list[str]) -> str | None:
    p = predicate.strip().lower()
    if p not in WEAK_PREDICATES:
        return None
    for (pred, stem), verb in INTENT_VERBS.items():
        if pred == p and any(stem in q for q in quotes):
            return verb
    return None


# ---------------------------------------------------------------------------
# Transliteration (titles only)
# ---------------------------------------------------------------------------

_V = {
    "अ": "a",
    "आ": "aa",
    "इ": "i",
    "ई": "ee",
    "उ": "u",
    "ऊ": "oo",
    "ए": "e",
    "ऐ": "ai",
    "ओ": "o",
    "औ": "au",
    "ऋ": "ri",
}
_M = {
    "ा": "aa",
    "ि": "i",
    "ी": "ee",
    "ु": "u",
    "ू": "oo",
    "े": "e",
    "ै": "ai",
    "ो": "o",
    "ौ": "au",
    "ृ": "ri",
    "ॉ": "o",
    "ॅ": "e",
}
_C = {
    "क": "k",
    "ख": "kh",
    "ग": "g",
    "घ": "gh",
    "ङ": "n",
    "च": "ch",
    "छ": "chh",
    "ज": "j",
    "झ": "jh",
    "ञ": "n",
    "ट": "t",
    "ठ": "th",
    "ड": "d",
    "ढ": "dh",
    "ण": "n",
    "त": "t",
    "थ": "th",
    "द": "d",
    "ध": "dh",
    "न": "n",
    "प": "p",
    "फ": "ph",
    "ब": "b",
    "भ": "bh",
    "म": "m",
    "य": "y",
    "र": "r",
    "ल": "l",
    "व": "v",
    "श": "sh",
    "ष": "sh",
    "स": "s",
    "ह": "h",
    "क़": "q",
    "ख़": "kh",
    "ग़": "gh",
    "ज़": "z",
    "ड़": "r",
    "ढ़": "rh",
    "फ़": "f",
}


def transliterate(word: str) -> str:
    """Rough roman Hindi spelling with end-of-word schwa deletion ("नारियल" -> "naariyal")."""
    if word in FOODS:
        return FOODS[word][0]
    if word in CONNECTORS:
        return CONNECTORS[word]
    for surface, dish in DISH_WORDS.items():
        if surface == word:
            return dish
    out: list[str] = []
    chars = list(word.replace("\u093c", ""))  # drop nukta after mapping lookups
    for i, ch in enumerate(chars):
        nxt = chars[i + 1] if i + 1 < len(chars) else ""
        if ch in _C:
            out.append(_C[ch])
            if nxt == "्" or nxt in _M:
                continue
            if nxt and (nxt in _C or nxt in _V) and i + 1 < len(chars) - 0:
                out.append("a")
        elif ch in _M:
            out.append(_M[ch])
        elif ch in _V:
            out.append(_V[ch])
        elif ch in "ंँ":
            out.append("n")
        elif ch == "्":
            continue
        elif ch == "ः":
            out.append("h")
        else:
            out.append(ch)
    s = "".join(out)
    return re.sub(r"(?<=[^aeiou])a$", "", s)


def _tokens(text: str) -> list[str]:
    return re.findall(r"[\w\u0900-\u097F]+", text)


def _english(tokens: list[str]) -> str | None:
    """English gloss for "<food> के <dish>" / "<food> <dish>" phrases, when every food word is known."""
    dish_at = max((i for i, t in enumerate(tokens) if t.lower() in DISH_WORDS), default=None)
    if dish_at is None:
        return None
    dish = DISH_WORDS[tokens[dish_at].lower()]

    def gloss(t: str) -> str | None:
        if t in FOODS or t.lower() in FOODS:
            return FOODS.get(t, FOODS.get(t.lower()))[1]
        return DISH_WORDS.get(t.lower())  # "मूंग दाल का हलवा": dal is part of the name here

    foods = [
        gloss(t)
        for i, t in enumerate(tokens)
        if i != dish_at and t not in CONNECTORS and t.lower() not in TITLE_NOISE
    ]
    if dish is None or not foods or any(f is None for f in foods):
        return None
    return " ".join([*foods, dish])


def title_from_words(words: str) -> str | None:
    """ "नारियल के लड्डू recipe" -> "Nariyal ke laddoo (coconut laddoo)"; roman titles keep their words."""
    tokens = [t for t in _tokens(words) if t.lower() not in TITLE_NOISE or t in CONNECTORS]
    while tokens and tokens[-1].lower() in TITLE_NOISE:
        tokens.pop()
    if not tokens:
        return None
    devanagari = any(re.search(r"[\u0900-\u097F]", t) for t in tokens)
    roman = " ".join(transliterate(t) if devanagari else t for t in tokens)
    roman = roman[0].upper() + roman[1:]
    english = _english(tokens)
    if english and english.lower() != roman.lower():
        return f"{roman} ({english})"
    return roman


def dish_phrase(speech: str) -> str | None:
    """The dish as the cook names it: the most frequent "<food> का/की/के <dish>" phrase, else the dish."""
    toks = _tokens(speech)
    phrases: Counter[tuple[str, ...]] = Counter()
    dishes: Counter[str] = Counter()
    for i, t in enumerate(toks):
        if t.lower() not in DISH_WORDS:
            continue
        dishes[t] += 1
        if i >= 2 and toks[i - 1] in CONNECTORS and toks[i - 2].lower() not in DISH_WORDS:
            phrases[(toks[i - 2], toks[i - 1], t)] += 1
        elif i >= 1 and (toks[i - 1] in FOODS or toks[i - 1].lower() in FOODS):
            phrases[(toks[i - 1], t)] += 1
    if phrases:
        return " ".join(max(phrases, key=lambda p: (phrases[p], p)))
    if dishes:
        return max(dishes, key=lambda d: (dishes[d], d))
    return None
