"""Pass 2 reconciliation: IDs, execution status, movements, corrections, ordering."""

from __future__ import annotations

from andaaz.resolution import RGraph, build_graph, resolve_graph
from andaaz.schemas import (
    Association,
    Claim,
    ClaimSet,
    ExecutionStatus,
    ExprRemainder,
    ExprScale,
    ExprUnresolved,
    QRelative,
    QuantityRole,
    RecordingInput,
)

from .helpers import CannedClient, make_ctx, speech_recording

RID = "t-01"


def mk(cid: str, ev: str, text: str, **kw) -> Claim:
    data = {
        "id": f"{RID}:c:{cid}",
        "sources": [{"evidence_id": ev, "quote": text, "char_start": 0, "char_end": len(text)}],
        "original_text": text,
        "context": "current_batch",
        "kind": "action_mention",
        "modality": "reported_completed",
        "predicate": "add",
    }
    data.update(kw)
    return Claim.model_validate(data)


def hh(value, unit="spoonful", ev="S1"):
    return {"kind": "household_count", "value": value, "unit": unit, "sources": [ev]}


def exact(value, unit="g", ev="S1"):
    return {"kind": "exact", "value": value, "unit": unit, "sources": [ev]}


def ghee():
    return {"local_id": "e1", "kind": "ingredient_batch", "label": "ghee"}


def use(claim_id, batch="e1", role="use"):
    return {
        "batch_local_id": batch,
        "role": role,
        "amount": {"basis": "claim", "claim_id": f"{RID}:c:{claim_id}"},
    }


def occ(local_id, claims, status="reported_completed", movements=(), **kw):
    return {
        "local_id": local_id,
        "predicate": kw.pop("predicate", "add"),
        "claim_ids": [f"{RID}:c:{c}" for c in claims],
        "execution_status": status,
        "movements": list(movements),
        **kw,
    }


def build(rec: RecordingInput, claims: list[Claim], proposal: dict, associations=()):
    graph, diags = build_graph(
        rec, ClaimSet(claims=claims), list(associations), RGraph.model_validate(proposal)
    )
    return graph, [d.code for d in diags]


def actions_by_pred(graph):
    out = {}
    for a in graph.actions:
        out.setdefault(a.predicate, []).append(a)
    return out


# ---- references and IDs ---------------------------------------------------------------------


def test_unknown_references_are_rejected():
    rec = speech_recording("30 gram ghee daala")
    c = mk("S1:1", "S1", "30 gram ghee daala", quantity=exact(30))
    graph, codes = build(
        rec,
        [c],
        {
            "entities": [ghee()],
            "occurrences": [
                occ(
                    "o1",
                    ["S1:1", "S9:9"],
                    movements=[use("S1:1"), use("S1:1", batch="e7")],
                    observation_ids=["V404"],
                    before_local_ids=["o9"],
                ),
                occ("o2", ["S7:1"]),
            ],
        },
    )
    assert len(graph.actions) == 1 and len(graph.actions[0].movements) == 1
    assert graph.actions[0].claim_ids == [c.id]
    assert {
        "resolution.unknown_claim",
        "resolution.unknown_evidence",
        "resolution.unknown_entity",
        "resolution.unknown_occurrence",
        "resolution.unsupported_occurrence",
    } <= set(codes)


def test_ids_are_namespaced_and_independent_of_local_ids():
    rec = speech_recording("30 gram ghee daala")
    c = mk("S1:1", "S1", "30 gram ghee daala", quantity=exact(30))
    g1, _ = build(
        rec, [c], {"entities": [ghee()], "occurrences": [occ("o1", ["S1:1"], movements=[use("S1:1")])]}
    )
    p2 = {
        "entities": [{**ghee(), "local_id": "zz"}],
        "occurrences": [occ("q", ["S1:1"], movements=[use("S1:1", batch="zz")])],
    }
    g2, _ = build(rec, [c], p2)
    assert g1 == g2
    assert g1.actions[0].id == "t-01:act:S1:add" and g1.entities[0].id == "t-01:ghee-1"
    assert g1.actions[0].movements[0].id == "t-01:act:S1:add:m1"


# ---- execution status -----------------------------------------------------------------------


def test_intention_never_becomes_execution():
    rec = speech_recording("Ab 30 gram ghee daalenge")
    c = mk("S1:1", "S1", "Ab 30 gram ghee daalenge", modality="announced", quantity=exact(30))
    graph, codes = build(
        rec,
        [c],
        {"entities": [ghee()], "occurrences": [occ("o1", ["S1:1"], "reported_completed", [use("S1:1")])]},
    )
    assert graph.actions[0].execution_status == ExecutionStatus.planned
    assert "resolution.execution_status_adjusted" in codes


def test_observed_requires_a_verified_association():
    rec = RecordingInput.model_validate(
        {
            "recording_id": RID,
            "evidence": [
                {
                    "kind": "speech",
                    "id": "S1",
                    "start_ms": 0,
                    "end_ms": 2000,
                    "text": "do chamach ghee daala",
                },
                {
                    "kind": "observation",
                    "id": "V1",
                    "start_ms": 2100,
                    "end_ms": 4000,
                    "action_hint": "transfer",
                    "count": 2,
                    "count_unit": "spoonful",
                },
            ],
        }
    )
    c = mk("S1:1", "S1", "do chamach ghee daala", quantity=hh(2))
    proposal = {
        "entities": [ghee()],
        "occurrences": [occ("o1", ["S1:1"], "observed", [use("S1:1")], observation_ids=["V1"])],
    }
    g1, _ = build(rec, [c], proposal)
    assert g1.actions[0].execution_status == ExecutionStatus.reported_completed
    assoc = Association(
        association_id="as1",
        claim_ids=[c.id],
        observation_ids=["V1"],
        relation="demonstrates_transfer",
        status="supported",
    )
    g2, _ = build(rec, [c], proposal, [assoc])
    a = g2.actions[0]
    assert a.execution_status == ExecutionStatus.observed and a.association_ids == ["as1"]
    assert a.event_bounds_ms == (2100, 4000)  # event time from the observation, not the speech
    assert set(a.movements[0].amount.sources) == {"S1", "V1"}  # agreeing count adds support


def test_denial_plus_report_is_disputed():
    rec = speech_recording("namak daala", "nahi, namak nahi daala")
    a = mk("S1:1", "S1", "namak daala")
    b = mk("S2:1", "S2", "namak nahi daala", modality="negated")
    graph, _ = build(rec, [a, b], {"occurrences": [occ("o1", ["S1:1", "S2:1"], "reported_completed")]})
    assert graph.actions[0].execution_status == ExecutionStatus.disputed


def test_summary_and_negated_actions_move_no_stock():
    rec = speech_recording("30 gram ghee daala", "sab daal diya", "ghee nahi daala")
    c1 = mk("S1:1", "S1", "30 gram ghee daala", quantity=exact(30))
    c2 = mk("S2:1", "S2", "sab daal diya", kind="summary")
    c3 = mk("S3:1", "S3", "ghee nahi daala", modality="negated", quantity=exact(30, ev="S3"))
    graph, codes = build(
        rec,
        [c1, c2, c3],
        {
            "entities": [ghee()],
            "occurrences": [
                occ("o1", ["S1:1"], movements=[use("S1:1")]),
                occ("o2", ["S2:1"], is_summary=True, child_local_ids=["o1"], movements=[use("S1:1")]),
                occ("o3", ["S3:1"], "negated", [use("S3:1")]),
            ],
        },
    )
    p = actions_by_pred(graph)["add"]
    assert [len(a.movements) for a in p] == [1, 0, 0]
    assert p[1].is_summary and p[1].child_ids == [p[0].id] and p[0].group_id == p[1].id
    assert {"resolution.summary_movement_dropped", "resolution.negated_movement_dropped"} <= set(codes)


def test_habitual_claims_create_no_occurrence_or_stock():
    rec = speech_recording("Main hamesha 150 gram ghee leti hoon", "Aaj 100 gram liya")
    hab = mk(
        "S1:1",
        "S1",
        "Main hamesha 150 gram ghee leti hoon",
        context="habitual",
        kind="inventory",
        quantity=exact(150),
        quantity_role="habit",
        predicate="take",
    )
    today = mk(
        "S2:1",
        "S2",
        "Aaj 100 gram liya",
        kind="inventory",
        quantity=exact(100, ev="S2"),
        quantity_role="declared_total",
        predicate="take",
    )
    graph, codes = build(
        rec,
        [hab, today],
        {
            "entities": [ghee()],
            "occurrences": [
                occ("o1", ["S1:1"], movements=[use("S1:1", role="starting_stock")], predicate="take"),
                occ(
                    "o2",
                    ["S2:1"],
                    movements=[use("S2:1", role="starting_stock"), use("S1:1", role="refill")],
                    predicate="take",
                ),
            ],
        },
    )
    assert len(graph.actions) == 1
    mv = graph.actions[0].movements
    assert len(mv) == 1 and mv[0].amount.value == 100
    assert {"resolution.non_current_context", "resolution.amount_claim_not_linked"} <= set(codes)


# ---- stock, relative amounts, corrections -------------------------------------------------


def test_late_disclosure_orders_stock_first_and_binds_remainder():
    rec = speech_recording("30 gram ghee daala", "Maine total sau gram ghee liya tha", "Baaki aakhir mein")
    c1 = mk("S1:1", "S1", "30 gram ghee daala", quantity=exact(30))
    c2 = mk(
        "S2:1",
        "S2",
        "Maine total sau gram ghee liya tha",
        kind="inventory",
        quantity=exact(100, ev="S2"),
        quantity_role="declared_total",
        predicate="take",
    )
    c3 = mk(
        "S3:1",
        "S3",
        "Baaki aakhir mein",
        modality="intended",
        quantity={
            "kind": "relative",
            "expr": {"op": "unresolved", "note": "remainder: ghee"},
            "sources": ["S3"],
        },
    )
    graph, _ = build(
        rec,
        [c1, c2, c3],
        {
            "entities": [ghee()],
            "occurrences": [
                occ("o1", ["S1:1"], movements=[use("S1:1")]),
                occ("o2", ["S2:1"], movements=[use("S2:1", role="starting_stock")], predicate="take"),
                occ("o3", ["S3:1"], "planned", [use("S3:1")]),
            ],
        },
    )
    p = actions_by_pred(graph)
    take, (first, rest) = p["take"][0], p["add"]
    assert set(take.before_ids) == {first.id, rest.id}
    assert rest.execution_status == ExecutionStatus.planned
    expr = rest.movements[0].amount.expr
    assert (
        isinstance(expr, ExprRemainder) and expr.batch_ref == "t-01:ghee-1" and expr.before_action == rest.id
    )


def test_fraction_binds_to_batch_reference():
    rec = speech_recording("Aadha ghee abhi daalo")
    c = mk(
        "S1:1",
        "S1",
        "Aadha ghee abhi daalo",
        modality="announced",
        quantity={
            "kind": "relative",
            "sources": ["S1"],
            "expr": {
                "op": "scale",
                "factor": 0.5,
                "operand": {"op": "unresolved", "note": "reference: ghee"},
            },
        },
    )
    graph, _ = build(
        rec,
        [c],
        {
            "entities": [ghee()],
            "occurrences": [
                occ(
                    "o1",
                    ["S1:1"],
                    "planned",
                    [
                        {
                            "batch_local_id": "e1",
                            "role": "use",
                            "amount": {
                                "basis": "claim",
                                "claim_id": c.id,
                                "reference_version": "before_action",
                            },
                        }
                    ],
                )
            ],
        },
    )
    expr = graph.actions[0].movements[0].amount.expr
    assert isinstance(expr, ExprScale) and expr.operand.batch_ref == "t-01:ghee-1"
    assert expr.operand.version == "before_action" and expr.operand.action_ref == graph.actions[0].id


def test_repeated_declaration_merges_but_conflicting_one_is_flagged():
    rec = speech_recording("100 gram ghee liya", "haan 100 gram ghee liya tha", "nahi 80 gram liya")
    a = mk("S1:1", "S1", "100 gram ghee liya", kind="inventory", quantity=exact(100), predicate="take")
    b = mk(
        "S2:1",
        "S2",
        "100 gram ghee liya tha",
        kind="inventory",
        quantity=exact(100, ev="S2"),
        predicate="take",
    )
    graph, codes = build(
        rec,
        [a, b],
        {
            "entities": [ghee()],
            "occurrences": [
                occ("o1", ["S1:1"], movements=[use("S1:1", role="starting_stock")], predicate="take"),
                occ("o2", ["S2:1"], movements=[use("S2:1", role="starting_stock")], predicate="take"),
            ],
        },
    )
    stock = [m for x in graph.actions for m in x.movements if m.role == QuantityRole.starting_stock]
    assert len(stock) == 1 and stock[0].claim_ids == [a.id, b.id]
    assert "resolution.repeated_declaration_merged" in codes
    c = mk("S3:1", "S3", "80 gram liya", kind="inventory", quantity=exact(80, ev="S3"), predicate="take")
    _, codes = build(
        rec,
        [a, c],
        {
            "entities": [ghee()],
            "occurrences": [
                occ("o1", ["S1:1"], movements=[use("S1:1", role="starting_stock")], predicate="take"),
                occ("o2", ["S3:1"], movements=[use("S3:1", role="starting_stock")], predicate="take"),
            ],
        },
    )
    assert "resolution.conflicting_stock_declarations" in codes


def test_correction_chain_is_followed_and_competition_flagged():
    rec = speech_recording("do chamach ghee daala", "do nahi teen", "teen nahi chaar")
    c1 = mk("S1:1", "S1", "do chamach ghee daala", quantity=hh(2))
    c2 = mk(
        "S2:1", "S2", "do nahi teen", kind="correction", quantity=hh(3, ev="S2"), corrects=f"{RID}:c:S1:1"
    )
    c3 = mk("S3:1", "S3", "teen nahi chaar", kind="correction", quantity=hh(4, ev="S3"))
    proposal = {
        "entities": [ghee()],
        "occurrences": [occ("o1", ["S1:1", "S2:1", "S3:1"], movements=[use("S1:1")])],
        "corrections": [{"claim_id": c3.id, "supersedes_claim_id": c2.id}],
    }
    graph, codes = build(rec, [c1, c2, c3], proposal)
    assert graph.actions[0].movements[0].amount.value == 4
    assert not [e for e in graph.edges if e.type == "supersedes"]  # all claims sit in one occurrence
    # two corrections of the same claim without precedence -> no exact amount
    c3b = mk("S3:1", "S3", "teen nahi chaar", kind="correction", quantity=hh(4, ev="S3"))
    proposal["corrections"] = [{"claim_id": c3b.id, "supersedes_claim_id": c1.id}]
    graph, codes = build(rec, [c1, c2, c3b], proposal)
    assert graph.actions[0].movements[0].amount.kind == "unknown"
    assert "resolution.competing_corrections" in codes


def test_order_cycles_are_broken():
    rec = speech_recording("ghee daala", "gajar daali")
    a, b = mk("S1:1", "S1", "ghee daala"), mk("S2:1", "S2", "gajar daali")
    graph, codes = build(
        rec,
        [a, b],
        {
            "occurrences": [
                occ("o1", ["S1:1"], before_local_ids=["o2"]),
                occ("o2", ["S2:1"], before_local_ids=["o1"]),
            ]
        },
    )
    assert sum(len(x.before_ids) for x in graph.actions) == 1
    # the backwards edge goes: the timeline guard removes it before cycle breaking would
    assert {"resolution.order_cycle", "resolution.order_dropped"} & set(codes)


def test_failed_resolution_call_falls_back_to_one_occurrence_per_action_claim(tmp_path):
    from andaaz.model import ModelError

    rec = speech_recording("ghee daala")
    client = CannedClient({"resolution": [ModelError("timeout")]})
    arg = {"role": "ingredient", "text": "ghee", "normalized": "ghee"}
    claim = mk("S1:1", "S1", "ghee daala", arguments=[arg])
    art = resolve_graph(make_ctx(tmp_path, client, RID), rec, ClaimSet(claims=[claim]), [])
    codes = [d.code for d in art.diagnostics]
    assert codes[:2] == ["resolution.failed", "resolution.fallback_graph"]
    [act] = art.payload.actions
    assert act.claim_ids == [f"{RID}:c:S1:1"] and act.execution_status.value == "reported_completed"
    assert [e.label for e in art.payload.entities] == ["ghee"]


def test_pass1_placeholder_survives_when_no_batch_is_given():
    rec = speech_recording("Baaki aakhir mein")
    c = mk(
        "S1:1",
        "S1",
        "Baaki aakhir mein",
        modality="intended",
        quantity={"kind": "relative", "expr": {"op": "unresolved", "note": "other: ?"}, "sources": ["S1"]},
    )
    graph, _ = build(
        rec, [c], {"entities": [ghee()], "occurrences": [occ("o1", ["S1:1"], "planned", [use("S1:1")])]}
    )
    q = graph.actions[0].movements[0].amount
    assert isinstance(q, QRelative) and isinstance(q.expr, ExprUnresolved)
