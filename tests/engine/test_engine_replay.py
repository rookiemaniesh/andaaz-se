"""Plan section 10 deterministic regression cases (ledger rows) and section 30.3 balance example."""

from __future__ import annotations

from engine_builders import (
    D,
    about,
    act,
    after,
    codes,
    declare,
    edge,
    exact,
    free,
    grams,
    graph,
    half_of_original,
    half_of_remaining,
    ml,
    mv,
    reserved,
    rest_of,
    run,
    spoons,
    supersedes,
    thoda,
    uncertainty,
    unknown,
    use,
    used,
)

from andaaz.quantities import display_quantity
from andaaz.replay import alternatives_of, opening_state, replay_ledger
from andaaz.schemas import (
    ExprSub,
    ExprUnresolved,
    QExact,
    QInterval,
    QLowerBound,
    QRelative,
    UncertaintyRecord,
)

# --- section 10 rows ---------------------------------------------------------------------


def test_late_disclosure_of_original_stock():
    """30 g used, original 100 g disclosed later -> 70 g remaining."""
    ledger = run(use("A1", "ghee", grams(30), order=1), declare("A2", "ghee", grams(100), order=2))
    assert exact(free(ledger, "ghee"), 70)
    assert exact(opening_state(ledger, "ghee").free, 100)
    assert not ledger.conflicts


def test_repeated_declaration_never_resets():
    """100 g declared twice, 30 g used -> 70 g remaining."""
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1),
        declare("A2", "ghee", grams(100), order=2),
    )
    assert exact(free(ledger, "ghee"), 70)
    assert exact(used(ledger, "ghee"), 30)


def test_refill_adds_once():
    """100 g initial, 30 g used, 100 g refill -> 170 g remaining."""
    ledger = run(
        declare("A0", "ghee", grams(100), order=0, role="starting_stock"),
        use("A1", "ghee", grams(30), order=1),
        act("A2", mv("A2.m", "ghee", "refill", grams(100)), order=2),
    )
    assert exact(free(ledger, "ghee"), 170)
    assert exact(used(ledger, "ghee"), 30)


def _two_mentions(**kw):
    return [
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1, **kw.get("a1", {})),
        use("A2", "ghee", grams(30), order=2, **kw.get("a2", {})),
    ]


def test_one_pour_versus_two_pours():
    """Two mentions linked to one 30 g pour vs two genuine pours -> 70 g vs 40 g."""
    one = run(
        declare("A0", "ghee", grams(100), order=0),
        act("A1", mv("A1.m", "ghee", "use", grams(30)), order=1, claim_ids=["C1", "C2"]),
    )
    two = run(*_two_mentions())
    assert exact(free(one, "ghee"), 70)
    assert exact(free(two, "ghee"), 40)


def test_same_occurrence_edge_is_not_double_counted():
    ledger = run(*_two_mentions(), edges=[edge("A1", "A2", "same_occurrence")])
    assert exact(free(ledger, "ghee"), 70)
    assert ledger.skipped_action_ids["A2"].startswith("same occurrence")


def test_unresolved_identity_gives_no_exact_remainder():
    """Same mentions, no evidence resolving identity -> no exact remainder."""
    ledger = run(
        *_two_mentions(a1={"uncertainty_ids": ["U1"]}, a2={"uncertainty_ids": ["U1"]}),
        uncertainties=[uncertainty("U1", one_pour=["A1"], two_pours=["A1", "A2"])],
    )
    combined = free(ledger, "ghee")
    assert not isinstance(combined, QExact)
    assert isinstance(combined, QRelative) and isinstance(combined.expr, ExprUnresolved)
    alts = alternatives_of(ledger, "ghee")
    assert exact(alts["U1:one_pour"].free, 70)
    assert exact(alts["U1:two_pours"].free, 40)
    assert "ghee.free" in ledger.unresolved_fields
    # The opening stays established.
    assert exact(opening_state(ledger, "ghee").free, 100)
    assert "70 g or 40 g" in display_quantity(combined)


def test_unstructured_uncertainty_is_a_possible_change():
    rec = UncertaintyRecord(
        id="U1", description="one or two pours", alternatives=[{"note": "one"}, {"note": "two"}]
    )
    ledger = run(*_two_mentions(a2={"uncertainty_ids": ["U1"]}), uncertainties=[rec])
    q = free(ledger, "ghee")
    assert isinstance(q, QInterval) and q.low == 40 and q.high == 70
    assert "UNCERTAINTY_UNSTRUCTURED" in codes(ledger)


def test_correction_then_half_used():
    """100 g corrected to 80 g, half used -> 40 g remaining."""
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        declare("A0b", "ghee", grams(80), order=1),
        use("A1", "ghee", half_of_original("ghee"), order=2),
        edges=[supersedes("A0b", "A0")],
    )
    assert exact(free(ledger, "ghee"), 40)
    assert exact(ledger.movement_amounts["A1.m"], 40)
    assert ledger.skipped_action_ids["A0"].startswith("superseded")


def _corr_graph(*edges, extra=()):
    return graph(
        declare("A0", "ghee", grams(100), order=0),
        declare("B", "ghee", grams(90), order=1),
        declare("C", "ghee", grams(80), order=2),
        *extra,
        use("U", "ghee", grams(30), order=9),
        edges=list(edges),
    )


def test_correction_chain_is_followed():
    ledger = replay_ledger(_corr_graph(supersedes("B", "A0"), supersedes("C", "B")))
    assert exact(free(ledger, "ghee"), 50)
    assert not ledger.conflicts


def test_competing_corrections_are_flagged():
    ledger = replay_ledger(_corr_graph(supersedes("B", "A0"), supersedes("C", "A0")))
    assert "CORRECTION_CONFLICT" in codes(ledger)
    assert not isinstance(free(ledger, "ghee"), QExact)
    # Insertion order never decides: reversing the edge list gives the same result.
    again = replay_ledger(_corr_graph(supersedes("C", "A0"), supersedes("B", "A0")))
    assert again == ledger


def test_correction_with_missing_target_is_flagged():
    ledger = replay_ledger(_corr_graph(supersedes("B", "A0"), supersedes("C", "B"), supersedes("C", "NOPE")))
    assert "CORRECTION_MISSING_TARGET" in codes(ledger)
    assert exact(free(ledger, "ghee"), 50)  # the valid chain still applies


def test_correction_cycle_terminates_and_is_flagged():
    ledger = replay_ledger(_corr_graph(supersedes("B", "C"), supersedes("C", "B"), supersedes("B", "A0")))
    assert "CORRECTION_CYCLE" in codes(ledger)
    assert not isinstance(free(ledger, "ghee"), QExact)
    assert exact(used(ledger, "ghee"), 30)


def test_competing_corrections_of_a_use_never_look_exact():
    g = graph(
        declare("A0", "ghee", grams(100), order=0),
        use("U1", "ghee", grams(30), order=1),
        use("U2", "ghee", grams(20), order=2),
        use("U3", "ghee", grams(25), order=3),
        edges=[supersedes("U2", "U1"), supersedes("U3", "U1")],
    )
    ledger = replay_ledger(g)
    assert "CORRECTION_CONFLICT" in codes(ledger)
    assert not isinstance(free(ledger, "ghee"), QExact)


def test_decimal_subtraction_is_exact():
    """0.3 minus 0.1 minus 0.2 in one unit -> exactly zero (inputs parsed from JSON floats)."""
    g = graph(
        declare("A0", "salt", QExact.model_validate({"value": 0.3, "unit": "g"}), order=0),
        use("A1", "salt", QExact.model_validate({"value": 0.1, "unit": "g"}), order=1),
        use("A2", "salt", QExact.model_validate({"value": 0.2, "unit": "g"}), order=2),
    )
    q = free(replay_ledger(g), "salt")
    assert isinstance(q, QExact) and q.value == 0 and str(q.value) == "0"


def test_independent_batch_is_unaffected():
    """Ghee uncertain, milk independent -> milk unaffected."""
    milk = [declare("M0", "milk", ml(500), order=0), use("M1", "milk", ml(200), order=5)]
    base = run(*milk)
    ledger = run(
        *_two_mentions(a1={"uncertainty_ids": ["U1"]}, a2={"uncertainty_ids": ["U1"]}),
        *milk,
        uncertainties=[uncertainty("U1", one_pour=["A1"], two_pours=["A1", "A2"])],
    )
    assert exact(free(ledger, "milk"), 300, "ml")
    assert alternatives_of(ledger, "milk") == {}
    assert [s for s in ledger.states if s.batch_id == "milk"] == [
        s for s in base.states if s.batch_id == "milk"
    ]


def test_reserve_then_use_reserved_does_not_double_deduct():
    """100 g stock, 20 g reserved then used -> 80 g free, no double deduction."""
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        act("A1", mv("A1.m", "ghee", "reserve", grams(20)), order=1),
        use("A2", "ghee", grams(20), order=2, portion="reserved"),
    )
    assert exact(after(ledger, "ghee", "A1").free, 80)
    assert exact(after(ledger, "ghee", "A1").reserved, 20)
    assert exact(free(ledger, "ghee"), 80)
    assert exact(reserved(ledger, "ghee"), 0)
    assert exact(used(ledger, "ghee"), 20)


def test_using_more_than_reserved_is_impossible():
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        act("A1", mv("A1.m", "ghee", "reserve", grams(20)), order=1),
        use("A2", "ghee", grams(30), order=2, portion="reserved"),
    )
    assert "IMPOSSIBLE_TRANSFER" in {d.code for d in ledger.conflicts}


def test_half_original_vs_half_remaining():
    """Half original vs half remaining after 30 g of 100 g used -> 50 g vs 35 g added."""
    base = [declare("A0", "ghee", grams(100), order=0), use("A1", "ghee", grams(30), order=1)]
    orig = run(*base, use("A2", "ghee", half_of_original("ghee"), order=2))
    rem = run(*base, use("A2", "ghee", half_of_remaining("ghee", "A2"), order=2))
    assert exact(orig.movement_amounts["A2.m"], 50)
    assert exact(rem.movement_amounts["A2.m"], 35)
    assert exact(free(orig, "ghee"), 20)
    assert exact(free(rem, "ghee"), 35)


def test_uncalibrated_spoonfuls_leave_symbolic_remainder():
    """100 g minus two uncalibrated spoonfuls -> symbolic remainder, no invented conversion."""
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", spoons(2), order=1),
        use("A2", "ghee", rest_of("ghee", "A2"), order=2, status="planned"),
    )
    q = free(ledger, "ghee")
    assert isinstance(q, QRelative) and isinstance(q.expr, ExprSub)
    text = display_quantity(q)
    assert "100 g" in text and "2 spoonfuls" in text and "spoon size unknown" in text
    assert "g" not in display_quantity(used(ledger, "ghee")).replace("spoonful", "")
    assert "ghee.free" in ledger.unresolved_fields
    assert ledger.skipped_action_ids["A2"] == "not executed (planned)"


def test_replay_is_idempotent_and_pure():
    """Replaying the same graph twice -> identical state, no duplicate usage."""
    g = graph(
        *_two_mentions(a1={"uncertainty_ids": ["U1"]}, a2={"uncertainty_ids": ["U1"]}),
        declare("M0", "milk", ml(500), order=0),
        use("M1", "milk", spoons(1, "ladle-1"), order=3),
        uncertainties=[uncertainty("U1", one_pour=["A1"], two_pours=["A1", "A2"])],
    )
    before = g.model_dump_json()
    first, second = replay_ledger(g), replay_ledger(g)
    assert first == second
    assert first.model_dump_json() == second.model_dump_json()
    assert g.model_dump_json() == before
    assert len(first.applied_movement_ids) == len(set(first.applied_movement_ids))


def test_duplicate_action_from_retry_counts_once():
    a1 = use("A1", "ghee", grams(30), order=1)
    ledger = run(declare("A0", "ghee", grams(100), order=0), a1, a1)
    assert exact(free(ledger, "ghee"), 70)
    assert "DUPLICATE_ID" in codes(ledger)


def test_non_executed_uses_never_move_stock():
    """Planned, optional, negated or habitual use -> no confirmed stock movement."""
    acts = [
        declare("A0", "ghee", grams(100), order=0),
        use("P", "ghee", grams(10), order=1, status="planned"),
        use("O", "ghee", grams(10), order=2, status="optional"),
        use("N", "ghee", grams(10), order=3, status="negated"),
        use("C", "ghee", grams(10), order=4, status="conditional"),
        act("H", mv("H.m", "ghee", "habit", grams(150)), order=5),
    ]
    ledger = run(*acts)
    assert exact(free(ledger, "ghee"), 100)
    assert exact(used(ledger, "ghee"), 0)
    assert {"P", "O", "N", "C"} <= set(ledger.skipped_action_ids)
    assert ledger.skipped_action_ids["H.m"].startswith("role habit")
    assert ledger.applied_movement_ids == []


def test_summary_plus_children_counts_exactly_three_pours():
    """Summary of three pours plus three child actions -> exactly three pours."""
    kids = [use(f"K{i}", "water", ml(100), order=i, group_id="S") for i in (1, 2, 3)]
    summary = act(
        "S", mv("S.m", "water", "use", ml(300)), order=4, is_summary=True, child_ids=["K1", "K2", "K3"]
    )
    ledger = run(declare("A0", "water", ml(1000), order=0), *kids, summary)
    assert exact(used(ledger, "water"), 300, "ml")
    assert exact(free(ledger, "water"), 700, "ml")
    assert sorted(ledger.applied_movement_ids) == ["K1.m", "K2.m", "K3.m"]
    assert "S.m" in ledger.skipped_action_ids


def test_summary_without_children_still_counts_once():
    summary = act("S", mv("S.m", "water", "use", ml(300)), order=4, is_summary=True)
    ledger = run(declare("A0", "water", ml(1000), order=0), summary)
    assert exact(free(ledger, "water"), 700, "ml")


def test_summary_mismatch_is_reported():
    kids = [use(f"K{i}", "water", ml(100), order=i, group_id="S") for i in (1, 2)]
    summary = act("S", mv("S.m", "water", "use", ml(300)), order=4, is_summary=True)
    ledger = run(declare("A0", "water", ml(1000), order=0), *kids, summary)
    assert "SUMMARY_MISMATCH" in codes(ledger)
    assert exact(used(ledger, "water"), 200, "ml")


def test_uncertain_execution_has_no_exact_dependent_value():
    """Evidence gap or uncertain execution -> no unsupported exact dependent value."""
    ledger = run(
        declare("A0", "ghee", grams(100), order=0), use("A1", "ghee", grams(30), order=1, status="unknown")
    )
    q = free(ledger, "ghee")
    assert isinstance(q, QInterval) and (q.low, q.high) == (D(70), D(100))
    gap = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1),
        act("G", mv("G.m", "ghee", "unknown", unknown()), order=2),
    )
    assert not isinstance(free(gap, "ghee"), QExact)
    assert not isinstance(used(gap, "ghee"), QExact)
    dependent = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1, status="disputed"),
        use("A2", "ghee", half_of_remaining("ghee", "A2"), order=2),
    )
    assert not isinstance(dependent.movement_amounts["A2.m"], QExact)


# --- section 7 extras --------------------------------------------------------------------


def test_addition_without_starting_total():
    ledger = run(use("A1", "ghee", grams(30), order=1))
    assert exact(used(ledger, "ghee"), 30)
    assert not isinstance(free(ledger, "ghee"), QExact)


def test_thoda_then_30_g_more_is_at_least_30():
    ledger = run(use("A1", "ghee", thoda(), order=1), use("A2", "ghee", grams(30), order=2))
    q = used(ledger, "ghee")
    assert isinstance(q, QLowerBound) and q.value == 30


def test_kg_and_g_combine_but_mass_and_volume_do_not():
    ok = run(declare("A0", "atta", grams(1, "kg"), order=0), use("A1", "atta", grams(200), order=1))
    assert exact(free(ok, "atta"), 800)
    bad = run(declare("A0", "ghee", grams(100), order=0), use("A1", "ghee", ml(30), order=1))
    assert "INCOMPATIBLE_UNITS" in codes(bad)
    assert not isinstance(free(bad, "ghee"), QExact)


def test_negative_stock_is_reported_not_clamped():
    ledger = run(declare("A0", "ghee", grams(20), order=0), use("A1", "ghee", grams(30), order=1))
    assert "NEGATIVE_STOCK" in {d.code for d in ledger.conflicts}
    assert display_quantity(free(ledger, "ghee")).startswith("-10 g")
    assert not any("refill" in s for s in ledger.applied_movement_ids)


def test_moving_existing_mixture_is_not_a_new_use():
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1),
        act("A2", mv("A2.m", "batter-1", "use", unknown()), order=2),
        entities=[__import__("engine_builders").entity("batter-1", "mixture")],
    )
    assert exact(free(ledger, "ghee"), 70)
    assert ledger.skipped_action_ids["A2.m"].startswith("moves existing material")


def test_shared_variable_keeps_total_exact():
    from andaaz.schemas import QInterval as QI

    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", QI(low=D(20), high=D(30), unit="g"), order=1),
    )
    q = free(ledger, "ghee")
    assert isinstance(q, QInterval) and (q.low, q.high) == (D(70), D(80))


def test_opening_conflict_without_correction():
    ledger = run(declare("A0", "ghee", grams(100), order=0), declare("A1", "ghee", grams(80), order=1))
    assert "OPENING_CONFLICT" in {d.code for d in ledger.conflicts}
    assert not isinstance(free(ledger, "ghee"), QExact)


def test_approximate_use_stays_approximate():
    ledger = run(declare("A0", "ghee", grams(100), order=0), use("A1", "ghee", about(30), order=1))
    q = free(ledger, "ghee")
    assert q.kind == "approximate" and q.value == 70


def test_order_cycle_terminates():
    ledger = run(
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1),
        use("A2", "ghee", grams(10), order=2),
        edges=[edge("A1", "A2", "before"), edge("A2", "A1", "before")],
    )
    assert "ORDER_CYCLE" in codes(ledger)
    assert exact(free(ledger, "ghee"), 60)


# --- section 30.3 balance example ----------------------------------------------------------


def _balance(remainder=None, gap=False, remainder_status="observed"):
    acts = [
        declare("A0", "ghee", grams(100), order=0),
        use("A1", "ghee", grams(30), order=1, uncertainty_ids=["U1"]),
        use("A2", "ghee", grams(30), order=2, uncertainty_ids=["U1"]),
        declare("M0", "milk", ml(500), order=0),
        use("M1", "milk", ml(250), order=3),
    ]
    if gap:
        acts.append(act("G", mv("G.m", "ghee", "unknown", unknown("camera cut")), order=4))
    if remainder is not None:
        acts.append(
            act("R", mv("R.m", "ghee", "remaining", grams(remainder)), order=5, status=remainder_status)
        )
    return graph(*acts, uncertainties=[uncertainty("U1", one_pour=["A1"], two_pours=["A1", "A2"])])


def test_balance_alternatives_are_local():
    ledger = replay_ledger(_balance())
    alts = alternatives_of(ledger, "ghee")
    assert exact(alts["U1:one_pour"].free, 70) and exact(alts["U1:one_pour"].used_total, 30)
    assert exact(alts["U1:two_pours"].free, 40) and exact(alts["U1:two_pours"].used_total, 60)
    assert exact(free(ledger, "milk"), 250, "ml")


def test_balance_complete_remainder_resolves_one_pour():
    ledger = replay_ledger(_balance(remainder=70))
    assert exact(free(ledger, "ghee"), 70)
    assert exact(used(ledger, "ghee"), 30)
    assert exact(after(ledger, "ghee", "A2").free, 70)  # history resolved too
    assert alternatives_of(ledger, "ghee") == {}
    assert "UNCERTAINTY_RESOLVED" in codes(ledger)
    assert exact(free(ledger, "milk"), 250, "ml")
    assert not ledger.conflicts


def test_balance_incomplete_remainder_keeps_history_open():
    ledger = replay_ledger(_balance(remainder=70, gap=True))
    assert exact(free(ledger, "ghee"), 70)  # reported remainder preserved
    assert not isinstance(used(ledger, "ghee"), QExact)  # historical count stays open
    assert "UNCERTAINTY_RESOLVED" not in codes(ledger)
    assert set(alternatives_of(ledger, "ghee")) == {"U1:one_pour", "U1:two_pours"}
    assert "REMAINDER_ADOPTED" in codes(ledger)
    assert exact(free(ledger, "milk"), 250, "ml")


def test_balance_conflicting_remainder_is_a_conflict():
    ledger = replay_ledger(_balance(remainder=60))
    assert "BALANCE_CONFLICT" in {d.code for d in ledger.conflicts}
    assert not isinstance(free(ledger, "ghee"), QExact)
    assert "ghee.free" in ledger.unresolved_fields
    assert not any(m.endswith("refill") for m in ledger.applied_movement_ids)
    assert exact(free(ledger, "milk"), 250, "ml")


def test_balance_correcting_upstream_fact_replays_cleanly():
    """Correct one upstream fact and repeat: no duplicated movements, milk unchanged, no stale links."""
    before = replay_ledger(_balance(remainder=70))
    g = _balance(remainder=70)
    corrected = g.model_copy(
        update={
            "actions": [*g.actions, declare("A0b", "ghee", grams(120), order=0)],
            "edges": [supersedes("A0b", "A0")],
        }
    )
    after_fix = replay_ledger(corrected)
    # 120 g start: one pour -> 90, two pours -> 60; a 70 g remainder now contradicts both.
    assert "BALANCE_CONFLICT" in {d.code for d in after_fix.conflicts}
    assert len(after_fix.applied_movement_ids) == len(set(after_fix.applied_movement_ids))
    milk_before = [s for s in before.states if s.batch_id == "milk"]
    milk_after = [s for s in after_fix.states if s.batch_id == "milk"]
    assert milk_before == milk_after
    assert exact(opening_state(after_fix, "ghee").free, 120)
    assert replay_ledger(corrected) == after_fix


def test_uncertain_remainder_report_is_not_a_check():
    ledger = replay_ledger(_balance(remainder=70, remainder_status="unknown"))
    assert "R.m" in ledger.skipped_action_ids
    assert set(alternatives_of(ledger, "ghee")) == {"U1:one_pour", "U1:two_pours"}
