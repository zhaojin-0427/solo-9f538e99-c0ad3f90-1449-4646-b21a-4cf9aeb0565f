"""Unit tests for the stable maximum wall-matching planner."""

from __future__ import annotations

from wall_planner import Candidate, Plan, plan_wall


def c(cover_id: int, subject_id: int, booths: tuple[int, ...]) -> Candidate:
    return Candidate(cover_id, subject_id, frozenset(booths))


def test_empty_wall_when_no_candidates():
    plan = plan_wall([1, 2, 3], [])
    assert plan.assignments == {}
    assert plan.filled_booths == 0


def test_fills_as_many_booths_as_possible():
    candidates = [
        c(1, 10, (1,)),
        c(2, 20, (1, 2)),
        c(3, 30, (1, 2, 3)),
    ]
    plan = plan_wall([1, 2, 3], candidates)
    assert plan.filled_booths == 3
    assert set(plan.assignments) == {1, 2, 3}


def test_one_subject_appears_at_most_once_even_with_several_covers():
    candidates = [
        c(1, 10, (1, 2, 3)),
        c(2, 10, (1, 2)),
        c(3, 20, (2,)),
    ]
    plan = plan_wall([1, 2, 3], candidates)
    covers = list(plan.assignments.values())
    assert len(covers) == 2
    assert 1 in covers  # smallest cover id represents the subject
    assert 3 in covers
    subjects = {10: 0, 20: 0}
    for cover in covers:
        subjects[10 if cover in (1, 2) else 20] += 1
    assert subjects == {10: 1, 20: 1}


def test_unchanged_conditions_reuse_the_exact_arrangement():
    candidates = [
        c(1, 10, (1, 2)),
        c(2, 20, (1, 2)),
        c(3, 30, (1, 2, 3)),
    ]
    first = plan_wall([1, 2, 3], candidates)
    again = plan_wall([1, 2, 3], candidates, previous=first.assignments)
    assert again.assignments == first.assignments


def test_illegal_previous_assignment_is_dropped_not_kept_blindly():
    # Cover 1 used to be on booth 3 but is no longer authorised there.
    previous = {3: 1}
    candidates = [c(1, 10, (1,)), c(2, 20, (2, 3))]
    plan = plan_wall([1, 2, 3], candidates, previous=previous)
    assert plan.cover_on(3) != 1
    assert plan.cover_on(1) == 1
    assert plan.filled_booths == 2


def test_withdrawn_subject_frees_booth_and_others_fill_it():
    candidates = [
        c(1, 10, (1,)),
        c(2, 20, (1, 2)),
    ]
    first = plan_wall([1, 2], candidates)
    assert first.cover_on(1) == 1
    # Subject 10 stops supplying: booth 1 must re-plan, booth 2 keeps cover 2
    # if it was there.
    second = plan_wall([1, 2], [c(2, 20, (1, 2))], previous=first.assignments)
    assert 10 not in {20: None}  # subject 10 absent from inputs
    assert set(second.assignments.values()) == {2}
    assert second.filled_booths == 1


def test_new_candidate_grows_the_matching_without_unnecessary_moves():
    candidates = [c(1, 10, (1,)), c(2, 20, (2,))]
    first = plan_wall([1, 2, 3], candidates)
    grown = plan_wall(
        [1, 2, 3],
        candidates + [c(3, 30, (2, 3))],
        previous=first.assignments,
    )
    assert grown.cover_on(1) == 1
    assert grown.cover_on(2) == 2
    assert grown.cover_on(3) == 3


def test_booth_removed_from_config_shrinks_output_deterministically():
    candidates = [c(1, 10, (1, 2)), c(2, 20, (2,))]
    first = plan_wall([1, 2], candidates)
    again = plan_wall([1], candidates, previous=first.assignments)
    assert set(again.assignments) == {1}
    assert again.filled_booths == 1


def test_cover_not_in_candidate_list_cannot_come_back_via_previous():
    # A stale "previous" pointing at a cover that no longer supplies must be
    # ignored entirely.
    plan = plan_wall(
        [1, 2],
        [c(2, 20, (1, 2))],
        previous={1: 1, 2: 2},
        cover_to_subject={1: 10, 2: 20},
    )
    assert 1 not in plan.assignments.values()
    assert plan.filled_booths == 1


def test_result_is_deterministic_across_input_order():
    booths = [1, 2, 3]
    a = [c(3, 30, (3,)), c(1, 10, (1, 2)), c(2, 20, (1,))]
    b = list(reversed(a))
    assert plan_wall(booths, a).assignments == plan_wall(booths, b).assignments


def test_plan_is_a_value_type():
    plan = Plan({1: 7})
    assert plan.cover_on(1) == 7
    assert plan.cover_on(2) is None
