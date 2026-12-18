"""Deterministic ledger replay over a validated ``ActionGraph`` (plan sections 7, 23.3, 27.5, 30.3).

``replay_ledger(graph)`` is pure: no I/O, no models, no mutation of its input. Replaying the same
graph twice yields an identical ``LedgerResult``.

How a graph encodes stock (contract for the understanding engine)
================================================================

Batches
    Every ingredient batch is an ``Entity(kind="ingredient_batch")``. A ``Movement.batch_ref``
    names the batch it changes. Movements whose ``batch_ref`` is a ``mixture``, ``container``,
    ``tool`` or ``material_version`` entity are *moves of existing material*: they never debit an
    ingredient (returning cooked chicken to the pan, pouring batter into a tin). Use role
    ``other`` for them. A ``batch_ref`` with no entity is treated as an ingredient batch.

Only physical occurrences change stock
    An ``Action`` is one physical occurrence. Mentions, replays and observations attach to it via
    ``claim_ids``/``evidence_ids``; they never add movements. Two mentions of one pour are ONE
    action with both claim IDs (or two actions linked by an ``Edge(type="same_occurrence")``, in
    which case only the first in replay order is applied).

Execution status decides whether movements apply
    ``observed`` / ``reported_completed``: applied.
    ``unknown`` / ``disputed``: applied as a *possible* change, bounded by the amount (0..X), so
    nothing downstream can look exact.
    ``planned`` / ``optional`` / ``conditional`` / ``negated``: never move stock (kept in
    ``skipped_action_ids``). A habitual statement uses role ``habit`` (never applied).

Movement roles (``Movement.role``) and ``Movement.portion`` (``"free"`` default, or ``"reserved"``)
    ``starting_stock`` / ``declared_total``: the batch's ORIGINAL stock, wherever it is disclosed in
        the recording (a late "maine total sau gram liya tha" describes the start). Equal repeated
        declarations count once; differing ones without a ``supersedes`` edge -> OPENING_CONFLICT.
        No declaration: the opening is an unknown symbol, so balances stay non-exact while uses
        stay exact.
    ``use``: removes ``amount`` from ``portion`` (free by default) and adds it to ``used_total``.
    ``reserve``: moves ``amount`` from free to reserved (20 g of 100 g -> 80 free, 20 reserved).
    ``use`` with ``portion="reserved"``: consumes the reserved portion; free is not touched again.
    ``release``: moves ``amount`` from reserved back to free.
    ``refill``: adds ``amount`` to free (or reserved) once.
    ``remaining``: a reported/observed remainder of ``portion``; a CHECK, not a change (see below).
    ``total_used``: a reported total used; a check against ``used_total``.
    ``unknown``: an unaccounted change (evidence gap): could hide uses or refills.
    ``habit`` / ``other``: no ledger effect.
    Amounts may be relative (``QRelative``): ``ExprRef(version="original")`` is the opening stock,
    ``ExprRemainder(before_action=A)`` / ``ExprRef(version="before_action", action_ref=A)`` the free
    stock just before A. Household counts (spoonful, katori, tsp/tbsp) stay symbolic unless
    ``verified_capacity`` is set; set ``tool_ref`` so counts of the same utensil combine.

Summaries
    A summary action (``is_summary=True``) with children (``child_ids``, a child's ``group_id``, or
    ``Edge(part_of, src=child, dst=summary)``) contributes no movement for any batch its children
    already move. Its movement applies only when no child moves that batch.

Corrections
    ``Edge(type="supersedes", src=NEW, dst=OLD)`` (or ``NEW.predecessor_ids=[OLD]``) between action
    IDs or movement IDs. Valid chains are followed to their head; the head applies, everything
    older is retired. Cycles -> CORRECTION_CYCLE, competing heads -> CORRECTION_CONFLICT,
    missing ends -> CORRECTION_MISSING_TARGET. Disputed corrections apply an *unknown* effect of
    the same role, so the balance never looks exact. Insertion order never decides.

Local alternatives (one pour vs two)
    One ``UncertaintyRecord`` per ambiguity. Each alternative is a dict::

        {"id": "one_pour",  "active": ["A1"]}
        {"id": "two_pours", "active": ["A1", "A2"]}
        {"id": "less",      "amounts": {"M1": {"kind": "exact", "value": 20, "unit": "g"}}}

    The universe of the record is every ID named in any ``active`` list plus every movement in
    ``amounts``. An action (or movement) in the universe applies only under alternatives whose
    ``active`` list names it. ``amounts`` overrides a movement's quantity under that alternative.
    An alternative that omits ``active`` leaves every member of the universe active.
    Batches touched by the universe get one state per alternative (``BatchState.alternative_id``
    such as ``"U1:one_pour"``, several joined by ``/``) plus a combined state with
    ``alternative_id=None`` that is exact only if every alternative agrees. Other batches are
    untouched (milk stays exact).
    An action that lists an uncertainty in ``uncertainty_ids`` whose alternatives carry no
    ``active``/``amounts`` keys is applied as a *possible* change.

Remainder checks
    A ``remaining`` (or ``total_used``) movement in an executed action is compared with every
    alternative. An exact report that excludes an alternative whose computed value is exact
    refutes it; if that leaves one alternative, the uncertainty is resolved (UNCERTAINTY_RESOLVED)
    and the replay is rebuilt. If computed values are open (an evidence gap, an approximate or
    symbolic amount), the reported remainder is adopted from that point on while the history before
    it stays open. If every alternative is refuted: BALANCE_CONFLICT, nothing is changed, no refill
    is invented.

Order
    Topological over ``before``/``depends_on`` edges and ``before_ids``, ties by ``display_order``,
    event start, ID (``andaaz.graph.topological_order``).

Output
    ``states``: version 0 is the opening; each action touching a batch adds one version.
    ``movement_amounts``: evaluated amount per applied movement. ``conflicts`` holds
    balance/opening/correction/negative-stock problems; ``diagnostics`` holds the rest.
    ``skipped_action_ids`` maps action IDs (or movement IDs for single movements) to a reason.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import ValidationError

from andaaz.graph import (
    EXECUTED,
    NOT_EXECUTED,
    UNCERTAIN,
    GraphIndex,
    diag,
    resolve_supersession,
    same_occurrence_groups,
    summary_children,
    topological_order,
)
from andaaz.quantities import (
    Amount,
    MissingReference,
    QuantityError,
    Var,
    add,
    evaluate_amount,
    hull,
    parse_quantity,
    quantity_to_expr,
    sub,
    to_amount,
    to_quantity,
    var_amount,
)
from andaaz.schemas import (
    Action,
    ActionGraph,
    BatchState,
    Diagnostic,
    EntityKind,
    ExprUnresolved,
    LedgerResult,
    Movement,
    QRelative,
    Quantity,
    QuantityRole,
    QUnknown,
    Severity,
)

MAX_COMBOS = 64
OPENING_ROLES = {QuantityRole.starting_stock, QuantityRole.declared_total}
CHECK_ROLES = {QuantityRole.remaining, QuantityRole.total_used}
NON_LEDGER_KINDS = {EntityKind.mixture, EntityKind.container, EntityKind.tool, EntityKind.material_version}
CONFLICT_CODES = {
    "BALANCE_CONFLICT",
    "OPENING_CONFLICT",
    "CORRECTION_CONFLICT",
    "CORRECTION_CYCLE",
    "NEGATIVE_STOCK",
    "IMPOSSIBLE_TRANSFER",
}

Combo = tuple[tuple[str, str], ...]


def combo_label(c: Combo) -> str | None:
    return "/".join(f"{u}:{a}" for u, a in c) or None


@dataclass
class _Alt:
    id: str
    active: set[str] | None
    amounts: dict[str, Quantity]


@dataclass
class _Unc:
    id: str
    alts: list[_Alt]
    universe: set[str]
    structured: bool
    active_universe: set[str] = field(default_factory=set)


@dataclass
class _Snap:
    pos: int
    action_id: str
    free: Amount
    reserved: Amount
    used: Amount


@dataclass
class _Track:
    free: Amount
    reserved: Amount
    used: Amount
    snaps: list[_Snap] = field(default_factory=list)

    def copy(self) -> _Track:
        return _Track(self.free, self.reserved, self.used, list(self.snaps))

    def get(self, portion: str) -> Amount:
        if portion == "free":
            return self.free
        if portion == "reserved":
            return self.reserved
        if portion == "used":
            return self.used
        return add(self.free, self.reserved)


@dataclass
class _Batch:
    id: str
    opening: Amount
    opening_note: str
    zero: Amount
    combos: dict[Combo, _Track]
    version: int = 0


class _Lookup:
    """StateLookup bound to one batch alternative at one position in replay order."""

    def __init__(self, rp: _Replay, batch: str, combo: Combo, pos: int):
        self.rp, self.batch, self.combo, self.pos = rp, batch, combo, pos

    def _tracks(self, batch_ref: str) -> list[tuple[_Batch, _Track]]:
        b = self.rp.batches.get(batch_ref)
        if b is None:
            raise MissingReference(f"unknown batch {batch_ref!r}")
        if batch_ref == self.batch:
            return [(b, b.combos[self.combo])]
        mine = dict(self.combo)
        out = [(b, t) for c, t in b.combos.items() if all(mine.get(u, a) == a for u, a in c)]
        return out or [(b, t) for t in b.combos.values()]

    def lookup(self, batch_ref: str, version: str, action_ref: str | None, portion: str) -> Amount:
        vals = [self._one(b, t, version, action_ref, portion) for b, t in self._tracks(batch_ref)]
        if all(v.signature() == vals[0].signature() for v in vals[1:]):
            return vals[0]
        return hull(
            vals,
            key=f"ref:{batch_ref}:{version}:{action_ref}:{portion}",
            label=f"{batch_ref} ({version}) depends on unresolved alternatives",
        )

    def _one(self, b: _Batch, t: _Track, version: str, action_ref: str | None, portion: str) -> Amount:
        if version == "original":
            return b.zero if portion == "reserved" else b.opening
        if version == "current":
            return t.get(portion)
        assert action_ref is not None
        if action_ref not in self.rp.pos:
            raise MissingReference(f"reference to unknown action {action_ref!r}")
        k = self.rp.pos[action_ref]
        if version == "after_action" and k >= self.pos:
            raise MissingReference(f"reference to the state after later action {action_ref!r}")
        if version == "before_action" and k > self.pos:
            raise MissingReference(f"reference to the state before later action {action_ref!r}")
        limit = k if version == "before_action" else k + 1
        prior = [s for s in t.snaps if s.pos < limit]
        if not prior:
            return b.zero if portion == "reserved" else b.opening
        s = prior[-1]
        return {"free": s.free, "reserved": s.reserved, "used": s.used}.get(portion) or add(
            s.free, s.reserved
        )


class _Replay:
    def __init__(self, graph: ActionGraph, pruned: dict[str, set[str]]):
        self.graph = graph
        self.pruned = pruned
        self.idx = GraphIndex.build(graph)
        self.diags: list[Diagnostic] = list(self.idx.diagnostics)
        self.skipped: dict[str, str] = {}
        self.applied: list[str] = []
        self.movement_amounts: dict[str, dict[Combo, Amount]] = {}
        self.states: list[BatchState] = []
        self.unresolved: set[str] = set()
        self.refuted: dict[str, set[str]] = {}
        self.batches: dict[str, _Batch] = {}
        order, order_diags = topological_order(graph)
        self.diags.extend(order_diags)
        self.order = [a for a in order if a in self.idx.actions]
        self.pos = {a: i for i, a in enumerate(self.order)}
        self.sup = resolve_supersession(graph, self.idx.known_ids())
        self.diags.extend(self.sup.diagnostics)
        self.uncs = self._parse_uncertainties()

    # -- setup ---------------------------------------------------------------

    def _parse_uncertainties(self) -> dict[str, _Unc]:
        out: dict[str, _Unc] = {}
        known = set(self.idx.actions) | set(self.idx.movements)
        for uid, rec in sorted(self.idx.uncertainties.items()):
            alts: list[_Alt] = []
            structured = False
            for i, raw in enumerate(rec.alternatives):
                aid = str(raw.get("id") or f"alt{i + 1}")
                active = raw.get("active")
                amounts: dict[str, Quantity] = {}
                if active is not None:
                    structured = True
                    active = {str(x) for x in active}
                for mid, q in (raw.get("amounts") or {}).items():
                    structured = True
                    try:
                        amounts[str(mid)] = parse_quantity(q)
                    except ValidationError:
                        self.diags.append(
                            diag("NUMBER_INVALID", f"{uid}/{aid}: invalid amount for {mid}", [uid, str(mid)])
                        )
                alts.append(_Alt(aid, active, amounts))
            universe: set[str] = set()
            for a in alts:
                universe |= a.active or set()
                universe |= set(a.amounts)
            dangling = sorted(universe - known)
            if dangling:
                self.diags.append(
                    diag(
                        "DANGLING_REF",
                        f"uncertainty {uid} names unknown ids",
                        [uid, *dangling],
                        Severity.warning,
                    )
                )
            active_universe = set().union(*((a.active or set()) for a in alts)) if alts else set()
            if uid in self.pruned:  # the universe stays that of the full record
                alts = [a for a in alts if a.id in self.pruned[uid]]
            out[uid] = _Unc(uid, alts, universe & known, structured, active_universe & known)
        for a in self.idx.actions.values():
            for uid in a.uncertainty_ids:
                if uid not in out:
                    self.diags.append(
                        diag(
                            "DANGLING_REF",
                            f"action {a.id} names unknown uncertainty {uid}",
                            [a.id, uid],
                            Severity.warning,
                        )
                    )
        return out

    def _is_ledger_batch(self, batch_ref: str) -> bool:
        ent = self.idx.entities.get(batch_ref)
        return ent is None or ent.kind not in NON_LEDGER_KINDS

    # -- opening balances ------------------------------------------------------

    def _active_status(self, action: Action, m: Movement | None = None) -> str | None:
        """'executed' | 'uncertain' | None (do not apply)."""
        if not self.sup.is_active(action.id) or (m is not None and not self.sup.is_active(m.id)):
            return None
        s = action.execution_status.value
        if s in EXECUTED:
            return "executed"
        if s in UNCERTAIN:
            return "uncertain"
        return None

    def _establish_openings(self) -> None:
        decls: dict[str, list[tuple[Movement, Action, str]]] = {}
        batch_ids: list[str] = []
        for aid in self.order:
            a = self.idx.actions[aid]
            for m in a.movements:
                if not self._is_ledger_batch(m.batch_ref):
                    continue
                if m.batch_ref not in batch_ids:
                    batch_ids.append(m.batch_ref)
                if m.role in OPENING_ROLES:
                    st = self._active_status(a, m)
                    if st is not None:
                        decls.setdefault(m.batch_ref, []).append((m, a, st))
        disputed_batches = self._disputed_opening_batches()
        for bid in batch_ids:
            items = decls.get(bid, [])
            note, opening = self._opening_for(bid, items, bid in disputed_batches)
            dim = opening.dim
            zero = Amount(dim=dim, unit=opening.unit)
            b = _Batch(bid, opening, note, zero, {(): _Track(opening, zero, zero)})
            self.batches[bid] = b
            self._emit(b, None, f"opening: {note}", [m.id for m, _, _ in items])

    def _disputed_opening_batches(self) -> set[str]:
        out = set()
        for group in self.sup.disputed_groups:
            for mov in self._group_movements(group):
                if mov.role in OPENING_ROLES:
                    out.add(mov.batch_ref)
        return out

    def _group_movements(self, group: Iterable[str]) -> list[Movement]:
        out: list[Movement] = []
        for n in group:
            if n in self.idx.actions:
                out.extend(self.idx.actions[n].movements)
            elif n in self.idx.movements:
                out.append(self.idx.movements[n][1])
        return out

    def _opening_for(
        self, bid: str, items: list[tuple[Movement, Action, str]], disputed: bool
    ) -> tuple[str, Amount]:
        unknown = Var(key=f"open:{bid}", kind="unknown", label=f"opening stock of {bid} (not established)")
        if disputed:
            return "disputed correction of the opening stock", var_amount(unknown)
        certain = [(m, a) for m, a, st in items if st == "executed"]
        if not certain:
            if items:
                return "opening stock declared only by uncertain actions", var_amount(unknown)
            return "opening stock not stated", var_amount(unknown)
        vals: list[tuple[Movement, Amount]] = []
        for m, _ in certain:
            try:
                vals.append((m, self._eval_static(m)))
            except QuantityError as exc:
                self.diags.append(diag(exc.code, f"opening {m.id}: {exc}", [m.id, bid]))
                return "opening stock could not be evaluated", var_amount(unknown)
        distinct: dict[tuple, tuple[Movement, Amount]] = {}
        for m, v in vals:
            distinct.setdefault(v.signature(), (m, v))
        if len(distinct) == 1:
            m, v = next(iter(distinct.values()))
            ids = ", ".join(x.id for x, _ in vals)
            return f"declared by {ids}", v
        exact = [(m, v) for m, v in distinct.values() if v.is_exact]
        approx = [(m, v) for m, v in distinct.values() if not v.is_exact]
        if len(exact) == 1 and all(self._close(exact[0][1], v) for _, v in approx):
            m, v = exact[0]
            self.diags.append(
                diag(
                    "OPENING_APPROXIMATE",
                    f"{bid}: exact declaration {m.id} kept over approximate ones",
                    [bid, m.id],
                    Severity.info,
                )
            )
            return f"declared by {m.id}", v
        ids = [m.id for m, _ in distinct.values()]
        self.diags.append(
            diag(
                "OPENING_CONFLICT",
                f"{bid}: declarations disagree ({', '.join(ids)}) and no correction links them",
                [bid, *ids],
            )
        )
        return "conflicting declarations", var_amount(unknown)

    @staticmethod
    def _close(exact: Amount, other: Amount) -> bool:
        lo, hi = other.bounds()
        if other.approx and not other.terms:
            return True  # an approximate figure cannot contradict an exact one by itself
        return (lo is None or lo <= exact.const) and (hi is None or exact.const <= hi)

    def _eval_static(self, m: Movement) -> Amount:
        q = m.amount
        if isinstance(q, QRelative):
            return evaluate_amount(q.expr, None, key=m.id)
        return to_amount(q, key=m.id)

    # -- emission ---------------------------------------------------------------

    def _emit(self, b: _Batch, action_id: str | None, derivation: str, refs: list[str]) -> None:
        if action_id is not None:
            b.version += 1
        unit = b.opening.unit or "g"
        tracks = b.combos
        free = [t.free for t in tracks.values()]
        res = [t.reserved for t in tracks.values()]
        used = [t.used for t in tracks.values()]
        uids = sorted({u for c in tracks for u, _ in c})
        self.states.append(
            BatchState(
                batch_id=b.id,
                version=b.version,
                after_action=action_id,
                free=self._merged(free, uids, unit),
                reserved=self._merged(res, uids, unit),
                used_total=self._merged(used, uids, unit),
                derivation=derivation,
                input_refs=refs,
            )
        )
        if len(tracks) > 1:
            for c, t in tracks.items():
                self.states.append(
                    BatchState(
                        batch_id=b.id,
                        version=b.version,
                        after_action=action_id,
                        free=to_quantity(t.free, zero_unit=unit),
                        reserved=to_quantity(t.reserved, zero_unit=unit),
                        used_total=to_quantity(t.used, zero_unit=unit),
                        derivation=derivation,
                        input_refs=refs,
                        alternative_id=combo_label(c),
                    )
                )

    @staticmethod
    def _merged(vals: list[Amount], uids: list[str], unit: str) -> Quantity:
        if all(v.signature() == vals[0].signature() for v in vals[1:]):
            return to_quantity(vals[0], zero_unit=unit)
        alts = []
        seen = set()
        for v in vals:
            if v.signature() in seen:
                continue
            seen.add(v.signature())
            alts.append(quantity_to_expr(to_quantity(v, zero_unit=unit)))
        return QRelative(expr=ExprUnresolved(note=f"depends on {', '.join(uids)}", alternatives=alts))

    # -- main loop ---------------------------------------------------------------

    def run(self) -> _Replay:
        self._establish_openings()
        same_occ_skip = {}
        for group in same_occurrence_groups(self.graph):
            members = sorted((g for g in group if g in self.pos), key=lambda x: self.pos[x])
            for other in members[1:]:
                same_occ_skip[other] = members[0]
        children = summary_children(self.graph)
        disputed_effects = self._disputed_effects()
        for aid in self.order:
            a = self.idx.actions[aid]
            synthetic = disputed_effects.get(aid, [])
            if aid in same_occ_skip:
                self._check_same_occurrence(a, self.idx.actions[same_occ_skip[aid]])
                self.skipped[aid] = f"same occurrence as {same_occ_skip[aid]}"
                self._process(a, [], synthetic)
                continue
            if not self.sup.is_active(aid):
                why = (
                    "disputed correction"
                    if aid in self.sup.disputed
                    else f"superseded by {', '.join(sorted(self.sup.superseders.get(aid, ())))}"
                )
                self.skipped[aid] = why
                self._process(a, [], synthetic)
                continue
            status = a.execution_status.value
            if status in NOT_EXECUTED:
                self.skipped[aid] = f"not executed ({status})"
                self._process(a, [], synthetic)
                continue
            movements = list(a.movements)
            if a.is_summary:
                movements = self._summary_movements(a, children.get(aid, []))
            self._process(a, movements, synthetic)
        self._finish()
        return self

    def _check_same_occurrence(self, a: Action, canonical: Action) -> None:
        mine = sorted((m.batch_ref, m.role.value, m.amount.model_dump_json()) for m in a.movements)
        theirs = sorted((m.batch_ref, m.role.value, m.amount.model_dump_json()) for m in canonical.movements)
        if a.movements and mine != theirs:
            self.diags.append(
                diag(
                    "SAME_OCCURRENCE_MISMATCH",
                    f"{a.id} is linked as the same occurrence as "
                    f"{canonical.id} but records different movements; only {canonical.id} "
                    "applies",
                    [a.id, canonical.id],
                    Severity.warning,
                )
            )

    def _summary_movements(self, a: Action, child_ids: list[str]) -> list[Movement]:
        covered: dict[str, list[Movement]] = {}
        for cid in child_ids:
            c = self.idx.actions.get(cid)
            if c is None or not self.sup.is_active(cid) or c.execution_status.value in NOT_EXECUTED:
                continue
            for m in c.movements:
                if m.role not in OPENING_ROLES | CHECK_ROLES and self.sup.is_active(m.id):
                    covered.setdefault(m.batch_ref, []).append(m)
        out = []
        for m in a.movements:
            if m.batch_ref in covered and m.role not in OPENING_ROLES:
                self.skipped[m.id] = "summary; child actions account for this batch"
                self._check_summary_total(a, m, covered[m.batch_ref])
            else:
                out.append(m)
        return out

    def _check_summary_total(self, a: Action, m: Movement, kids: list[Movement]) -> None:
        try:
            total = self._eval_static(m)
            parts = [self._eval_static(k) for k in kids if k.role == m.role]
        except QuantityError:
            return
        if not parts or not total.is_exact or not all(p.is_exact for p in parts):
            return
        acc = parts[0]
        for p in parts[1:]:
            acc = add(acc, p)
        if acc.const != total.const:
            self.diags.append(
                diag(
                    "SUMMARY_MISMATCH",
                    f"summary {a.id} states a total that differs from its children",
                    [a.id, m.id, *(k.id for k in kids)],
                    Severity.warning,
                )
            )

    def _disputed_effects(self) -> dict[str, list[tuple[Movement, str]]]:
        """For each disputed correction group, one unknown effect per (batch, role, portion)."""
        out: dict[str, list[tuple[Movement, str]]] = {}
        for group in self.sup.disputed_groups:
            statuses = set()
            anchor_pos = None
            for n in group:
                owner = self.idx.actions.get(n) or (
                    self.idx.movements[n][0] if n in self.idx.movements else None
                )
                if owner is None:
                    continue
                statuses.add(owner.execution_status.value)
                p = self.pos.get(owner.id)
                if p is not None and (anchor_pos is None or p < anchor_pos):
                    anchor_pos = p
            movs = self._group_movements(group)
            if anchor_pos is None:
                continue
            if statuses & EXECUTED:
                st = "executed"
            elif statuses & UNCERTAIN:
                st = "uncertain"
            else:
                continue
            seen = set()
            for m in sorted(movs, key=lambda x: x.id):
                key = (m.batch_ref, m.role, m.portion)
                if key in seen or m.role in OPENING_ROLES | CHECK_ROLES:
                    continue
                seen.add(key)
                synth = Movement(
                    id=f"{m.id}.disputed",
                    batch_ref=m.batch_ref,
                    role=m.role,
                    portion=m.portion,
                    amount=QUnknown(reason=f"disputed correction among {', '.join(group)}"),
                )
                out.setdefault(self.order[anchor_pos], []).append((synth, st))
        return out

    # -- applying one action -------------------------------------------------------

    def _unc_for(self, a: Action, m: Movement) -> tuple[list[_Unc], bool]:
        """Structured uncertainties governing (a, m) and whether it is an unstructured 'maybe'."""
        involved = [u for u in self.uncs.values() if a.id in u.universe or m.id in u.universe]
        maybe = False
        for uid in a.uncertainty_ids:
            u = self.uncs.get(uid)
            if u is not None and not u.structured:
                maybe = True
                self.diags.append(
                    diag(
                        "UNCERTAINTY_UNSTRUCTURED",
                        f"{a.id} depends on {uid}, whose alternatives "
                        "name no actions; treated as a possible change",
                        [a.id, uid],
                        Severity.warning,
                    )
                )
        return involved, maybe

    def _process(self, a: Action, movements: list[Movement], synthetic: list[tuple[Movement, str]]) -> None:
        touched: dict[str, list[str]] = {}
        notes: dict[str, list[str]] = {}
        k = self.pos[a.id]
        status = self._active_status(a) if movements else None
        work: list[tuple[Movement, str]] = [(m, status) for m in movements if status] + synthetic
        for m, st in work:
            if m.role in OPENING_ROLES:
                continue
            if not self._is_ledger_batch(m.batch_ref):
                self.skipped[m.id] = "moves existing material; not an ingredient use"
                continue
            if m.role in (QuantityRole.habit, QuantityRole.other):
                self.skipped[m.id] = f"role {m.role.value}: no ledger effect"
                continue
            if not self.sup.is_active(m.id):
                self.skipped[m.id] = "superseded or disputed correction"
                continue
            b = self.batches[m.batch_ref]
            involved, maybe = self._unc_for(a, m)
            if st == "uncertain":
                maybe = True
            involved, overflow = self._expand(b, involved)
            maybe = maybe or overflow
            if m.role in CHECK_ROLES:
                if st != "executed":
                    self.skipped[m.id] = "remainder report with uncertain execution; not used as a check"
                    continue
                notes.setdefault(b.id, []).append(self._check(b, a, m, k))
                touched.setdefault(b.id, []).append(m.id)
                continue
            self._apply(b, a, m, k, involved, maybe)
            touched.setdefault(b.id, []).append(m.id)
            notes.setdefault(b.id, []).append(f"{m.role.value} {m.id}" + (" (possible)" if maybe else ""))
            if not m.id.endswith(".disputed"):
                self.applied.append(m.id)
        for bid, refs in touched.items():
            b = self.batches[bid]
            for t in b.combos.values():
                t.snaps.append(_Snap(k, a.id, t.free, t.reserved, t.used))
            self._check_negative(b, a)
            self._emit(b, a.id, f"after {a.id}: " + "; ".join(notes.get(bid, [])), refs)

    def _expand(self, b: _Batch, involved: list[_Unc]) -> tuple[list[_Unc], bool]:
        kept = []
        overflow = False
        for u in involved:
            present = any(uid == u.id for c in b.combos for uid, _ in c)
            if present:
                kept.append(u)
                continue
            if not u.alts:
                continue
            if len(b.combos) * len(u.alts) > MAX_COMBOS:
                self.diags.append(
                    diag(
                        "UNCERTAINTY_BUDGET",
                        f"too many combined alternatives on {b.id}; {u.id} treated as a possible change",
                        [b.id, u.id],
                        Severity.warning,
                    )
                )
                overflow = True
                continue
            new: dict[Combo, _Track] = {}
            for c, t in b.combos.items():
                for alt in u.alts:
                    nc = tuple(sorted((*c, (u.id, alt.id))))
                    new[nc] = t.copy()
            b.combos = new
            kept.append(u)
        return kept, overflow

    def _active_in(self, c: Combo, involved: list[_Unc], a: Action, m: Movement) -> tuple[bool, Quantity]:
        """Whether (a, m) happens under combination ``c``, and its amount there."""
        amount = m.amount
        cd = dict(c)
        for u in involved:
            alt = next((x for x in u.alts if x.id == cd.get(u.id)), None)
            if alt is None:
                continue
            if alt.active is not None:
                if a.id in u.active_universe and a.id not in alt.active:
                    return False, amount
                if m.id in u.active_universe and m.id not in alt.active:
                    return False, amount
            if m.id in alt.amounts:
                amount = alt.amounts[m.id]
        return True, amount

    def _amount(self, b: _Batch, c: Combo, k: int, m: Movement, q: Quantity) -> Amount:
        try:
            if isinstance(q, QRelative):
                return evaluate_amount(q.expr, _Lookup(self, b.id, c, k), key=m.id)
            return to_amount(q, key=m.id)
        except QuantityError as exc:
            self.diags.append(diag(exc.code, f"{m.id}: {exc}", [m.id, b.id]))
            self.unresolved.add(f"{m.id}.amount")
            return var_amount(Var(key=f"bad:{m.id}", kind="unknown", label=f"amount of {m.id} ({exc.code})"))

    def _apply(self, b: _Batch, a: Action, m: Movement, k: int, involved: list[_Unc], maybe: bool) -> None:
        for c, t in b.combos.items():
            active, q = self._active_in(c, involved, a, m)
            if not active:
                continue
            x = self._amount(b, c, k, m, q)
            if maybe:
                lo, hi = x.bounds()
                x = var_amount(
                    Var(
                        key=f"maybe:{m.id}",
                        kind="numeric" if x.dim and hi is not None else "unknown",
                        label=f"possible {m.role.value} {m.id}",
                        dim=x.dim if hi is not None else None,
                        lo=Decimal(0),
                        hi=hi,
                        display_unit=x.unit,
                    )
                )
            self.movement_amounts.setdefault(m.id, {})[c] = x
            try:
                self._effect(t, m, x)
            except QuantityError as exc:
                self.diags.append(diag(exc.code, f"{m.id} on {b.id}: {exc}", [m.id, b.id]))
                self.unresolved.add(f"{m.id}.amount")
                bad = var_amount(Var(key=f"bad:{m.id}", kind="unknown", label=f"{m.id} ({exc.code})"))
                self._effect(t, m, bad)

    @staticmethod
    def _effect(t: _Track, m: Movement, x: Amount) -> None:
        role = m.role
        reserved = m.portion == "reserved"
        if role == QuantityRole.use:
            if reserved:
                t.reserved = sub(t.reserved, x)
            else:
                t.free = sub(t.free, x)
            t.used = add(t.used, x)
        elif role == QuantityRole.reserve:
            t.free = sub(t.free, x)
            t.reserved = add(t.reserved, x)
        elif role == QuantityRole.release:
            t.reserved = sub(t.reserved, x)
            t.free = add(t.free, x)
        elif role == QuantityRole.refill:
            if reserved:
                t.reserved = add(t.reserved, x)
            else:
                t.free = add(t.free, x)
        elif role == QuantityRole.unknown:
            u = var_amount(
                Var(key=f"gapuse:{m.id}", kind="unknown", label=f"possible unrecorded use ({m.id})")
            )
            r = var_amount(
                Var(key=f"gaprefill:{m.id}", kind="unknown", label=f"possible unrecorded refill ({m.id})")
            )
            t.used = add(t.used, u)
            t.free = add(sub(t.free, u), r)

    def _check_negative(self, b: _Batch, a: Action) -> None:
        for portion, code in (("free", "NEGATIVE_STOCK"), ("reserved", "IMPOSSIBLE_TRANSFER")):
            bad = []
            for c, t in b.combos.items():
                amt = t.get(portion)
                lo, hi = amt.bounds()
                if hi is not None and hi < 0:
                    bad.append(c)
            if not bad:
                continue
            what = f"{portion} stock of {b.id} would be negative after {a.id}"
            if len(bad) == len(b.combos):
                self.diags.append(
                    diag(
                        code,
                        f"{what}; a use or transfer may be missing or wrong (no refill "
                        "invented, no clamping)",
                        [b.id, a.id],
                    )
                )
            else:
                labels = ", ".join(combo_label(c) or "" for c in bad)
                self.diags.append(diag(code, f"{what} under {labels}", [b.id, a.id], Severity.warning))

    # -- remainder checks -------------------------------------------------------------

    def _check(self, b: _Batch, a: Action, m: Movement, k: int) -> str:
        target = "used" if m.role == QuantityRole.total_used else m.portion
        try:
            report = self._eval_static(m)
        except QuantityError as exc:
            self.diags.append(diag(exc.code, f"check {m.id}: {exc}", [m.id, b.id], Severity.warning))
            return f"check {m.id} not evaluable"
        if report.has_symbols:
            self.diags.append(
                diag(
                    "CHECK_NOT_NUMERIC",
                    f"{m.id} reports a non-numeric remainder; kept as a statement only",
                    [m.id, b.id],
                    Severity.info,
                )
            )
            return f"check {m.id} (non-numeric)"
        verdicts: dict[Combo, str] = {}
        for c, t in b.combos.items():
            computed = t.get(target)
            if computed.dim and report.dim and computed.dim != report.dim:
                self.diags.append(
                    diag(
                        "INCOMPATIBLE_UNITS",
                        f"{m.id} reports {report.dim} for a {computed.dim} batch",
                        [m.id, b.id],
                    )
                )
                return f"check {m.id} incompatible"
            verdicts[c] = self._verdict(report, computed)
        refuted = [c for c, v in verdicts.items() if v == "refuted"]
        if len(refuted) == len(verdicts):
            self.diags.append(
                diag(
                    "BALANCE_CONFLICT",
                    f"{m.id}: reported {target} of {b.id} contradicts every "
                    "supported interpretation; revisit assumptions (no refill invented)",
                    [m.id, b.id, *(u for c in verdicts for u, _ in c)],
                )
            )
            self.unresolved.add(f"{b.id}.{target}")
            return f"check {m.id}: conflict"
        # Prune alternatives that every surviving combination rules out.
        for uid in sorted({u for c in verdicts for u, _ in c}):
            alts = {dict(c)[uid] for c in verdicts}
            for alt in alts:
                if all(verdicts[c] == "refuted" for c in verdicts if dict(c)[uid] == alt):
                    self.refuted.setdefault(uid, set()).add(alt)
        adopted = False
        for c, v in verdicts.items():
            t = b.combos[c]
            if v == "open" and target != "used" and not t.get(target).is_exact:
                if target == "free":
                    t.free = report
                else:
                    t.reserved = report
                adopted = True
        if adopted:
            self.diags.append(
                diag(
                    "REMAINDER_ADOPTED",
                    f"{m.id}: reported {target} of {b.id} adopted; history before it stays open",
                    [m.id, b.id],
                    Severity.info,
                )
            )
            return f"reported {target} {m.id} adopted"
        if all(v == "match" for c, v in verdicts.items() if c not in refuted):
            self.diags.append(
                diag(
                    "REMAINDER_CONFIRMED",
                    f"{m.id} matches the computed {target} of {b.id}",
                    [m.id, b.id],
                    Severity.info,
                )
            )
        return f"check {m.id}"

    @staticmethod
    def _verdict(report: Amount, computed: Amount) -> str:
        fuzzy = report.approx or computed.approx
        rlo, rhi = report.bounds()
        clo, chi = computed.bounds()
        disjoint = (rhi is not None and clo is not None and rhi < clo) or (
            chi is not None and rlo is not None and chi < rlo
        )
        if disjoint and not fuzzy:
            return "refuted"
        if computed.is_exact:
            return "match" if report.is_exact and report.const == computed.const else "consistent"
        return "open"

    # -- finish -------------------------------------------------------------------------

    def _finish(self) -> None:
        for bid, b in self.batches.items():
            for portion, name in (("free", "free"), ("reserved", "reserved"), ("used", "used_total")):
                vals = [t.get(portion) for t in b.combos.values()]
                if not all(v.is_exact for v in vals) or any(
                    v.signature() != vals[0].signature() for v in vals
                ):
                    self.unresolved.add(f"{bid}.{name}")

    def result(self, recording_id: str) -> LedgerResult:
        amounts: dict[str, Quantity] = {}
        for mid, per in self.movement_amounts.items():
            vals = list(per.values())
            uids = sorted({u for c in per for u, _ in c})
            amounts[mid] = self._merged(vals, uids, vals[0].unit or "g")
        conflicts = [d for d in self.diags if d.code in CONFLICT_CODES and d.severity == Severity.error]
        rest = [d for d in self.diags if not (d.code in CONFLICT_CODES and d.severity == Severity.error)]
        return LedgerResult(
            recording_id=recording_id,
            states=self.states,
            applied_movement_ids=list(dict.fromkeys(self.applied)),
            movement_amounts=amounts,
            skipped_action_ids=dict(sorted(self.skipped.items())),
            unresolved_fields=sorted(self.unresolved),
            conflicts=_dedupe(conflicts),
            diagnostics=_dedupe(rest),
        )


def _dedupe(ds: list[Diagnostic]) -> list[Diagnostic]:
    seen = set()
    out = []
    for d in ds:
        key = (d.code, d.message, tuple(d.ids))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def replay_ledger(graph: ActionGraph) -> LedgerResult:
    """Rebuild every batch ledger from the graph. Pure and deterministic; always terminates."""
    from andaaz.provenance import support_diagnostics

    pruned: dict[str, set[str]] = {}
    resolved_diags: list[Diagnostic] = []
    rp = _Replay(graph, pruned).run()
    for _ in range(len(graph.uncertainties) + 1):
        if not rp.refuted:
            break
        changed = False
        for uid, bad in sorted(rp.refuted.items()):
            current = {a.id for a in rp.uncs[uid].alts}
            survivors = current - bad
            if not survivors:
                resolved_diags.append(
                    diag("BALANCE_CONFLICT", f"checks rule out every alternative of {uid}", [uid])
                )
                continue
            if survivors != current:
                pruned[uid] = survivors
                changed = True
        if not changed:
            break
        rp = _Replay(graph, pruned).run()
    for uid, survivors in sorted(pruned.items()):
        names = ", ".join(sorted(survivors))
        code = "UNCERTAINTY_RESOLVED" if len(survivors) == 1 else "UNCERTAINTY_NARROWED"
        resolved_diags.append(
            diag(code, f"{uid}: remainder checks leave {names}", [uid, *sorted(survivors)], Severity.info)
        )
    rp.diags.extend(resolved_diags)
    rp.diags.extend(support_diagnostics(graph))
    return rp.result(graph.recording_id)


# -- convenience lookups for renderers and tests ------------------------------------------


def final_state(ledger: LedgerResult, batch_id: str, alternative_id: str | None = None) -> BatchState | None:
    sts = [s for s in ledger.states if s.batch_id == batch_id and s.alternative_id == alternative_id]
    return max(sts, key=lambda s: s.version) if sts else None


def state_after(
    ledger: LedgerResult, batch_id: str, action_id: str, alternative_id: str | None = None
) -> BatchState | None:
    for s in ledger.states:
        if s.batch_id == batch_id and s.after_action == action_id and s.alternative_id == alternative_id:
            return s
    return None


def opening_state(ledger: LedgerResult, batch_id: str) -> BatchState | None:
    for s in ledger.states:
        if s.batch_id == batch_id and s.version == 0:
            return s
    return None


def alternatives_of(ledger: LedgerResult, batch_id: str) -> dict[str, BatchState]:
    """Final per-alternative states of a batch (empty when the batch has no live alternatives)."""
    out: dict[str, BatchState] = {}
    for s in ledger.states:
        if s.batch_id == batch_id and s.alternative_id is not None:
            prev = out.get(s.alternative_id)
            if prev is None or s.version >= prev.version:
                out[s.alternative_id] = s
    return out
