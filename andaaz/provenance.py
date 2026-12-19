"""Support graph, shared origins and invalidation (plan sections 29.2, 30.3, 31.1).

Nodes and the edges this module derives ("X needs Y"):

- fact (a ``FieldDecision``), ID ``"<subject_id>:<field>"`` (see ``fact_id``) -> each of its
  ``justification_ids``. One surviving justification keeps the fact supported.
- ``Justification`` -> every ``evidence_ids``, ``prerequisite_fact_ids`` and ``assumption_ids``
  entry. All prerequisites must hold.
- ``Assumption`` -> its ``supporting_ids``.

Origins (what an item was copied or derived from) are separate from support: two justifications
that both trace back to utterance S4 are not independent votes. Origins come from

- the recording: a ``displayed_text`` with ``derived_from_speech`` derives from the speech spans it
  overlaps; an observation derives from the frames it cites (a crop resolves to its parent frame
  when a ``FrameIndex`` is supplied); two crops of one frame share that frame as root;
- an explicit ``derived_from`` mapping (translation T1 <- S4, model summary M1 <- T1, ...).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from andaaz.graph import diag, find_cycles
from andaaz.schemas import (
    ActionGraph,
    Diagnostic,
    DisplayedTextEvidence,
    FieldDecision,
    FrameIndex,
    ObservationEvidence,
    RecordingInput,
    Severity,
    SpeechEvidence,
    Stage,
)


def fact_id(fd: FieldDecision) -> str:
    return f"{fd.subject_id}:{fd.field}"


@dataclass
class SupportGraph:
    needs: dict[str, set[str]] = field(default_factory=dict)  # node -> what it needs
    kinds: dict[str, str] = field(default_factory=dict)  # node -> fact|justification|assumption
    parents: dict[str, set[str]] = field(default_factory=dict)  # origin links: item -> derived from
    known_leaves: set[str] | None = None

    def reverse_index(self) -> dict[str, set[str]]:
        """Each source/assumption/fact/justification -> the nodes that directly use it."""
        rev: dict[str, set[str]] = defaultdict(set)
        for node, deps in self.needs.items():
            for d in deps:
                rev[d].add(node)
        return {k: set(v) for k, v in rev.items()}

    def dependencies(self, node: str) -> set[str]:
        """Transitive closure of what ``node`` needs (terminates on cycles)."""
        seen: set[str] = set()
        stack = list(self.needs.get(node, ()))
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(self.needs.get(n, ()))
        return seen


def build_support_graph(
    graph: ActionGraph,
    recording: RecordingInput | None = None,
    *,
    derived_from: Mapping[str, Iterable[str]] | None = None,
    frame_index: FrameIndex | None = None,
) -> SupportGraph:
    sg = SupportGraph()
    for j in graph.justifications:
        sg.kinds[j.id] = "justification"
        sg.needs.setdefault(j.id, set()).update(j.evidence_ids, j.prerequisite_fact_ids, j.assumption_ids)
    for a in graph.assumptions:
        sg.kinds[a.id] = "assumption"
        sg.needs.setdefault(a.id, set()).update(a.supporting_ids)
    for fd in graph.field_decisions:
        fid = fact_id(fd)
        sg.kinds[fid] = "fact"
        sg.needs.setdefault(fid, set()).update(fd.justification_ids)
    sg.parents = origin_links(recording, derived_from=derived_from, frame_index=frame_index)
    if recording is not None:
        sg.known_leaves = {e.id for e in recording.evidence}
    return sg


def origin_links(
    recording: RecordingInput | None,
    *,
    derived_from: Mapping[str, Iterable[str]] | None = None,
    frame_index: FrameIndex | None = None,
) -> dict[str, set[str]]:
    parents: dict[str, set[str]] = defaultdict(set)
    crop_parent: dict[str, str] = {}
    if frame_index is not None:
        for f in frame_index.frames:
            if f.crop is not None:
                crop_parent[f.frame_id] = f.crop.parent_frame_id
            if f.duplicate_of:
                crop_parent.setdefault(f.frame_id, f.duplicate_of)
    if recording is not None:
        speech = [e for e in recording.evidence if isinstance(e, SpeechEvidence)]
        for e in recording.evidence:
            if isinstance(e, DisplayedTextEvidence):
                if e.derived_from_speech or e.text_kind == "subtitle":
                    for s in speech:
                        if s.start_ms < e.end_ms and e.start_ms < s.end_ms:
                            parents[e.id].add(s.id)
                for fr in e.frame_ids:
                    parents[e.id].add(f"frame:{crop_parent.get(fr, fr)}")
            elif isinstance(e, ObservationEvidence):
                for sup in e.support:
                    parents[e.id].add(f"frame:{crop_parent.get(sup.frame_id, sup.frame_id)}")
    for child, ps in (derived_from or {}).items():
        parents[child].update(ps)
    # Frame IDs used directly as nodes resolve to their parent frame too.
    for fr, parent in crop_parent.items():
        parents[f"frame:{fr}"].add(f"frame:{parent}")
    return {k: set(v) for k, v in parents.items()}


def roots(item: str, parents: Mapping[str, Iterable[str]]) -> set[str]:
    """Underlying origins of an item: follow derivation links to items with no parent."""
    out: set[str] = set()
    seen: set[str] = set()
    stack = [item]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        ps = set(parents.get(n, ()))
        if not ps:
            out.add(n)
        stack.extend(ps)
    return out


def evidence_roots(sg: SupportGraph, node: str) -> set[str]:
    """Origins of every leaf a support node ultimately rests on (through facts and assumptions)."""
    leaves = {d for d in sg.dependencies(node) | {node} if d not in sg.kinds}
    out: set[str] = set()
    for leaf in leaves:
        out |= roots(leaf, sg.parents)
    return out


def shared_origins(sg: SupportGraph, items: Iterable[str]) -> dict[str, list[str]]:
    """Root -> the items (evidence or support nodes) that rest on it, for roots shared by 2+ items."""
    by_root: dict[str, set[str]] = defaultdict(set)
    for it in items:
        rs = evidence_roots(sg, it) if it in sg.kinds else roots(it, sg.parents)
        for r in rs:
            by_root[r].add(it)
    return {r: sorted(v) for r, v in sorted(by_root.items()) if len(v) > 1}


def independent(sg: SupportGraph, a: str, b: str) -> bool:
    ra = evidence_roots(sg, a) if a in sg.kinds else roots(a, sg.parents)
    rb = evidence_roots(sg, b) if b in sg.kinds else roots(b, sg.parents)
    return not (ra & rb)


def independent_routes(sg: SupportGraph, fact: str) -> list[list[str]]:
    """Group a fact's justifications into clusters that share an origin.

    The number of clusters is the number of independent routes; copies count once.
    """
    js = sorted(sg.needs.get(fact, ()))
    clusters: list[tuple[set[str], set[str]]] = []
    for j in js:
        rs = evidence_roots(sg, j)
        hit = [c for c in clusters if c[1] & rs]
        merged_js, merged_rs = {j}, set(rs)
        for c in hit:
            merged_js |= c[0]
            merged_rs |= c[1]
            clusters.remove(c)
        clusters.append((merged_js, merged_rs))
    return sorted(sorted(c[0]) for c in clusters)


def support_diagnostics(
    graph: ActionGraph,
    recording: RecordingInput | None = None,
    *,
    derived_from: Mapping[str, Iterable[str]] | None = None,
    extra_known_ids: Iterable[str] = (),
) -> list[Diagnostic]:
    """Cycles, dangling references and copied support. Run before replay."""
    sg = build_support_graph(graph, recording, derived_from=derived_from)
    out: list[Diagnostic] = []
    nodes = set(sg.needs)
    edges = [(n, d) for n, ds in sg.needs.items() for d in ds]
    for cyc in find_cycles(nodes, edges):
        out.append(
            diag("SUPPORT_CYCLE", f"circular support among {', '.join(cyc)}", cyc, stage=Stage.validation)
        )
    known = set(sg.kinds) | set(extra_known_ids)
    if sg.known_leaves is not None:
        known |= sg.known_leaves
        known |= {a.id for a in graph.actions} | {e.id for e in graph.entities}
        for j in graph.justifications:
            for ref in [*j.evidence_ids, *j.prerequisite_fact_ids, *j.assumption_ids, *j.contradicting_ids]:
                if ref not in known:
                    out.append(
                        diag(
                            "DANGLING_REF",
                            f"justification {j.id} cites unknown {ref}",
                            [j.id, ref],
                            stage=Stage.validation,
                        )
                    )
    else:
        for j in graph.justifications:
            for ref in [*j.prerequisite_fact_ids, *j.assumption_ids]:
                if ref not in known:
                    out.append(
                        diag(
                            "DANGLING_REF",
                            f"justification {j.id} needs unknown {ref}",
                            [j.id, ref],
                            stage=Stage.validation,
                        )
                    )
    for fd in graph.field_decisions:
        for jid in fd.justification_ids:
            if jid not in sg.kinds:
                out.append(
                    diag(
                        "DANGLING_REF",
                        f"field {fact_id(fd)} cites unknown justification {jid}",
                        [fact_id(fd), jid],
                        stage=Stage.validation,
                    )
                )
    # Several justifications of one fact that rest on one origin are a single route.
    for fd in graph.field_decisions:
        fid = fact_id(fd)
        if len(fd.justification_ids) < 2:
            continue
        routes = independent_routes(sg, fid)
        for r in routes:
            if len(r) > 1:
                shared = set.intersection(*(evidence_roots(sg, j) for j in r)) or set()
                out.append(
                    diag(
                        "SHARED_ORIGIN",
                        f"{fid}: justifications {', '.join(r)} share origin "
                        f"{', '.join(sorted(shared)) or 'via a chain'}; they count as one route",
                        [fid, *r],
                        Severity.warning,
                        stage=Stage.validation,
                    )
                )
    return out


@dataclass
class Invalidation:
    retired_justifications: set[str] = field(default_factory=set)
    reopened_facts: set[str] = field(default_factory=set)
    retired_assumptions: set[str] = field(default_factory=set)
    recheck: set[str] = field(default_factory=set)  # justifications citing a changed item as contradiction
    still_supported: set[str] = field(default_factory=set)

    @property
    def affected(self) -> set[str]:
        return self.retired_justifications | self.reopened_facts | self.retired_assumptions | self.recheck


def invalidation_detail(graph: ActionGraph, changed_ids: Iterable[str]) -> Invalidation:
    """Propagate a change through the support graph (section 30.3).

    A justification is retired when anything it needs is invalid. A fact is reopened only when all
    of its justifications are retired; a fact with an independent surviving route stays supported.
    Assumptions named in ``changed_ids`` are retired, as are assumptions whose every supporting ID
    is invalid. Terminates on cyclic support.
    """
    sg = build_support_graph(graph)
    rev = sg.reverse_index()
    invalid: set[str] = set(changed_ids)
    res = Invalidation()
    for a in graph.assumptions:
        if a.id in invalid:
            res.retired_assumptions.add(a.id)
    queue = sorted(invalid)
    while queue:
        n = queue.pop()
        for user in sorted(rev.get(n, ())):
            if user in invalid:
                continue
            kind = sg.kinds.get(user)
            deps = sg.needs.get(user, set())
            if kind == "justification":
                hit = True  # all prerequisites must hold
            elif kind == "fact" or kind == "assumption":
                hit = bool(deps) and deps <= invalid
            else:
                hit = False
            if hit:
                invalid.add(user)
                queue.append(user)
                {
                    "justification": res.retired_justifications,
                    "fact": res.reopened_facts,
                    "assumption": res.retired_assumptions,
                }[kind].add(user)  # type: ignore[index]
    for j in graph.justifications:
        if j.id not in invalid and set(j.contradicting_ids) & invalid:
            res.recheck.add(j.id)
    for fd in graph.field_decisions:
        fid = fact_id(fd)
        if fid not in invalid and set(fd.justification_ids) & invalid:
            res.still_supported.add(fid)
    return res


def invalidate(graph: ActionGraph, changed_ids: Iterable[str]) -> set[str]:
    """IDs of justifications, assumptions and facts affected by ``changed_ids``.

    Facts that keep an independent surviving justification are *not* included.
    """
    return invalidation_detail(graph, changed_ids).affected
