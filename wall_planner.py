"""Stable maximum matching between published covers and fixed wall booths.

The wall is a bipartite assignment problem:

* the left side is every *candidate* cover that currently supplies an image
  (published link still valid under the current consent state) and is marked
  as allowed on at least one booth;
* the right side is the fixed set of booth positions (numbered 1..N);
* an edge exists when the editor authorised that cover for that booth.

Two covers share a *subject* when they were published for the same person
box.  A valid wall never shows one subject twice, so the planner first
collapses covers per subject, then runs a maximum bipartite matching.

Stability ("the arrangement is reused while the conditions are unchanged")
is achieved by seeding the matching with the previous arrangement and by
processing booths and subjects in a fixed order with a deterministic Kuhn
augmentation: a seeded assignment is only displaced when an augmentation
needs it, and unchanged inputs therefore reproduce the exact same output.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence


@dataclass(frozen=True)
class Candidate:
    """One cover that may appear on the wall."""

    cover_id: int
    subject_id: int
    booths: frozenset[int]


@dataclass(frozen=True)
class Plan:
    """The resolved arrangement.

    ``assignments`` maps booth index -> cover id; booths absent from the
    mapping are deliberately left empty.
    """

    assignments: dict[int, int]

    @property
    def filled_booths(self) -> int:
        return len(self.assignments)

    def cover_on(self, booth: int) -> int | None:
        return self.assignments.get(booth)


def plan_wall(
    booths: Sequence[int],
    candidates: Iterable[Candidate],
    previous: Mapping[int, int] | None = None,
    cover_to_subject: Mapping[int, int] | None = None,
) -> Plan:
    """Fill as many booths as possible, keeping the previous arrangement.

    Parameters
    ----------
    booths:
        Fixed booth indices, in display order.
    candidates:
        Currently supplyable covers with their authorised booth sets.
    previous:
        The last persisted ``booth -> cover`` arrangement.  Assignments that
        are still legal are preserved whenever doing so does not reduce the
        total number of filled booths.
    cover_to_subject:
        Optional cover -> subject map used to validate *previous*; normally
        derivable from ``candidates``.
    """
    booth_list = sorted(dict.fromkeys(booths))
    previous = dict(previous or {})

    # One representative cover per subject: a subject appears at most once.
    # Deterministic choice: smallest cover id wins.
    by_subject: dict[int, Candidate] = {}
    for cand in sorted(candidates, key=lambda c: c.cover_id):
        allowed = frozenset(b for b in cand.booths if b in set(booth_list))
        if not allowed:
            continue
        kept = by_subject.get(cand.subject_id)
        if kept is None or cand.cover_id < kept.cover_id:
            by_subject[cand.subject_id] = Candidate(
                cand.cover_id, cand.subject_id, allowed
            )

    cover_subject = {c.cover_id: c.subject_id for c in by_subject.values()}
    if cover_to_subject:
        cover_subject.update(cover_to_subject)

    # Seed with the previous arrangement, keeping only currently legal edges.
    # ``match_booth[booth]`` is the cover shown there; ``matched_cover`` is
    # the reverse index and also records which subjects are already used.
    match_booth: dict[int, int] = {}
    used_covers: set[int] = set()
    used_subjects: set[int] = set()
    for booth in booth_list:
        cover = previous.get(booth)
        if cover is None or cover not in cover_subject:
            continue
        subject = cover_subject[cover]
        chosen = by_subject.get(subject)
        if (
            chosen is not None
            and chosen.cover_id == cover
            and booth in chosen.booths
            and cover not in used_covers
            and subject not in used_subjects
        ):
            match_booth[booth] = cover
            used_covers.add(cover)
            used_subjects.add(subject)

    ordered_subjects = sorted(by_subject)

    def augment(subject: int, seen_booths: set[int]) -> bool:
        """Kuhn augmenting path starting from one unmatched subject."""
        candidate = by_subject[subject]
        for booth in booth_list:
            if booth in seen_booths or booth not in candidate.booths:
                continue
            seen_booths.add(booth)
            occupant = match_booth.get(booth)
            if occupant is None:
                match_booth[booth] = candidate.cover_id
                return True
            occupant_subject = cover_subject[occupant]
            if augment(occupant_subject, seen_booths):
                match_booth[booth] = candidate.cover_id
                return True
        return False

    # Unmatched subjects first; already-seeded subjects never need to move
    # unless displaced through an augmenting path.  Fixed order keeps the
    # result deterministic and the seeded arrangement sticky.
    for subject in ordered_subjects:
        if subject in used_subjects:
            continue
        augment(subject, set())

    return Plan(assignments=dict(sorted(match_booth.items())))
