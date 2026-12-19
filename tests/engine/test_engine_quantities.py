"""Quantity arithmetic, conversion, expressions and protected display (plan section 7)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from engine_builders import D, about, declare, grams, ml, run, spoons, use

from andaaz.quantities import (
    IncompatibleUnits,
    MissingReference,
    add,
    display_quantity,
    evaluate,
    scale,
    sub,
    to_amount,
    to_quantity,
)
from andaaz.schemas import (
    ExprAdd,
    ExprQuantity,
    ExprRef,
    ExprRemainder,
    ExprScale,
    ExprSub,
    ExprUnresolved,
    QCondition,
    QExact,
    QHouseholdCount,
    QInterval,
    QLowerBound,
    QQualitative,
    QRelative,
    QUnknown,
)


def amt(v, unit="g"):
    return to_amount(QExact(value=D(v), unit=unit))


def test_point_three_minus_point_one_minus_point_two_is_exactly_zero():
    parsed = [QExact.model_validate({"value": v, "unit": "g"}) for v in (0.3, 0.1, 0.2)]
    a, b, c = (to_amount(q) for q in parsed)
    q = to_quantity(sub(sub(a, b), c))
    assert isinstance(q, QExact) and q.value == 0 and format(q.value, "f") == "0"


def test_compatible_units_convert():
    assert to_quantity(sub(amt(1, "kg"), amt(200))) == QExact(value=D(800), unit="g")
    assert to_quantity(add(amt(1, "l"), amt(250, "ml"))) == QExact(value=D(1250), unit="ml")
    assert to_quantity(add(amt(500, "mg"), amt(1))) == QExact(value=D("1.5"), unit="g")
    # Same unit stays in that unit.
    assert to_quantity(add(amt(1, "kg"), amt(2, "kg"))) == QExact(value=D(3), unit="kg")


def test_mass_and_volume_never_mix():
    with pytest.raises(IncompatibleUnits):
        sub(amt(100), amt(30, "ml"))


def test_household_counts_stay_symbolic():
    two = to_amount(spoons(2))
    assert not two.is_exact and two.dim is None
    q = to_quantity(sub(amt(100), two))
    assert isinstance(q, QRelative)
    assert "spoon size unknown" in display_quantity(q)


def test_same_utensil_counts_combine_distinct_ones_do_not():
    same = add(to_amount(spoons(2, "katori-1")), to_amount(spoons(1, "katori-1")))
    assert len(same.terms) == 1 and same.terms[0][1] == 3
    diff = add(to_amount(spoons(1, "katori-1")), to_amount(spoons(1, "katori-2")))
    assert len(diff.terms) == 2


def test_tsp_converts_only_with_verified_capacity():
    unverified = to_amount(QExact(value=D(2), unit="tsp"))
    assert not unverified.is_exact
    verified = to_amount(
        QHouseholdCount(value=D(2), unit="tsp", fill="level", verified_capacity=QExact(value=D(5), unit="ml"))
    )
    assert verified.is_exact and to_quantity(verified) == QExact(value=D(10), unit="ml")
    heaped = to_amount(
        QHouseholdCount(
            value=D(2), unit="tsp", fill="heaped", verified_capacity=QExact(value=D(5), unit="ml")
        )
    )
    assert not heaped.is_exact


def test_unknown_is_never_zero():
    u = to_amount(QUnknown())
    assert not u.is_exact
    assert u.bounds() == (D(0), None)
    q = to_quantity(sub(amt(100), u))
    assert not isinstance(q, QExact)
    assert to_amount(QCondition(condition="until submerged")).bounds()[1] is None


def test_thoda_plus_30_g_is_at_least_30_g():
    q = to_quantity(add(to_amount(QQualitative(phrase="thoda")), amt(30)))
    assert q == QLowerBound(value=D(30), unit="g")
    assert display_quantity(q) == "at least 30 g"


def test_interval_and_shared_variable():
    use_ = to_amount(QInterval(low=D(20), high=D(30), unit="g"), key="M1")
    rest = sub(amt(100), use_)
    assert to_quantity(rest) == QInterval(low=D(70), high=D(80), unit="g")
    # used + rest is exactly the opening: the variable is shared, not two independent ranges.
    assert to_quantity(add(rest, use_)) == QExact(value=D(100), unit="g")


def test_approximation_propagates():
    q = to_quantity(sub(amt(100), to_amount(about(30))))
    assert q.kind == "approximate" and q.value == 70
    assert display_quantity(q) == "about 70 g"


def test_scale_is_exact_decimal():
    assert to_quantity(scale(amt(100), D("0.5"))) == QExact(value=D(50), unit="g")
    assert to_quantity(scale(amt(1, "kg"), D("0.25"))) == QExact(value=D("0.25"), unit="kg")


def test_negative_balance_is_visible_not_clamped():
    q = to_quantity(sub(amt(20), amt(30)))
    assert isinstance(q, QRelative)
    assert display_quantity(q).startswith("-10 g")


def test_evaluate_half_original_vs_half_remaining_against_ledger():
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1),
        use("A2", "ghee", spoons(1), order=2, status="planned"),
    )
    half_orig = ExprScale(factor=D("0.5"), operand=ExprRef(batch_ref="ghee", version="original"))
    half_rem = ExprScale(factor=D("0.5"), operand=ExprRemainder(batch_ref="ghee"))
    half_prev = ExprScale(
        factor=D("0.5"),
        operand=ExprSub(
            left=ExprRef(batch_ref="ghee", version="before_action", action_ref="A1"),
            right=ExprRef(batch_ref="ghee", version="after_action", action_ref="A1"),
        ),
    )
    assert evaluate(half_orig, ledger) == QExact(value=D(50), unit="g")
    assert evaluate(half_rem, ledger) == QExact(value=D(35), unit="g")
    assert evaluate(half_prev, ledger) == QExact(value=D(15), unit="g")


def test_evaluate_needs_states_for_references():
    with pytest.raises(MissingReference):
        evaluate(ExprRef(batch_ref="ghee"))


def test_evaluate_unresolved_alternatives():
    agree = ExprUnresolved(
        note="which pour",
        alternatives=[
            ExprQuantity(quantity=grams(30)),
            ExprAdd(operands=[ExprQuantity(quantity=grams(10)), ExprQuantity(quantity=grams(20))]),
        ],
    )
    assert evaluate(agree) == QExact(value=D(30), unit="g")
    disagree = ExprUnresolved(
        note="one or two pours",
        alternatives=[ExprQuantity(quantity=grams(70)), ExprQuantity(quantity=grams(40))],
    )
    q = evaluate(disagree)
    assert isinstance(q, QRelative) and isinstance(q.expr, ExprUnresolved)
    assert display_quantity(q) == "unresolved: 70 g or 40 g (one or two pours)"
    assert not isinstance(evaluate(ExprUnresolved(note="no basis")), QExact)


def test_display_protected_strings():
    assert display_quantity(spoons(2, None)) == "2 spoonfuls (spoon size unknown)"
    assert (
        display_quantity(QHouseholdCount(value=D(2), unit="katori", qualifier="lagbhag"))
        == "about 2 katoris (katori size unknown)"
    )
    assert display_quantity(QExact(value=D(100), unit="g")) == "100 g"
    assert display_quantity(QQualitative(phrase="thoda sa")) == "thoda sa (amount not specified)"
    rest = QRelative(
        expr=ExprSub(left=ExprQuantity(quantity=grams(100)), right=ExprQuantity(quantity=spoons(2)))
    )
    assert display_quantity(rest).startswith("the rest of the original 100 g")
    assert display_quantity(QInterval(low=D(70), high=D(80), unit="g")) == "70–80 g"
    assert display_quantity(QExact(value=Decimal("0.80"), unit="kg")) == "0.8 kg"


def test_paune_do_glass_keeps_capacity_unknown():
    q = QHouseholdCount(value=D("1.75"), unit="glass")
    assert display_quantity(q) == "1.75 glasses (glass size unknown)"
    assert not to_amount(q).is_exact


def test_ml_display_unit_kept():
    assert to_quantity(sub(amt(500, "ml"), amt(200, "ml"))) == ml(300)
