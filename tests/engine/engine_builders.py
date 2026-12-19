"""Small builders so engine tests read like the plan's examples."""

from __future__ import annotations

from decimal import Decimal

from andaaz.replay import final_state, replay_ledger, state_after
from andaaz.schemas import (
    Action,
    ActionGraph,
    Edge,
    EdgeType,
    Entity,
    EntityKind,
    ExecutionStatus,
    ExprRef,
    ExprRemainder,
    ExprScale,
    LedgerResult,
    Movement,
    QApprox,
    QExact,
    QHouseholdCount,
    QQualitative,
    QRelative,
    QuantityRole,
    QUnknown,
    UncertaintyRecord,
)


def D(x) -> Decimal:  # noqa: N802
    return Decimal(str(x))


def grams(v, unit="g", sources=()) -> QExact:
    return QExact(value=D(v), unit=unit, sources=list(sources))


def ml(v) -> QExact:
    return QExact(value=D(v), unit="ml")


def about(v, unit="g") -> QApprox:
    return QApprox(value=D(v), unit=unit)


def spoons(n, tool: str | None = "spoon-1") -> QHouseholdCount:
    return QHouseholdCount(value=D(n), unit="spoonful", tool_ref=tool)


def thoda(phrase="thoda") -> QQualitative:
    return QQualitative(phrase=phrase)


def unknown(reason="not seen") -> QUnknown:
    return QUnknown(reason=reason)


def half_of_original(batch: str) -> QRelative:
    return QRelative(expr=ExprScale(factor=D("0.5"), operand=ExprRef(batch_ref=batch, version="original")))


def half_of_remaining(batch: str, before: str) -> QRelative:
    return QRelative(
        expr=ExprScale(factor=D("0.5"), operand=ExprRemainder(batch_ref=batch, before_action=before))
    )


def rest_of(batch: str, before: str | None = None) -> QRelative:
    return QRelative(expr=ExprRemainder(batch_ref=batch, before_action=before))


_ROLE = {r.value: r for r in QuantityRole}


def mv(mid: str, batch: str, role: str, amount, portion: str = "free", **kw) -> Movement:
    return Movement(id=mid, batch_ref=batch, role=_ROLE[role], amount=amount, portion=portion, **kw)


def act(
    aid: str, *movements: Movement, status: str = "reported_completed", order: int | None = None, **kw
) -> Action:
    return Action(
        id=aid,
        predicate=kw.pop("predicate", "add"),
        execution_status=ExecutionStatus(status),
        movements=list(movements),
        display_order=order,
        **kw,
    )


def declare(aid: str, batch: str, amount, order: int | None = None, role="declared_total", **kw) -> Action:
    return act(aid, mv(f"{aid}.m", batch, role, amount), order=order, predicate="declare", **kw)


def use(
    aid: str, batch: str, amount, order: int | None = None, status="reported_completed", portion="free", **kw
) -> Action:
    return act(aid, mv(f"{aid}.m", batch, "use", amount, portion=portion), status=status, order=order, **kw)


def entity(eid: str, kind: str = "ingredient_batch") -> Entity:
    return Entity(id=eid, kind=EntityKind(kind), label=eid)


def edge(src: str, dst: str, kind: str, sources=()) -> Edge:
    return Edge(src=src, dst=dst, type=EdgeType(kind), sources=list(sources))


def supersedes(new: str, old: str) -> Edge:
    return edge(new, old, "supersedes")


def uncertainty(uid: str, **alts: list[str]) -> UncertaintyRecord:
    return UncertaintyRecord(
        id=uid,
        description=f"{uid} alternatives",
        alternatives=[{"id": k, "active": v} for k, v in alts.items()],
    )


def graph(*actions: Action, entities=(), edges=(), uncertainties=(), **kw) -> ActionGraph:
    ents = list(entities)
    known = {e.id for e in ents}
    for a in actions:
        for m in a.movements:
            if m.batch_ref not in known:
                ents.append(entity(m.batch_ref))
                known.add(m.batch_ref)
    return ActionGraph(
        recording_id="test-rec",
        entities=ents,
        actions=list(actions),
        edges=list(edges),
        uncertainties=list(uncertainties),
        **kw,
    )


def run(*actions: Action, **kw) -> LedgerResult:
    return replay_ledger(graph(*actions, **kw))


def free(ledger: LedgerResult, batch: str, alt: str | None = None):
    st = final_state(ledger, batch, alt)
    assert st is not None, f"no state for {batch}"
    return st.free


def used(ledger: LedgerResult, batch: str, alt: str | None = None):
    st = final_state(ledger, batch, alt)
    assert st is not None
    return st.used_total


def reserved(ledger: LedgerResult, batch: str, alt: str | None = None):
    st = final_state(ledger, batch, alt)
    assert st is not None
    return st.reserved


def exact(q, value, unit="g") -> bool:
    return isinstance(q, QExact) and q.value == D(value) and q.unit == unit


def after(ledger: LedgerResult, batch: str, action: str, alt: str | None = None):
    st = state_after(ledger, batch, action, alt)
    assert st is not None, f"no state for {batch} after {action}"
    return st


def codes(ledger: LedgerResult) -> set[str]:
    return {d.code for d in ledger.diagnostics} | {d.code for d in ledger.conflicts}
