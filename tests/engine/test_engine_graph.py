"""Ordering, cycle detection, supersession and summary helpers."""

from __future__ import annotations

from engine_builders import act, edge, graph, supersedes

from andaaz.graph import (
    find_cycles,
    precedence_cycles,
    resolve_supersession,
    same_occurrence_groups,
    structural_diagnostics,
    summary_children,
    topological_order,
)


def test_topological_order_is_stable_by_display_order():
    g = graph(act("C", order=3), act("A", order=1), act("B", order=2), act("Z"))
    assert topological_order(g)[0] == ["A", "B", "C", "Z"]


def test_precedence_edges_override_display_order():
    g = graph(
        act("A", order=1),
        act("B", order=2, before_ids=["A"]),
        act("C", order=3),
        edges=[edge("A", "C", "depends_on")],
    )  # A depends on C -> C before A
    order, diags = topological_order(g)
    assert order.index("B") < order.index("A")
    assert order.index("C") < order.index("A")
    assert not diags


def test_symmetric_identity_links_are_not_ordering():
    g = graph(
        act("A", order=1),
        act("B", order=2),
        edges=[
            edge("A", "B", "same_occurrence"),
            edge("B", "A", "same_occurrence"),
            edge("A", "B", "during"),
        ],
    )
    assert precedence_cycles(g) == []
    assert same_occurrence_groups(g) == [["A", "B"]]


def test_precedence_cycle_is_reported_and_terminates():
    g = graph(
        act("A", order=1),
        act("B", order=2),
        act("C", order=3),
        edges=[edge("A", "B", "before"), edge("B", "C", "before"), edge("C", "A", "before")],
    )
    order, diags = topological_order(g)
    assert sorted(order) == ["A", "B", "C"]
    assert [d.code for d in diags] == ["ORDER_CYCLE"]
    assert topological_order(g)[0] == order


def test_precedence_and_correction_cycles_checked_separately():
    # A supersedes B and B is before A: not a precedence cycle, not a correction cycle.
    g = graph(act("A", order=2), act("B", order=1), edges=[supersedes("A", "B"), edge("B", "A", "before")])
    codes = {d.code for d in structural_diagnostics(g)}
    assert "ORDER_CYCLE" not in codes and "CORRECTION_CYCLE" not in codes


def test_supersession_chain_and_effective_value():
    g = graph(act("A"), act("B"), act("C"), edges=[supersedes("B", "A"), supersedes("C", "B")])
    sup = resolve_supersession(g)
    assert sup.retired == {"A", "B"} and not sup.disputed
    assert sup.effective("A") == ["C"]
    assert sup.effective("C") == ["C"]


def test_competing_cycle_and_missing_corrections():
    g = graph(act("A"), act("B"), act("C"), edges=[supersedes("B", "A"), supersedes("C", "A")])
    sup = resolve_supersession(g)
    assert [d.code for d in sup.diagnostics] == ["CORRECTION_CONFLICT"]
    assert sup.disputed == {"B", "C"} and "A" in sup.retired
    assert sup.effective("A") == ["B", "C"]
    cyc = resolve_supersession(graph(act("A"), act("B"), edges=[supersedes("A", "B"), supersedes("B", "A")]))
    assert [d.code for d in cyc.diagnostics] == ["CORRECTION_CYCLE"]
    assert cyc.effective("A") == []
    miss = resolve_supersession(graph(act("A"), edges=[supersedes("A", "GONE")]))
    assert [d.code for d in miss.diagnostics] == ["CORRECTION_MISSING_TARGET"]
    assert miss.is_active("A")


def test_corrections_superseded_by_a_later_one_are_not_competing():
    g = graph(
        act("A"), act("B"), act("C"), edges=[supersedes("B", "A"), supersedes("C", "A"), supersedes("C", "B")]
    )
    sup = resolve_supersession(g)
    assert not sup.diagnostics and sup.effective("A") == ["C"]


def test_predecessor_ids_retire_merged_actions():
    g = graph(act("A"), act("B"), act("AB", predecessor_ids=["A", "B"]))
    sup = resolve_supersession(g)
    assert sup.retired == {"A", "B"} and sup.is_active("AB")


def test_summary_children_from_all_encodings():
    g = graph(
        act("S", is_summary=True, child_ids=["K1"]),
        act("K1"),
        act("K2", group_id="S"),
        act("K3"),
        edges=[edge("K3", "S", "part_of")],
    )
    assert summary_children(g) == {"S": ["K1", "K2", "K3"]}


def test_find_cycles_self_loop():
    assert find_cycles(["A", "B"], [("A", "A"), ("A", "B")]) == [["A"]]


def test_duplicate_action_ids_are_diagnosed():
    a = act("A", predicate="add")
    clash = act("A", predicate="stir")
    codes = [d.code for d in structural_diagnostics(graph(a, clash))]
    assert "DUPLICATE_ID" in codes
