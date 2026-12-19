"""Temporal synchronization: timeline, indexes, retrieval, verification, review and occurrences.

Public entry points (docs/ARCHITECTURE.md):

- ``retrieve_candidates(recording, claims, context=None) -> list[CandidateAssociation]``
- ``verify_associations(ctx, recording, claims, candidates) -> list[Association]``
- ``run_alignment(ctx, recording, claims, context=None) -> Artifact[AlignmentResult]``
"""

from andaaz.alignment.occurrences import movement_count, propose_occurrences
from andaaz.alignment.retrieval import RetrievalConfig, retrieve, retrieve_candidates
from andaaz.alignment.review import ModelReviewer
from andaaz.alignment.run import align, run_alignment
from andaaz.alignment.verify import VerifyConfig, verify, verify_associations

__all__ = [
    "ModelReviewer",
    "RetrievalConfig",
    "VerifyConfig",
    "align",
    "movement_count",
    "propose_occurrences",
    "retrieve",
    "retrieve_candidates",
    "run_alignment",
    "verify",
    "verify_associations",
]
