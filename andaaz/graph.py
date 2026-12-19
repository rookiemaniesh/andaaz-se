"""Helpers over ``ActionGraph`` (plan sections 6, 7, 23, 27.5).

Ordering edges (validated together for cycles):

- ``Edge(type=before, src=A, dst=B)``: A happens before B.
- ``Action.before_ids`` on A listing B: A happens before B.
- ``Edge(type=depends_on, src=B, dst=A)``: B depends on A, so A happens before B.

``during`` and ``same_occurrence`` are *not* ordering edges. ``same_occurrence`` is symmetric
identity; ``part_of`` is group membership.

Correction edges (validated separately): ``Edge(type=supersedes, src=NEW, dst=OLD)`` and
``Action.predecessor_ids`` on NEW listing OLD. Nodes may be action IDs or movement IDs.
Superseding an action retires all of its movements.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from andaaz.schemas import Action, ActionGraph, Diagnostic, EdgeType, Movement, Severity, Stage

EXECUTED = frozenset({"observed", "reported_completed"})
UNCERTAIN = frozenset({"unknown", "disputed"})
NOT_EXECUTED = frozenset({"planned", "optional", "conditional", "negated"})


def diag(
    code: str,
    message: str,
    ids: Iterable[str] = (),
    severity: Severity = Severity.error,
    stage: Stage | None = Stage.replay,
) -> Diagnostic:
    return Diagnostic(code=code, severity=severity, message=message, ids=sorted(set(ids)), stage=stage)


# ---------------------------------------------------------------------------
# Generic directed-graph utilities
# ---------------------------------------------------------------------------


def strongly_connected_components(nodes: Iterable[str], adj: Mapping[str, Iterable[str]]) -> list[list[str]]:
    """Iterative Tarjan. Returns SCCs (each sorted) in a deterministic order."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    out: list[list[str]] = []
    counter = 0
    all_nodes = sorted(set(nodes) | set(adj) | {d for ds in adj.values() for d in ds})
    succ = {n: sorted(set(adj.get(n, ()))) for n in all_nodes}
    for root in all_nodes:
        if root in index:
            continue
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            recurse = False
            nbrs = succ[node]
            while i < len(nbrs):
                nxt = nbrs[i]
                i += 1
                if nxt not in index:
                    work.append((node, i))
                    work.append((nxt, 0))
                    recurse = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if recurse:
                continue
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                out.append(sorted(comp))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return out


def find_cycles(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> list[list[str]]:
    """Node sets of every cycle (SCCs of size > 1 plus self-loops), deterministic order."""
    adj: dict[str, set[str]] = defaultdict(set)
    self_loops = set()
    for a, b in edges:
        adj[a].add(b)
        if a == b:
            self_loops.add(a)
    comps = strongly_connected_components(nodes, adj)
    cycles = [c for c in comps if len(c) > 1 or c[0] in self_loops]
    return sorted(cycles)


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------


@dataclass
class GraphIndex:
    graph: ActionGraph
    actions: dict[str, Action] = field(default_factory=dict)
    movements: dict[str, tuple[Action, Movement]] = field(default_factory=dict)
    entities: dict = field(default_factory=dict)
    uncertainties: dict = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @classmethod
    def build(cls, graph: ActionGraph) -> GraphIndex:
        idx = cls(graph=graph)
        seen_conflict: set[str] = set()
        for a in graph.actions:
            prev = idx.actions.get(a.id)
            if prev is None:
                idx.actions[a.id] = a
            elif prev == a:
                idx.diagnostics.append(
                    diag(
                        "DUPLICATE_ID",
                        f"identical duplicate action {a.id} collapsed",
                        [a.id],
                        Severity.warning,
                    )
                )
            else:
                seen_conflict.add(a.id)
        for aid in sorted(seen_conflict):
            idx.diagnostics.append(
                diag("DUPLICATE_ID", f"conflicting duplicate action {aid}; none applied", [aid])
            )
            del idx.actions[aid]
        for a in idx.actions.values():
            for m in a.movements:
                if m.id in idx.movements:
                    idx.diagnostics.append(
                        diag(
                            "DUPLICATE_ID",
                            f"movement {m.id} appears in more than one action",
                            [m.id, a.id, idx.movements[m.id][0].id],
                        )
                    )
                    continue
                idx.movements[m.id] = (a, m)
        for e in graph.entities:
            if e.id in idx.entities and idx.entities[e.id] != e:
                idx.diagnostics.append(diag("DUPLICATE_ID", f"conflicting duplicate entity {e.id}", [e.id]))
            idx.entities.setdefault(e.id, e)
        for u in graph.uncertainties:
            if u.id in idx.uncertainties and idx.uncertainties[u.id] != u:
                idx.diagnostics.append(
                    diag("DUPLICATE_ID", f"conflicting duplicate uncertainty {u.id}", [u.id])
                )
            idx.uncertainties.setdefault(u.id, u)
        return idx

    def known_ids(self) -> set[str]:
        return set(self.actions) | set(self.movements) | set(self.entities) | set(self.uncertainties)


# ---------------------------------------------------------------------------
# Precedence
# ---------------------------------------------------------------------------


def precedence_edges(graph: ActionGraph) -> list[tuple[str, str]]:
    """(earlier, later) pairs among action IDs."""
    out: list[tuple[str, str]] = []
    for a in graph.actions:
        out.extend((a.id, b) for b in a.before_ids)
    for e in graph.edges:
        if e.type == EdgeType.before:
            out.append((e.src, e.dst))
        elif e.type == EdgeType.depends_on:
            out.append((e.dst, e.src))
    return out


def _sort_key(a: Action) -> tuple:
    start = a.event_bounds_ms[0] if a.event_bounds_ms else None
    return (a.display_order is None, a.display_order or 0, start is None, start or 0, a.id)


def precedence_cycles(graph: ActionGraph) -> list[list[str]]:
    ids = {a.id for a in graph.actions}
    edges = [(x, y) for x, y in precedence_edges(graph) if x in ids and y in ids]
    return find_cycles(ids, edges)


def topological_order(graph: ActionGraph) -> tuple[list[str], list[Diagnostic]]:
    """Stable topological order of action IDs.

    Ties break by ``display_order`` (missing last), then event start, then ID. A precedence
    cycle yields ``ORDER_CYCLE`` and is broken deterministically by the same key, so ordering
    always terminates. Edges naming unknown actions are reported and ignored.
    """
    actions: dict[str, Action] = {}
    for a in graph.actions:
        actions.setdefault(a.id, a)
    diags: list[Diagnostic] = []
    succ: dict[str, set[str]] = defaultdict(set)
    indeg: dict[str, int] = dict.fromkeys(actions, 0)
    for x, y in precedence_edges(graph):
        if x not in actions or y not in actions:
            missing = [i for i in (x, y) if i not in actions]
            diags.append(
                diag(
                    "DANGLING_REF",
                    f"ordering edge {x} -> {y} names unknown action(s)",
                    missing,
                    Severity.warning,
                )
            )
            continue
        if x == y or y in succ[x]:
            if x == y:
                diags.append(diag("ORDER_CYCLE", f"action {x} is ordered before itself", [x]))
            continue
        succ[x].add(y)
        indeg[y] += 1
    for cyc in precedence_cycles(graph):
        if len(cyc) > 1:
            diags.append(diag("ORDER_CYCLE", f"precedence cycle among {', '.join(cyc)}", cyc))
    key = {aid: _sort_key(a) for aid, a in actions.items()}
    heap = [(key[a], a) for a, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    order: list[str] = []
    done: set[str] = set()
    while len(order) < len(actions):
        if not heap:
            # Cycle: release the smallest remaining node deterministically.
            rest = sorted((key[a], a) for a in actions if a not in done)
            heap = [rest[0]]
        _, aid = heapq.heappop(heap)
        if aid in done:
            continue
        done.add(aid)
        order.append(aid)
        for nxt in sorted(succ[aid]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0 and nxt not in done:
                heapq.heappush(heap, (key[nxt], nxt))
    return order, diags


# ---------------------------------------------------------------------------
# Corrections / supersession
# ---------------------------------------------------------------------------


@dataclass
class Supersession:
    retired: set[str] = field(default_factory=set)  # superseded by a valid correction
    disputed: set[str] = field(default_factory=set)  # in a cycle or competing; apply none
    superseders: dict[str, set[str]] = field(default_factory=dict)
    disputed_groups: list[list[str]] = field(default_factory=list)  # nodes whose value is unknowable
    cyclic: set[str] = field(default_factory=set)  # nodes in a correction cycle
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def is_active(self, node_id: str) -> bool:
        return node_id not in self.retired and node_id not in self.disputed

    def effective(self, node_id: str) -> list[str]:
        """Follow the correction chain from ``node_id`` to its effective head(s).

        Returns ``[node_id]`` if it is not superseded, one head for a valid chain, several for
        competing corrections, ``[]`` when the chain runs into a cycle.
        """
        heads: list[str] = []
        seen: set[str] = set()
        frontier = [node_id]
        while frontier:
            n = frontier.pop()
            if n in seen:
                continue
            seen.add(n)
            nxt = sorted(self.superseders.get(n, ()))
            if not nxt:
                heads.append(n)
                continue
            frontier.extend(nxt)
        if seen & self.cyclic:
            return []
        return sorted(set(heads))


def _older(adj: Mapping[str, Iterable[str]], n: str) -> set[str]:
    seen: set[str] = set()
    st = [n]
    while st:
        x = st.pop()
        for y in adj.get(x, ()):
            if y not in seen:
                seen.add(y)
                st.append(y)
    return seen


def _merge_groups(groups: list[list[str]]) -> list[list[str]]:
    merged: list[set[str]] = []
    for g in groups:
        gs = set(g)
        for m in [m for m in merged if m & gs]:
            gs |= m
            merged.remove(m)
        merged.append(gs)
    return sorted(sorted(m) for m in merged)


def supersession_edges(graph: ActionGraph) -> list[tuple[str, str]]:
    """(new, old) pairs."""
    out = [(e.src, e.dst) for e in graph.edges if e.type == EdgeType.supersedes]
    for a in graph.actions:
        out.extend((a.id, p) for p in a.predecessor_ids)
    return out


def resolve_supersession(graph: ActionGraph, known_ids: set[str] | None = None) -> Supersession:
    """Validate correction edges and decide which nodes stay active.

    - Missing target or source: ``CORRECTION_MISSING_TARGET``; the edge is ignored.
    - Cycle: ``CORRECTION_CYCLE``; every node in the cycle and everything it supersedes is
      disputed (applied by no one).
    - Competing corrections (one node superseded by two that do not supersede one another):
      ``CORRECTION_CONFLICT``; the old node is retired and the competitors are disputed.
      Insertion order never decides.
    """
    if known_ids is None:
        known_ids = {a.id for a in graph.actions} | {m.id for a in graph.actions for m in a.movements}
    res = Supersession()
    edges: list[tuple[str, str]] = []
    for new, old in sorted(set(supersession_edges(graph))):
        missing = [i for i in (new, old) if i not in known_ids]
        if missing:
            res.diagnostics.append(
                diag("CORRECTION_MISSING_TARGET", f"correction {new} -> {old} names unknown id(s)", missing)
            )
            continue
        edges.append((new, old))
    nodes = {n for e in edges for n in e}
    adj: dict[str, set[str]] = defaultdict(set)  # new -> old
    for new, old in edges:
        adj[new].add(old)
        res.superseders.setdefault(old, set()).add(new)
    cycles = find_cycles(nodes, edges)
    in_cycle = {n for c in cycles for n in c}
    res.cyclic = set(in_cycle)
    for c in cycles:
        res.diagnostics.append(diag("CORRECTION_CYCLE", f"correction cycle among {', '.join(c)}", c))
    # Everything reachable (older) from a cycle is disputed too: its effective value is unknowable.
    stack = list(in_cycle)
    while stack:
        n = stack.pop()
        if n in res.disputed:
            continue
        res.disputed.add(n)
        stack.extend(adj.get(n, ()))

    # Follow chains forward (old -> newer) to their terminal heads.
    def heads_of(n: str) -> tuple[set[str], set[str]]:
        seen: set[str] = set()
        heads: set[str] = set()
        st = [n]
        while st:
            x = st.pop()
            if x in seen:
                continue
            seen.add(x)
            nxt = res.superseders.get(x, set())
            if not nxt and x != n:
                heads.add(x)
            st.extend(nxt)
        return heads, seen

    for old in sorted(res.superseders):
        if old in res.disputed:
            continue
        heads, chain = heads_of(old)
        heads -= res.disputed
        res.retired.add(old)
        if len(heads) > 1:
            res.diagnostics.append(
                diag(
                    "CORRECTION_CONFLICT",
                    f"competing corrections of {old}: {', '.join(sorted(heads))}",
                    [old, *heads],
                )
            )
            res.disputed.update(heads)
            res.disputed_groups.append(sorted(chain))
    for c in cycles:
        group = set(c)
        for n in c:
            group.update(_older(adj, n))
        res.disputed_groups.append(sorted(group))
    res.disputed_groups = _merge_groups(res.disputed_groups)
    return res


# ---------------------------------------------------------------------------
# Summaries, groups, identity
# ---------------------------------------------------------------------------


def summary_children(graph: ActionGraph) -> dict[str, list[str]]:
    """Summary action ID -> child action IDs (from child_ids, group_id and part_of edges)."""
    ids = {a.id for a in graph.actions}
    summaries = {a.id for a in graph.actions if a.is_summary}
    out: dict[str, set[str]] = {s: set() for s in summaries}
    for a in graph.actions:
        if a.is_summary:
            out[a.id].update(c for c in a.child_ids if c in ids)
        if a.group_id and a.group_id in summaries and a.group_id != a.id:
            out[a.group_id].add(a.id)
    for e in graph.edges:
        if e.type == EdgeType.part_of and e.dst in summaries and e.src in ids:
            out[e.dst].add(e.src)
    return {k: sorted(v) for k, v in sorted(out.items())}


def same_occurrence_groups(graph: ActionGraph) -> list[list[str]]:
    """Connected components of symmetric ``same_occurrence`` links between actions."""
    ids = {a.id for a in graph.actions}
    parent = {i: i for i in ids}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for e in graph.edges:
        if e.type == EdgeType.same_occurrence and e.src in ids and e.dst in ids:
            ra, rb = find(e.src), find(e.dst)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    groups: dict[str, list[str]] = defaultdict(list)
    for i in sorted(ids):
        groups[find(i)].append(i)
    return sorted(g for g in groups.values() if len(g) > 1)


def structural_diagnostics(graph: ActionGraph) -> list[Diagnostic]:
    """Ordering cycles, correction problems and duplicate IDs; never raises."""
    idx = GraphIndex.build(graph)
    out = list(idx.diagnostics)
    _, order_diags = topological_order(graph)
    out.extend(order_diags)
    out.extend(resolve_supersession(graph, idx.known_ids()).diagnostics)
    return out
