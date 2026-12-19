"""Decimal quantity arithmetic for the ledger (plan section 7).

Public surface:

- ``Amount``: an affine form ``const + sum(coef * var)`` in one dimension (mass in g, volume in ml)
  or dimensionless. Exact numbers live in ``const``; anything that cannot become a number
  (an uncalibrated spoonful, "thoda sa", an interval use, an unknown opening stock) is a ``Var``.
  Because a var keeps its identity, "the first use is X, the rest is 100 - X" stays coupled:
  ``used + free`` is exactly 100 even though neither is exact.
- ``to_amount(q)`` / ``to_quantity(a)``: convert between the schema ``Quantity`` union and ``Amount``.
- ``add`` / ``sub`` / ``scale``: arithmetic. Mass and volume never mix (``IncompatibleUnits``).
- ``evaluate(expr, states)``: evaluate the safe ``QExpr`` tree against batch states.
- ``display_quantity(q)``: protected rendering for templates.

Unit rules: mg/g/kg convert within mass, ml/l within volume. Every other unit (spoonful, katori,
glass, cup, pinch, *and* tsp/tbsp) is a household count that stays symbolic unless the quantity
carries ``verified_capacity``. There is no density table, so mass and volume never convert.
Unknown is never zero: an unknown amount is a var with no upper bound.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from pydantic import TypeAdapter

from andaaz.schemas import (
    BatchState,
    ExprAdd,
    ExprQuantity,
    ExprRef,
    ExprRemainder,
    ExprScale,
    ExprSub,
    ExprUnresolved,
    LedgerResult,
    QApprox,
    QCondition,
    QExact,
    QExpr,
    QHouseholdCount,
    QInterval,
    QLowerBound,
    QQualitative,
    QRelative,
    Quantity,
    QUnknown,
    QUpperBound,
)

ZERO = Decimal(0)

MASS_UNITS: dict[str, Decimal] = {
    "mg": Decimal("0.001"),
    "milligram": Decimal("0.001"),
    "milligrams": Decimal("0.001"),
    "g": Decimal(1),
    "gm": Decimal(1),
    "gms": Decimal(1),
    "gram": Decimal(1),
    "grams": Decimal(1),
    "gramme": Decimal(1),
    "grammes": Decimal(1),
    "kg": Decimal(1000),
    "kgs": Decimal(1000),
    "kilo": Decimal(1000),
    "kilogram": Decimal(1000),
    "kilograms": Decimal(1000),
}
VOLUME_UNITS: dict[str, Decimal] = {
    "ml": Decimal(1),
    "millilitre": Decimal(1),
    "milliliter": Decimal(1),
    "millilitres": Decimal(1),
    "milliliters": Decimal(1),
    "l": Decimal(1000),
    "ltr": Decimal(1000),
    "litre": Decimal(1000),
    "liter": Decimal(1000),
    "litres": Decimal(1000),
    "liters": Decimal(1000),
}
BASE_UNIT = {"mass": "g", "volume": "ml"}
CANONICAL_UNIT = {"mg": "mg", "g": "g", "kg": "kg", "ml": "ml", "l": "l"}

_QUANTITY = TypeAdapter(Quantity)
_QEXPR = TypeAdapter(QExpr)


class QuantityError(ValueError):
    code = "QUANTITY_INVALID"


class IncompatibleUnits(QuantityError):
    code = "INCOMPATIBLE_UNITS"


class MissingReference(QuantityError):
    code = "MISSING_REFERENCE"


def parse_quantity(raw: Any) -> Quantity:
    """Validate a JSON-like dict as a schema ``Quantity``."""
    return _QUANTITY.validate_python(raw)


def unit_dimension(unit: str) -> tuple[str | None, Decimal | None, str]:
    """Return (dimension, factor to base unit, canonical unit) for a unit string."""
    u = unit.strip().lower()
    if u in MASS_UNITS:
        return "mass", MASS_UNITS[u], _canon(u, MASS_UNITS)
    if u in VOLUME_UNITS:
        return "volume", VOLUME_UNITS[u], _canon(u, VOLUME_UNITS)
    return None, None, unit.strip()


def _canon(u: str, table: Mapping[str, Decimal]) -> str:
    f = table[u]
    for name in ("mg", "g", "kg", "ml", "l"):
        if name in table and table[name] == f:
            return name
    return u


def clean(d: Decimal) -> Decimal:
    """Strip trailing zeros without switching to exponent notation."""
    if d == d.to_integral_value():
        return d.quantize(Decimal(1))
    return d.normalize()


# ---------------------------------------------------------------------------
# Affine amounts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Var:
    """An unknown but named contribution.

    ``dim`` is the numeric dimension when the var is a bounded numeric amount (an interval use,
    a lower bound); ``None`` for household counts and unknown amounts, which can sit next to
    grams symbolically but never turn into grams. ``lo``/``hi`` bound one unit of the var in
    the base unit (``None`` = unbounded).
    """

    key: str
    kind: str  # "household" | "numeric" | "unknown"
    label: str
    dim: str | None = None
    lo: Decimal | None = ZERO
    hi: Decimal | None = None
    unit: str | None = None
    tool_ref: str | None = None
    fill: str | None = None
    display_unit: str | None = None


@dataclass(frozen=True)
class Amount:
    dim: str | None = None
    const: Decimal = ZERO
    terms: tuple[tuple[Var, Decimal], ...] = ()
    approx: bool = False
    unit: str | None = None  # preferred display unit when ``dim`` is set
    notes: tuple[str, ...] = field(default=(), compare=False)

    # -- inspection ---------------------------------------------------------

    @property
    def is_exact(self) -> bool:
        return not self.terms and not self.approx

    @property
    def has_symbols(self) -> bool:
        return any(v.kind != "numeric" for v, _ in self.terms)

    def bounds(self) -> tuple[Decimal | None, Decimal | None]:
        """(low, high) in the base unit; ``None`` means unbounded on that side."""
        lo: Decimal | None = self.const
        hi: Decimal | None = self.const
        for var, coef in self.terms:
            vlo, vhi = (var.lo, var.hi) if coef > 0 else (var.hi, var.lo)
            lo = None if lo is None or vlo is None else lo + coef * vlo
            hi = None if hi is None or vhi is None else hi + coef * vhi
        return lo, hi

    def same_value(self, other: Amount) -> bool:
        return (
            self.const == other.const
            and _terms_key(self.terms) == _terms_key(other.terms)
            and self.approx == other.approx
            and (self.dim == other.dim or self.is_zero_like() or other.is_zero_like())
        )

    def is_zero_like(self) -> bool:
        return self.const == 0 and not self.terms

    def signature(self) -> tuple:
        return (self.dim, self.const, _terms_key(self.terms), self.approx)


def _terms_key(terms: Iterable[tuple[Var, Decimal]]) -> tuple:
    return tuple(sorted((v.key, c) for v, c in terms if c != 0))


def zero(dim: str | None = None, unit: str | None = None) -> Amount:
    return Amount(dim=dim, unit=unit)


def var_amount(var: Var, coef: Decimal = Decimal(1), *, approx: bool = False) -> Amount:
    return Amount(dim=var.dim, terms=((var, coef),), approx=approx, unit=var.display_unit)


def _merge_dim(a: Amount, b: Amount) -> str | None:
    if a.dim and b.dim and a.dim != b.dim:
        raise IncompatibleUnits(f"cannot combine {a.dim} with {b.dim} without density evidence")
    return a.dim or b.dim


def _merge_unit(a: Amount, b: Amount, dim: str | None) -> str | None:
    if dim is None:
        return None
    ua = a.unit if a.dim else None
    ub = b.unit if b.dim else None
    if ua and ub and ua != ub:
        return BASE_UNIT[dim]
    return ua or ub or BASE_UNIT[dim]


def add(a: Amount, b: Amount) -> Amount:
    dim = _merge_dim(a, b)
    terms: dict[str, tuple[Var, Decimal]] = {v.key: (v, c) for v, c in a.terms}
    for v, c in b.terms:
        if v.key in terms:
            terms[v.key] = (v, terms[v.key][1] + c)
        else:
            terms[v.key] = (v, c)
    merged = tuple(sorted(((v, c) for v, c in terms.values() if c != 0), key=lambda t: t[0].key))
    return Amount(
        dim=dim,
        const=a.const + b.const,
        terms=merged,
        approx=a.approx or b.approx,
        unit=_merge_unit(a, b, dim),
        notes=a.notes + b.notes,
    )


def scale(a: Amount, factor: Decimal) -> Amount:
    if factor == 0:
        return Amount(dim=a.dim, unit=a.unit, approx=a.approx)
    return Amount(
        dim=a.dim,
        const=a.const * factor,
        terms=tuple((v, c * factor) for v, c in a.terms),
        approx=a.approx,
        unit=a.unit,
        notes=a.notes,
    )


def neg(a: Amount) -> Amount:
    return scale(a, Decimal(-1))


def sub(a: Amount, b: Amount) -> Amount:
    return add(a, neg(b))


def hull(amounts: list[Amount], key: str, label: str) -> Amount:
    """Collapse disagreeing alternatives into one var bounded by their numeric hull."""
    dims = {a.dim for a in amounts if a.dim}
    if len(dims) > 1:
        raise IncompatibleUnits("alternatives disagree on dimension")
    dim = dims.pop() if dims else None
    los, his = zip(*(a.bounds() for a in amounts), strict=True)
    lo = None if any(x is None for x in los) else min(los)  # type: ignore[type-var]
    hi = None if any(x is None for x in his) else max(his)  # type: ignore[type-var]
    unit = next((a.unit for a in amounts if a.unit), None)
    var = Var(
        key=key, kind="numeric" if dim else "unknown", label=label, dim=dim, lo=lo, hi=hi, display_unit=unit
    )
    return Amount(dim=dim, terms=((var, Decimal(1)),), approx=any(a.approx for a in amounts), unit=unit)


# ---------------------------------------------------------------------------
# Quantity <-> Amount
# ---------------------------------------------------------------------------


def _stable_key(q: Any) -> str:
    data = q.model_dump(mode="json") if hasattr(q, "model_dump") else q
    return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]


def _numeric(value: Decimal, unit: str, *, approx: bool = False) -> Amount:
    dim, factor, canon = unit_dimension(unit)
    if dim is None:
        raise QuantityError(f"unit {unit!r} is not a mass or volume unit")
    assert factor is not None
    return Amount(dim=dim, const=value * factor, approx=approx, unit=canon)


def _household_var(q: QHouseholdCount | QExact | QApprox, key: str | None) -> Var:
    tool = getattr(q, "tool_ref", None)
    fill = getattr(q, "fill", None)
    unit = q.unit.strip()
    vkey = f"hh:{unit.lower()}:{tool}:{fill}" if tool else f"hh:{unit.lower()}:@{key}:{fill}"
    return Var(key=vkey, kind="household", label=unit, unit=unit, tool_ref=tool, fill=fill)


def to_amount(q: Quantity, *, key: str | None = None) -> Amount:
    """Convert a schema quantity into an ``Amount``.

    ``key`` names unknown vars (use the movement ID so a var stays shared across states).
    ``QRelative`` must go through ``evaluate``; here it raises ``MissingReference`` unless the
    expression needs no states.
    """
    key = key or _stable_key(q)
    if isinstance(q, QExact | QApprox):
        approx = isinstance(q, QApprox)
        if unit_dimension(q.unit)[0] is None:
            var = _household_var(q, key)
            return var_amount(var, q.value, approx=approx)
        return _numeric(q.value, q.unit, approx=approx)
    if isinstance(q, QHouseholdCount):
        approx = q.qualifier is not None
        cap = q.verified_capacity
        if cap is not None and unit_dimension(cap.unit)[0] is not None:
            per = _numeric(cap.value, cap.unit)
            return Amount(
                dim=per.dim, const=per.const * q.value, unit=per.unit, approx=approx or q.fill != "level"
            )
        return var_amount(_household_var(q, key), q.value, approx=approx)
    if isinstance(q, QInterval):
        lo, hi = _numeric(q.low, q.unit), _numeric(q.high, q.unit)
        if lo.const == hi.const:
            return lo
        var = Var(
            key=f"iv:{key}",
            kind="numeric",
            label=f"{clean(q.low)}–{clean(q.high)} {q.unit}",
            dim=lo.dim,
            lo=lo.const,
            hi=hi.const,
            display_unit=lo.unit,
        )
        return var_amount(var)
    if isinstance(q, QLowerBound):
        b = _numeric(q.value, q.unit)
        var = Var(
            key=f"lb:{key}",
            kind="numeric",
            label=f"at least {clean(q.value)} {q.unit}",
            dim=b.dim,
            lo=b.const,
            hi=None,
            display_unit=b.unit,
        )
        return var_amount(var)
    if isinstance(q, QUpperBound):
        b = _numeric(q.value, q.unit)
        var = Var(
            key=f"ub:{key}",
            kind="numeric",
            label=f"at most {clean(q.value)} {q.unit}",
            dim=b.dim,
            lo=ZERO,
            hi=b.const,
            display_unit=b.unit,
        )
        return var_amount(var)
    if isinstance(q, QQualitative):
        return var_amount(Var(key=f"unk:{key}", kind="unknown", label=q.phrase))
    if isinstance(q, QCondition):
        return var_amount(Var(key=f"unk:{key}", kind="unknown", label=q.condition))
    if isinstance(q, QUnknown):
        return var_amount(Var(key=f"unk:{key}", kind="unknown", label=q.reason or "unknown amount"))
    if isinstance(q, QRelative):
        return evaluate_amount(q.expr, None, key=key)
    raise QuantityError(f"unsupported quantity {type(q).__name__}")


def _in_unit(base: Decimal, dim: str, unit: str | None) -> tuple[Decimal, str]:
    unit = unit or BASE_UNIT[dim]
    table = MASS_UNITS if dim == "mass" else VOLUME_UNITS
    factor = table.get(unit, Decimal(1))
    value = base / factor
    if value != value.quantize(Decimal("0.000001")):
        unit, value = BASE_UNIT[dim], base
    return clean(value), unit


def _var_expr(var: Var, coef: Decimal) -> QExpr:
    c = abs(coef)
    if var.kind == "household":
        return ExprQuantity(
            quantity=QHouseholdCount(
                value=clean(c), unit=var.unit or var.label, tool_ref=var.tool_ref, fill=var.fill
            )
        )  # type: ignore[arg-type]
    if var.kind == "numeric" and var.dim:
        lo = var.lo * c if var.lo is not None else None
        hi = var.hi * c if var.hi is not None else None
        unit = var.display_unit
        if lo is not None and hi is not None:
            lv, u = _in_unit(lo, var.dim, unit)
            hv, _ = _in_unit(hi, var.dim, u)
            return ExprQuantity(quantity=QInterval(low=max(lv, ZERO), high=hv, unit=u))
        if lo is not None and lo > 0:
            lv, u = _in_unit(lo, var.dim, unit)
            return ExprQuantity(quantity=QLowerBound(value=lv, unit=u))
        if hi is not None:
            hv, u = _in_unit(hi, var.dim, unit)
            return ExprQuantity(quantity=QUpperBound(value=hv, unit=u))
    base: QExpr = ExprUnresolved(note=var.label)
    return base if c == 1 else ExprScale(factor=c, operand=base)


def _const_expr(value: Decimal, a: Amount, approx: bool) -> QExpr:
    v, u = _in_unit(value, a.dim, a.unit) if a.dim else (clean(value), "")
    q = QApprox(value=v, unit=u) if approx else QExact(value=v, unit=u)
    return ExprQuantity(quantity=q)


def to_quantity(a: Amount, *, zero_unit: str = "g") -> Quantity:
    """Render an ``Amount`` as the most specific honest schema quantity."""
    if not a.terms:
        if a.const >= 0:
            if a.dim is None:
                if a.const == 0:
                    zq = QApprox if a.approx else QExact
                    return zq(value=ZERO, unit=zero_unit)
                raise QuantityError("dimensionless constant cannot be rendered")
            v, u = _in_unit(a.const, a.dim, a.unit)
            return QApprox(value=v, unit=u) if a.approx else QExact(value=v, unit=u)
        # Negative balance: keep it visible as 0 - x, never clamp.
        assert a.dim is not None
        left = _const_expr(ZERO, a, a.approx)
        return QRelative(expr=ExprSub(left=left, right=_const_expr(-a.const, a, a.approx)))
    lo, hi = a.bounds()
    only_numeric = all(v.kind == "numeric" for v, _ in a.terms)
    if only_numeric and a.dim and lo is not None and lo >= 0 and not a.approx:
        unit = a.unit
        if hi is not None:
            lv, u = _in_unit(lo, a.dim, unit)
            hv, _ = _in_unit(hi, a.dim, u)
            return QExact(value=lv, unit=u) if lv == hv else QInterval(low=lv, high=hv, unit=u)
        lv, u = _in_unit(lo, a.dim, unit)
        return QLowerBound(value=lv, unit=u)
    all_positive = all(c > 0 for _, c in a.terms)
    if not _has_household(a) and all_positive and a.dim and a.const > 0 and not a.approx:
        # "thoda, phir 30 g aur": at least the known part.
        v, u = _in_unit(lo if lo is not None else a.const, a.dim, a.unit)
        return QLowerBound(value=v, unit=u)
    return QRelative(expr=to_expr(a))


def _has_household(a: Amount) -> bool:
    return any(v.kind == "household" for v, _ in a.terms)


def to_expr(a: Amount) -> QExpr:
    """Symbolic expression for an amount: positive parts minus negative parts."""
    pos: list[QExpr] = []
    negs: list[QExpr] = []
    if a.const > 0 or (a.const == 0 and not any(c > 0 for _, c in a.terms) and a.dim):
        pos.append(_const_expr(a.const, a, a.approx))
    elif a.const < 0:
        negs.append(_const_expr(-a.const, a, a.approx))
    for var, coef in a.terms:
        (pos if coef > 0 else negs).append(_var_expr(var, coef))

    def combine(parts: list[QExpr]) -> QExpr:
        return parts[0] if len(parts) == 1 else ExprAdd(operands=parts)

    if not pos:
        pos = [ExprQuantity(quantity=QExact(value=ZERO, unit=a.unit or "g"))]
    if not negs:
        return combine(pos)
    return ExprSub(left=combine(pos), right=combine(negs))


def quantity_to_expr(q: Quantity) -> QExpr:
    if isinstance(q, QRelative):
        return q.expr
    if isinstance(q, QExact | QApprox | QInterval | QLowerBound | QUpperBound | QHouseholdCount):
        return ExprQuantity(quantity=q)
    if isinstance(q, QQualitative):
        return ExprUnresolved(note=q.phrase)
    if isinstance(q, QCondition):
        return ExprUnresolved(note=q.condition)
    return ExprUnresolved(note=getattr(q, "reason", None) or "unknown amount")


def is_exact(q: Quantity) -> bool:
    return isinstance(q, QExact)


def quantities_equal(a: Quantity, b: Quantity) -> bool:
    try:
        return to_amount(a).signature() == to_amount(b).signature()
    except QuantityError:
        return a == b


def bounds(
    q: Quantity, states: StateLookup | LedgerResult | None = None
) -> tuple[Decimal | None, Decimal | None, str | None]:
    """Numeric bounds in the base unit plus the dimension, for any quantity."""
    a = evaluate_amount(q.expr, _lookup(states)) if isinstance(q, QRelative) else to_amount(q)
    lo, hi = a.bounds()
    return lo, hi, a.dim


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------


class StateLookup(Protocol):
    def lookup(self, batch_ref: str, version: str, action_ref: str | None, portion: str) -> Amount:
        """Return the batch amount for an ``ExprRef``/``ExprRemainder``; raise MissingReference."""
        ...


class LedgerLookup:
    """``StateLookup`` over a finished ``LedgerResult`` (combined states only)."""

    def __init__(self, ledger: LedgerResult):
        self.by_batch: dict[str, list[BatchState]] = {}
        for st in ledger.states:
            if st.alternative_id is None:
                self.by_batch.setdefault(st.batch_id, []).append(st)
        for sts in self.by_batch.values():
            sts.sort(key=lambda s: s.version)

    def lookup(self, batch_ref: str, version: str, action_ref: str | None, portion: str) -> Amount:
        states = self.by_batch.get(batch_ref)
        if not states:
            raise MissingReference(f"no ledger states for batch {batch_ref!r}")
        if version == "original":
            st = states[0]
        elif version == "current":
            st = states[-1]
        else:
            idx = next((i for i, s in enumerate(states) if s.after_action == action_ref), None)
            if idx is None:
                raise MissingReference(f"batch {batch_ref!r} has no state after action {action_ref!r}")
            st = states[idx] if version == "after_action" else states[max(idx - 1, 0)]
        return _portion_amount(st, portion, batch_ref)


def _portion_amount(st: BatchState, portion: str, key: str) -> Amount:
    free = to_amount(st.free, key=f"{key}:free:{st.version}")
    if portion == "free":
        return free
    reserved = to_amount(st.reserved, key=f"{key}:reserved:{st.version}")
    return reserved if portion == "reserved" else add(free, reserved)


def _lookup(states: StateLookup | LedgerResult | None) -> StateLookup | None:
    if isinstance(states, LedgerResult):
        return LedgerLookup(states)
    return states


def evaluate_amount(expr: QExpr, states: StateLookup | None, *, key: str = "expr") -> Amount:
    """Evaluate a ``QExpr`` to an ``Amount``. Raises ``QuantityError`` subclasses."""
    if isinstance(expr, ExprQuantity):
        return to_amount(expr.quantity, key=key)
    if isinstance(expr, ExprRef):
        if states is None:
            raise MissingReference(f"reference to {expr.batch_ref!r} needs ledger states")
        if expr.version in ("before_action", "after_action") and not expr.action_ref:
            raise MissingReference(f"{expr.version} reference to {expr.batch_ref!r} has no action_ref")
        return states.lookup(expr.batch_ref, expr.version, expr.action_ref, expr.portion)
    if isinstance(expr, ExprRemainder):
        if states is None:
            raise MissingReference(f"remainder of {expr.batch_ref!r} needs ledger states")
        if expr.before_action:
            return states.lookup(expr.batch_ref, "before_action", expr.before_action, "free")
        return states.lookup(expr.batch_ref, "current", None, "free")
    if isinstance(expr, ExprScale):
        return scale(evaluate_amount(expr.operand, states, key=f"{key}.s"), expr.factor)
    if isinstance(expr, ExprAdd):
        total = evaluate_amount(expr.operands[0], states, key=f"{key}.0")
        for i, op in enumerate(expr.operands[1:], start=1):
            total = add(total, evaluate_amount(op, states, key=f"{key}.{i}"))
        return total
    if isinstance(expr, ExprSub):
        return sub(
            evaluate_amount(expr.left, states, key=f"{key}.l"),
            evaluate_amount(expr.right, states, key=f"{key}.r"),
        )
    if isinstance(expr, ExprUnresolved):
        label = expr.note or "unresolved amount"
        if not expr.alternatives:
            return var_amount(Var(key=f"unk:{key}", kind="unknown", label=label))
        alts = [evaluate_amount(a, states, key=f"{key}.a{i}") for i, a in enumerate(expr.alternatives)]
        if all(a.signature() == alts[0].signature() for a in alts[1:]):
            return alts[0]
        return hull(alts, key=f"alt:{key}", label=label)
    raise QuantityError(f"unsupported expression {type(expr).__name__}")


def evaluate(expr: QExpr, states: StateLookup | LedgerResult | None = None) -> Quantity:
    """Evaluate a safe expression tree to a schema ``Quantity``.

    Disagreeing ``unresolved`` alternatives come back as ``QRelative(ExprUnresolved(...))`` with
    each alternative evaluated, never as a picked value.
    """
    lookup = _lookup(states)
    if isinstance(expr, ExprUnresolved) and expr.alternatives:
        alts = [evaluate_amount(a, lookup, key=f"expr.a{i}") for i, a in enumerate(expr.alternatives)]
        if all(a.signature() == alts[0].signature() for a in alts[1:]):
            return to_quantity(alts[0])
        return QRelative(
            expr=ExprUnresolved(note=expr.note, alternatives=[quantity_to_expr(to_quantity(a)) for a in alts])
        )
    return to_quantity(evaluate_amount(expr, lookup))


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

_PLURAL_SKIP = {"g", "kg", "mg", "ml", "l", "tsp", "tbsp", "gm", "gms"}


def _singular(unit: str) -> str:
    u = unit.lower()
    if u.endswith("es") and u[:-2].endswith(("ss", "sh", "ch", "x")):
        return u[:-2]
    if u.endswith("s") and not u.endswith("ss"):
        return u[:-1]
    return u


def _plural(unit: str, value: Decimal) -> str:
    if value == 1 or unit.lower() in _PLURAL_SKIP:
        return unit
    if unit.endswith(("ss", "sh", "ch", "x")):
        return unit + "es"
    if unit.endswith("s"):
        return unit
    return unit + "s"


def _num(d: Decimal) -> str:
    return format(clean(d), "f")


def _household_text(q: QHouseholdCount) -> str:
    unit = q.unit
    base = f"{_num(q.value)} {_plural(unit, q.value)}"
    if q.qualifier:
        base = f"about {base}"
    if q.fill and q.fill not in ("level", "unknown"):
        base = f"{base} ({q.fill})"
    if q.verified_capacity is not None:
        cap = q.verified_capacity
        return f"{base} ({_num(cap.value)} {cap.unit} each, verified)"
    tool = _singular(unit)
    if tool in ("spoonful", "spoon", "chamach", "tsp", "tbsp", "teaspoon", "tablespoon"):
        tool = "spoon"
    return f"{base} ({tool} size unknown)"


def display_quantity(q: Quantity) -> str:
    """Protected, template-safe text for a quantity. Never converts or invents numbers."""
    if isinstance(q, QExact):
        if unit_dimension(q.unit)[0] is None:
            return f"{_num(q.value)} {_plural(q.unit, q.value)} (size unknown)"
        return f"{_num(q.value)} {q.unit}"
    if isinstance(q, QApprox):
        word = q.qualifier or "about"
        return f"{word} {_num(q.value)} {_plural(q.unit, q.value)}"
    if isinstance(q, QInterval):
        return f"{_num(q.low)}–{_num(q.high)} {q.unit}"
    if isinstance(q, QLowerBound):
        return f"at least {_num(q.value)} {q.unit}"
    if isinstance(q, QUpperBound):
        return f"at most {_num(q.value)} {q.unit}"
    if isinstance(q, QHouseholdCount):
        return _household_text(q)
    if isinstance(q, QQualitative):
        return f"{q.phrase} (amount not specified)"
    if isinstance(q, QCondition):
        return q.condition
    if isinstance(q, QUnknown):
        return "amount unknown" + (f" ({q.reason})" if q.reason else "")
    if isinstance(q, QRelative):
        return display_expr(q.expr)
    return "amount unknown"


def display_expr(expr: QExpr) -> str:
    if isinstance(expr, ExprQuantity):
        return display_quantity(expr.quantity)
    if isinstance(expr, ExprRef):
        what = {
            "original": "the original",
            "current": "the current",
            "before_action": "what was left of",
            "after_action": "what was left of",
        }[expr.version]
        portion = "" if expr.portion == "free" else f" ({expr.portion} portion)"
        return f"{what} {expr.batch_ref}{portion}"
    if isinstance(expr, ExprRemainder):
        return f"the rest of {expr.batch_ref}"
    if isinstance(expr, ExprScale):
        inner = display_expr(expr.operand)
        names = {
            Decimal("0.5"): "half of",
            Decimal("0.25"): "a quarter of",
            Decimal("0.75"): "three quarters of",
        }
        return f"{names.get(expr.factor, _num(expr.factor) + ' ×')} {inner}"
    if isinstance(expr, ExprAdd):
        return " plus ".join(display_expr(o) for o in expr.operands)
    if isinstance(expr, ExprSub):
        left = expr.left
        lq = left.quantity if isinstance(left, ExprQuantity) else None
        if isinstance(lq, QExact | QApprox) and lq.value == 0:
            return f"-{display_expr(expr.right)} (negative balance)"
        if isinstance(left, ExprQuantity):
            return f"the rest of the original {display_expr(left)} after using {display_expr(expr.right)}"
        return f"{display_expr(left)} minus {display_expr(expr.right)}"
    if isinstance(expr, ExprUnresolved):
        if expr.alternatives:
            alts = " or ".join(display_expr(a) for a in expr.alternatives)
            return f"unresolved: {alts}" + (f" ({expr.note})" if expr.note else "")
        return expr.note or "an unresolved amount"
    return "amount unknown"


def rest_of(original: Quantity) -> str:
    """ "the rest of the original 100 g" for planned remainder uses."""
    return f"the rest of the original {display_quantity(original)}"
