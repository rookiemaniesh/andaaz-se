"""Verification helpers for numbers and units quoted in Hindi, Hinglish and English speech.

These helpers never decide what a phrase *means*. They answer a narrower question after the model
has proposed a value: could this number have come from the cited words at all? A value that cannot
be read from the quote (for example 50 g sourced only to "thoda sa", or 1 spoonful sourced to
"do chamach") is rejected as unsupported precision.
"""

from __future__ import annotations

import re
from decimal import Decimal

D = Decimal

_UNITS: dict[str, Decimal] = {
    # Romanized Hindi
    "ek": D(1),
    "ik": D(1),
    "do": D(2),
    "teen": D(3),
    "tin": D(3),
    "char": D(4),
    "chaar": D(4),
    "paanch": D(5),
    "panch": D(5),
    "chhe": D(6),
    "chhah": D(6),
    "che": D(6),
    "chah": D(6),
    "saat": D(7),
    "aath": D(8),
    "nau": D(9),
    "das": D(10),
    "gyarah": D(11),
    "barah": D(12),
    "baarah": D(12),
    "pandrah": D(15),
    "bees": D(20),
    "pachees": D(25),
    "pachchees": D(25),
    "tees": D(30),
    "chalees": D(40),
    "chaalis": D(40),
    "chalis": D(40),
    "pachaas": D(50),
    "pachas": D(50),
    "saath": D(60),
    "sattar": D(70),
    "assi": D(80),
    "nabbe": D(90),
    "aadha": D("0.5"),
    "adha": D("0.5"),
    "aadhi": D("0.5"),
    "aadhe": D("0.5"),
    "adhi": D("0.5"),
    "dedh": D("1.5"),
    "derh": D("1.5"),
    "dhai": D("2.5"),
    "dhaai": D("2.5"),
    "adhai": D("2.5"),
    "paav": D("0.25"),
    "pav": D("0.25"),
    # Devanagari
    "एक": D(1),
    "दो": D(2),
    "तीन": D(3),
    "चार": D(4),
    "पांच": D(5),
    "पाँच": D(5),
    "छह": D(6),
    "छः": D(6),
    "सात": D(7),
    "आठ": D(8),
    "नौ": D(9),
    "दस": D(10),
    "बीस": D(20),
    "पचास": D(50),
    "आधा": D("0.5"),
    "आधी": D("0.5"),
    "आधे": D("0.5"),
    "डेढ़": D("1.5"),
    "डेढ": D("1.5"),
    "ढाई": D("2.5"),
    "पाव": D("0.25"),
    # English
    "one": D(1),
    "a": D(1),
    "an": D(1),
    "two": D(2),
    "three": D(3),
    "four": D(4),
    "five": D(5),
    "six": D(6),
    "seven": D(7),
    "eight": D(8),
    "nine": D(9),
    "ten": D(10),
    "twelve": D(12),
    "fifteen": D(15),
    "twenty": D(20),
    "thirty": D(30),
    "fifty": D(50),
    "half": D("0.5"),
    "quarter": D("0.25"),
    "couple": D(2),
    "dozen": D(12),
}
_MULTIPLIERS: dict[str, Decimal] = {
    "sau": D(100),
    "सौ": D(100),
    "hundred": D(100),
    "hazaar": D(1000),
    "hazar": D(1000),
    "hajaar": D(1000),
    "हज़ार": D(1000),
    "हजार": D(1000),
    "thousand": D(1000),
}
# sawa = +1/4, saade = +1/2, paune = -1/4 (of a unit, or of the multiplier for "paune sau").
_MODIFIERS = {
    "sawa": "q",
    "सवा": "q",
    "saade": "h",
    "saadhe": "h",
    "sadhe": "h",
    "साढ़े": "h",
    "paune": "m",
    "pone": "m",
    "पौने": "m",
}

_TOKEN = re.compile(r"[0-9]+(?:[.,][0-9]+)?(?:/[0-9]+)?|[a-z]+|[\u0900-\u097F]+")
_VULGAR = {"½": D("0.5"), "¼": D("0.25"), "¾": D("0.75"), "⅓": D(1) / D(3)}

_METRIC_UNITS = {
    "g",
    "gm",
    "gms",
    "gram",
    "grams",
    "gramme",
    "kg",
    "kilo",
    "kilogram",
    "kilograms",
    "ml",
    "millilitre",
    "milliliter",
    "millilitres",
    "milliliters",
    "l",
    "litre",
    "liter",
    "litres",
    "liters",
    "mg",
}
_METRIC_TOKENS = _METRIC_UNITS | {
    "ग्राम",
    "किलो",
    "लीटर",
    "मिली",
    "मिलीलीटर",
    "gramm",
    "kilogramme",
    "litr",
    "leter",
    "ltr",
    "gms",
    "grm",
}


def _numeric(token: str) -> Decimal | None:
    m = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?)(?:/([0-9]+))?", token)
    if not m:
        return None
    num = D(m.group(1).replace(",", "."))
    if m.group(2):
        den = D(m.group(2))
        return num / den if den else None
    return num


def tokens(text: str) -> list[str]:
    lowered = text.lower()
    out: list[str] = []
    for ch, val in _VULGAR.items():
        if ch in lowered:
            out.append(str(val))
    # split glued forms such as "100g" or "2tbsp" into number + word
    for tok in _TOKEN.findall(lowered):
        out.append(tok)
    return out


def candidate_values(text: str) -> set[Decimal]:
    """Every value a reader could plausibly take from ``text`` (single and compound numbers)."""
    toks = tokens(text)
    values: list[Decimal | None] = []
    for tok in toks:
        num = _numeric(tok)
        values.append(num if num is not None else _UNITS.get(tok))
    found: set[Decimal] = {v for v in values if v is not None}
    found |= {m for t in toks if (m := _MULTIPLIERS.get(t)) is not None}
    for i, tok in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        # "do sau", "dedh sau", "2 hazaar"
        if values[i] is not None and nxt in _MULTIPLIERS:
            found.add(values[i] * _MULTIPLIERS[nxt])
        mod = _MODIFIERS.get(tok)
        if mod and nxt is not None:
            base = values[i + 1]
            mult = _MULTIPLIERS.get(nxt)
            after = toks[i + 2] if i + 2 < len(toks) else None
            if mult is not None:  # "sawa sau" = 125, "paune sau" = 75
                found.add(mult * {"q": D("1.25"), "h": D("1.5"), "m": D("0.75")}[mod])
            elif base is not None:
                adj = {"q": D("0.25"), "h": D("0.5"), "m": D("-0.25")}[mod]
                val = base + adj
                found.add(val)
                if after in _MULTIPLIERS:  # "saade teen sau" = 350
                    found.add(val * _MULTIPLIERS[after])
    return {v.normalize() for v in found}


def number_supported(value: Decimal, text: str) -> bool:
    return value.normalize() in candidate_values(text)


def is_metric_unit(unit: str | None) -> bool:
    return bool(unit) and unit.strip().lower().rstrip(".") in _METRIC_UNITS


def metric_unit_supported(text: str) -> bool:
    lowered = text.lower()
    toks = set(_TOKEN.findall(lowered))
    if toks & _METRIC_TOKENS:
        return True
    # glued forms: "100g", "250ml", "1kg"
    return bool(re.search(r"[0-9]\s*(g|gm|gms|kg|ml|l|ltr|mg)\b", lowered))


_UNIT_CANON = {
    "g": "g",
    "gm": "g",
    "gms": "g",
    "gram": "g",
    "grams": "g",
    "gramme": "g",
    "grm": "g",
    "kg": "kg",
    "kilo": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "mg": "mg",
    "ml": "ml",
    "millilitre": "ml",
    "milliliter": "ml",
    "millilitres": "ml",
    "milliliters": "ml",
    "l": "l",
    "litre": "l",
    "liter": "l",
    "litres": "l",
    "liters": "l",
    "ltr": "l",
}
# Standardised kitchen measures: a stated "1 tsp" is a measure, not a count of the cook's own spoon.
_STANDARD_MEASURES = {
    "tsp",
    "teaspoon",
    "teaspoons",
    "tbsp",
    "tablespoon",
    "tablespoons",
    "cup",
    "cups",
    "कप",
    "टीस्पून",
    "टेबलस्पून",
}


def canonical_metric_unit(unit: str | None) -> str | None:
    """``"grams"`` -> ``"g"``; returns None for non-metric units."""
    if not unit:
        return None
    return _UNIT_CANON.get(unit.strip().lower().rstrip("."))


def is_measure_unit(unit: str | None) -> bool:
    """Metric units and standardised kitchen measures (tsp, tbsp, cup)."""
    if not unit:
        return False
    u = unit.strip().lower().rstrip(".")
    return u in _UNIT_CANON or u in _STANDARD_MEASURES
