"""Search keys for alignment: action families, ingredient names and appearance hypotheses.

These maps normalise *search keys* only. They never decide a link: a matching colour or verb is
one indicator among several and the verifier treats appearance as insufficient on its own
(plan sections 19.2, 22.1). Unknown words are kept raw and still searchable.
"""

from __future__ import annotations

import re

# Prefixes keep Romanised Hindi inflections searchable ("daal", "daala", "daalenge").
ACTION_FAMILIES: dict[str, tuple[str, ...]] = {
    "transfer": (
        "add",
        "pour",
        "put",
        "sprinkle",
        "drop",
        "scoop",
        "transfer",
        "load",
        "tip",
        "empty",
        "daal",
        "dal",
        "dalo",
        "dala",
        "dale",
        "garnish",
        "topping",
    ),
    "mix": ("mix", "stir", "chala", "fold", "toss", "whisk", "mila"),
    "heat": ("boil", "ubal", "heat", "roast", "bhun", "fry", "tal", "simmer", "cook", "paka", "saute"),
    "point": ("point", "show", "hold", "display", "dikha", "indicate", "present"),
    "squeeze": ("squeeze", "press", "strain", "nichod", "chhaan", "chaan", "drain", "filter"),
    "cover": ("cover", "dhak", "lid", "close"),
    "cut": ("cut", "peel", "shred", "grate", "chop", "slice", "kaat", "chhil"),
    "wash": ("wash", "rinse", "dho", "clean"),
    "taste": ("taste", "chakh"),
    "rest": ("rest", "wait", "soak", "bhigo", "rakh"),
}

_FAMILY_ORDER = ["squeeze", "cover", "point", "mix", "heat", "cut", "wash", "taste", "rest", "transfer"]

INGREDIENT_SYNONYMS: dict[str, str] = {
    "namak": "salt",
    "noon": "salt",
    "haldi": "turmeric",
    "gud": "jaggery",
    "gur": "jaggery",
    "chawal": "rice",
    "chaawal": "rice",
    "gajar": "carrot",
    "carrots": "carrot",
    "doodh": "milk",
    "paani": "water",
    "pani": "water",
    "elaichi": "cardamom",
    "kesar": "saffron",
    "methi": "fenugreek",
    "pyaz": "onion",
    "pyaaz": "onion",
    "onions": "onion",
    "jeera": "cumin",
    "tamatar": "tomato",
    "tomatoes": "tomato",
    "adrak": "ginger",
    "lahsun": "garlic",
    "rai": "mustard seeds",
    "sarson": "mustard seeds",
    "til": "sesame",
    "kalonji": "nigella",
    "mirch": "chilli",
    "lal mirch": "red chilli",
    "kadi patta": "curry leaves",
    "curry patta": "curry leaves",
    "saunf": "fennel",
    "dhania": "coriander",
    "mooli": "radish",
    "cheeni": "sugar",
    "tel": "oil",
    "dry fruits": "dry fruit",
    "meva": "dry fruit",
    "nuts": "dry fruit",
    "kala namak": "black salt",
    "amchur": "mango powder",
    "pudina": "mint",
    "nimbu sat": "citric acid",
    "kali mirch": "black pepper",
}

# Default appearance hypotheses: colours and forms a viewer could see. Context can extend these.
APPEARANCE: dict[str, list[str]] = {
    "salt": ["white", "granules", "granular", "powder", "crystals"],
    "sugar": ["white", "granules", "crystals"],
    "citric acid": ["white", "powder", "crystals"],
    "black salt": ["pink", "grey", "gray", "powder"],
    "turmeric": ["yellow", "powder"],
    "red chilli": ["red", "powder"],
    "jaggery": ["brown", "powder", "granular", "lumps"],
    "cardamom": ["green", "grey", "pale", "powder", "pods"],
    "rice": ["white", "pale", "grains"],
    "carrot": ["orange", "grated", "shreds", "strands"],
    "milk": ["white", "liquid"],
    "water": ["clear", "transparent", "liquid"],
    "ghee": ["yellow", "golden", "pale", "semi-solid", "liquid"],
    "oil": ["yellow", "golden", "liquid"],
    "saffron": ["red", "orange", "strands", "threads"],
    "dry fruit": ["brown", "beige", "pieces", "nuts", "slivers"],
    "onion": ["purple", "pink", "white", "sliced", "slices", "pieces"],
    "tomato": ["red", "pieces", "chopped"],
    "ginger": ["beige", "pale", "pieces", "chopped"],
    "garlic": ["white", "cloves", "pieces"],
    "fenugreek": ["yellow", "brown", "seeds"],
    "mustard seeds": ["black", "brown", "seeds"],
    "fennel": ["green", "seeds"],
    "coriander": ["beige", "pale", "seeds"],
    "cumin": ["brown", "seeds"],
    "sesame": ["white", "beige", "seeds"],
    "nigella": ["black", "seeds"],
    "curry leaves": ["green", "leaves"],
    "mango powder": ["beige", "powder"],
    "mint": ["green", "flakes", "leaves"],
    "black pepper": ["black", "seeds", "peppercorns", "powder"],
    "radish": ["white", "strands", "shreds"],
    "papaya": ["orange", "yellow", "pieces", "chunks", "paste", "fruit"],
    "custard": ["yellow", "creamy", "liquid", "powder"],
    "egg": ["yellow", "white", "liquid"],
    "custard powder": ["yellow", "powder"],
}

COLOURS = {
    "white",
    "yellow",
    "red",
    "brown",
    "green",
    "orange",
    "black",
    "pink",
    "purple",
    "grey",
    "gray",
    "golden",
    "beige",
    "clear",
    "transparent",
    "pale",
    "dark",
}
_SOFT_COLOURS = {"pale", "dark"}  # modifiers: never decisive on their own

_TOKEN = re.compile(r"[a-z\-]+")


def tokens(text: str | None) -> list[str]:
    return _TOKEN.findall((text or "").lower())


def action_family(verb: str | None) -> str | None:
    if not verb:
        return None
    words = tokens(verb)
    for fam in _FAMILY_ORDER:
        for w in words:
            if any(w == p or (len(p) > 2 and w.startswith(p)) for p in ACTION_FAMILIES[fam]):
                return fam
    return None


def normalize_ingredient(text: str | None) -> str | None:
    if not text:
        return None
    t = " ".join(tokens(text))
    if t in INGREDIENT_SYNONYMS:
        return INGREDIENT_SYNONYMS[t]
    if t in APPEARANCE:
        return t
    if t.endswith("s") and t[:-1] in APPEARANCE:
        return t[:-1]
    if t.endswith(" powder") and t[: -len(" powder")] in APPEARANCE:
        return t[: -len(" powder")]
    for raw, norm in INGREDIENT_SYNONYMS.items():
        if re.search(rf"\b{re.escape(raw)}\b", t):
            return norm
    return t


def appearance_words(ingredient: str, hints: dict[str, list[str]] | None = None) -> set[str]:
    words = set(APPEARANCE.get(ingredient, []))
    if hints and ingredient in hints:
        for h in hints[ingredient]:
            words.update(tokens(h))
    return words


FORMS = {
    "liquid",
    "powder",
    "granules",
    "granular",
    "crystals",
    "pieces",
    "seeds",
    "strands",
    "leaves",
    "slices",
    "sliced",
    "grains",
    "lumps",
    "flakes",
    "threads",
    "shreds",
    "grated",
    "chopped",
    "cloves",
    "pods",
    "semi-solid",
    "nuts",
    "slivers",
    "peppercorns",
    "paste",
    "chunks",
}


def appearance_match(
    ingredient: str, description: str | None, hints: dict[str, list[str]] | None = None
) -> str:
    """Compare a raw visual description with an ingredient's appearance hypotheses.

    Returns ``unknown`` (no description or no hypotheses), ``conflict`` (a definite colour or
    physical form the ingredient never has), ``compatible`` (colour agrees and form does not
    disagree), or ``weak`` (only form agrees). Compatibility is never sufficient on its own.
    """
    desc = set(tokens(description))
    if not desc:
        return "unknown"
    expected = appearance_words(ingredient, hints)
    if not expected:
        return "unknown"
    seen_colours = (desc & COLOURS) - _SOFT_COLOURS
    exp_colours = (expected & COLOURS) - _SOFT_COLOURS
    seen_forms = desc & FORMS
    exp_forms = expected & FORMS
    if seen_forms and exp_forms and not seen_forms & exp_forms:
        return "conflict"
    if seen_colours and exp_colours:
        if not seen_colours & exp_colours:
            return "conflict"
        # only context hints describe it (e.g. a home-ground masala): never more than weak
        return "compatible" if APPEARANCE.get(ingredient) else "weak"
    if seen_forms & exp_forms:
        return "weak"
    return "unknown"
