"""Behaviour tests. Each test names the acceptance criterion (AC) it proves."""
import pytest

from waitlist import CourseOffering, EnrollmentService, Outcome

PREREQ = "PY101"


@pytest.fixture
def learners():
    # Mutable so a test can revoke a prerequisite while a learner is waiting.
    return {f"L{i}": {PREREQ} for i in range(1, 8)} | {"noprereq": set()}


def make(learners, capacity=2):
    return EnrollmentService(CourseOffering("PY201", capacity, {PREREQ}), learners.get)


# AC1 - available capacity ------------------------------------------------
def test_enroll_succeeds_when_capacity_remains(learners):
    svc = make(learners)
    r = svc.enroll("L1")
    assert r.outcome is Outcome.ENROLLED and r.ok
    assert svc.snapshot()["enrolled"] == ["L1"]
    assert svc.snapshot()["seats_available"] == 1


# AC1 / AC4 - prerequisite failure -----------------------------------------
def test_prerequisite_failure_is_rejected_not_waitlisted(learners):
    svc = make(learners)
    r = svc.enroll("noprereq")
    assert r.outcome is Outcome.PREREQUISITE_NOT_MET
    assert "PY101" in r.message
    assert svc.snapshot()["enrolled"] == [] and svc.snapshot()["waitlist"] == []


def test_ineligible_learner_is_not_waitlisted_even_when_full(learners):
    svc = make(learners, capacity=1)
    svc.enroll("L1")
    assert svc.enroll("noprereq").outcome is Outcome.PREREQUISITE_NOT_MET
    assert svc.snapshot()["waitlist"] == []


# AC2 - full capacity + duplicates -----------------------------------------
def test_full_course_waitlists_eligible_learner(learners):
    svc = make(learners)
    svc.enroll("L1"); svc.enroll("L2")
    r = svc.enroll("L3")
    assert r.outcome is Outcome.WAITLISTED and "position 1" in r.message
    assert svc.snapshot()["waitlist"] == ["L3"]
    assert svc.enroll("L4").message.endswith("position 2.")


def test_duplicate_enroll_creates_no_duplicate_records(learners):
    svc = make(learners)
    svc.enroll("L1")
    assert svc.enroll("L1").outcome is Outcome.ALREADY_ENROLLED
    svc.enroll("L2"); svc.enroll("L3")
    assert svc.enroll("L3").outcome is Outcome.ALREADY_WAITLISTED
    snap = svc.snapshot()
    assert snap["enrolled"] == ["L1", "L2"] and snap["waitlist"] == ["L3"]


# AC3 - FIFO promotion ------------------------------------------------------
def test_drop_promotes_earliest_waitlisted_learner(learners):
    svc = make(learners)
    for l in ["L1", "L2", "L3", "L4", "L5"]:
        svc.enroll(l)
    r = svc.drop("L1")
    assert r.outcome is Outcome.DROPPED and r.promoted == ("L3",)
    assert svc.snapshot()["waitlist"] == ["L4", "L5"]
    svc.drop("L2")
    assert svc.snapshot()["enrolled"] == ["L3", "L4"]
    assert svc.snapshot()["waitlist"] == ["L5"]


def test_drop_with_empty_waitlist_just_frees_seat(learners):
    svc = make(learners)
    svc.enroll("L1")
    r = svc.drop("L1")
    assert r.promoted == () and svc.snapshot()["seats_available"] == 2


# AC4 - documented SKIP-AND-REMOVE policy -----------------------------------
def test_ineligible_head_of_queue_is_skipped_and_removed(learners):
    svc = make(learners, capacity=1)
    for l in ["L1", "L2", "L3"]:
        svc.enroll(l)
    learners["L2"] = set()                     # L2 loses prerequisite while waiting
    r = svc.drop("L1")
    assert r.skipped == ("L2",) and r.promoted == ("L3",)
    snap = svc.snapshot()
    assert snap["enrolled"] == ["L3"] and snap["waitlist"] == []
    assert any(e.kind == "SKIPPED_INELIGIBLE" and e.learner_id == "L2" for e in svc.events)


def test_all_waitlisted_ineligible_leaves_seat_open_and_queue_empty(learners):
    svc = make(learners, capacity=1)
    for l in ["L1", "L2", "L3"]:
        svc.enroll(l)
    learners["L2"] = set(); learners["L3"] = set()
    r = svc.drop("L1")
    assert r.promoted == () and r.skipped == ("L2", "L3")
    snap = svc.snapshot()
    assert snap["enrolled"] == [] and snap["waitlist"] == []
    assert snap["seats_available"] == 1


def test_skipped_learner_can_reapply_after_regaining_eligibility(learners):
    svc = make(learners, capacity=1)
    svc.enroll("L1"); svc.enroll("L2")
    learners["L2"] = set()
    svc.drop("L1")
    learners["L2"] = {PREREQ}
    assert svc.enroll("L2").outcome is Outcome.ENROLLED


# AC5 - invalid requests and repeated drops ---------------------------------
@pytest.mark.parametrize("bad", ["", "   ", None, 42])
def test_invalid_learner_id_is_rejected_without_state_change(learners, bad):
    svc = make(learners)
    svc.enroll("L1")
    before = svc.snapshot()
    assert svc.enroll(bad).outcome is Outcome.INVALID_REQUEST
    assert svc.drop(bad).outcome is Outcome.INVALID_REQUEST
    assert svc.snapshot() == before


def test_unknown_learner_cannot_enroll(learners):
    svc = make(learners)
    assert svc.enroll("ghost").outcome is Outcome.INVALID_REQUEST
    assert svc.snapshot()["enrolled"] == []


def test_repeated_drop_is_safe_and_does_not_double_promote(learners):
    svc = make(learners, capacity=1)
    for l in ["L1", "L2", "L3"]:
        svc.enroll(l)
    assert svc.drop("L1").promoted == ("L2",)
    again = svc.drop("L1")
    assert again.outcome is Outcome.NOT_REGISTERED and again.promoted == ()
    snap = svc.snapshot()
    assert snap["enrolled"] == ["L2"] and snap["waitlist"] == ["L3"]


def test_drop_of_never_registered_learner(learners):
    svc = make(learners)
    assert svc.drop("L7").outcome is Outcome.NOT_REGISTERED


def test_waitlisted_learner_can_leave_waitlist(learners):
    svc = make(learners, capacity=1)
    for l in ["L1", "L2", "L3"]:
        svc.enroll(l)
    assert svc.drop("L2").outcome is Outcome.LEFT_WAITLIST
    assert svc.drop("L1").promoted == ("L3",)


@pytest.mark.parametrize("cap", [0, -1, 1.5, True, "2"])
def test_invalid_capacity_is_rejected(cap):
    with pytest.raises(ValueError):
        CourseOffering("X", cap)


def test_drop_does_not_need_prerequisite_lookup(learners):
    calls = []
    svc = EnrollmentService(CourseOffering("C", 1),
                            lambda lid: calls.append(lid) or learners.get(lid))
    svc.enroll("L1")
    calls.clear()
    svc.drop("L1")                 # empty waitlist -> no lookups at all
    svc.drop("ghost")
    assert calls == []


def test_audit_trail_explains_every_state_change(learners):
    svc = make(learners, capacity=1)
    svc.enroll("L1"); svc.enroll("L2"); svc.enroll("L3"); svc.enroll("noprereq")
    learners["L2"] = set()
    svc.drop("L1")
    svc.enroll("L1")                # L1 re-applies after dropping -> back of queue
    kinds = [(e.kind, e.learner_id) for e in svc.events]
    assert kinds == [
        ("ENROLLED", "L1"), ("WAITLISTED", "L2"), ("WAITLISTED", "L3"),
        ("ENROLL_REJECTED", "noprereq"), ("DROPPED", "L1"),
        ("SKIPPED_INELIGIBLE", "L2"), ("PROMOTED", "L3"), ("WAITLISTED", "L1"),
    ]
    assert all(e.at.tzinfo is not None for e in svc.events)   # UTC timestamps


def test_no_op_requests_do_not_write_audit_events(learners):
    svc = make(learners)
    svc.enroll("L1")
    n = len(svc.events)
    svc.enroll("L1"); svc.drop("L5"); svc.enroll(""); svc.enroll("ghost")
    assert len(svc.events) == n


# Failure handling - a failing prerequisite service must not corrupt state ---
class LookupDown(Exception):
    pass


def test_lookup_failure_during_promotion_changes_nothing(learners):
    svc = make(learners, capacity=1)
    for lid in ["L1", "L2", "L3"]:
        svc.enroll(lid)
    before, events_before = svc.snapshot(), len(svc.events)

    def broken(lid):
        raise LookupDown("prerequisite service timeout")
    svc._completed_courses = broken          # simulate the dependency failing

    with pytest.raises(LookupDown):
        svc.drop("L1")
    assert svc.snapshot() == before          # L1 still enrolled, nobody lost
    assert len(svc.events) == events_before

    svc._completed_courses = learners.get    # dependency recovers -> retry works
    assert svc.drop("L1").promoted == ("L2",)


def test_lookup_failure_during_enroll_changes_nothing(learners):
    def broken(lid):
        raise LookupDown("timeout")
    svc = EnrollmentService(CourseOffering("C", 1), broken)
    with pytest.raises(LookupDown):
        svc.enroll("L1")
    assert svc.snapshot()["enrolled"] == [] and svc.events == []


# Boundaries ---------------------------------------------------------------
def test_capacity_one_boundary(learners):
    svc = make(learners, capacity=1)
    assert svc.enroll("L1").outcome is Outcome.ENROLLED
    assert svc.enroll("L2").outcome is Outcome.WAITLISTED     # exactly at capacity
    assert svc.snapshot()["seats_available"] == 0


def test_skips_several_ineligible_then_promotes_first_eligible(learners):
    svc = make(learners, capacity=1)
    for lid in ["L1", "L2", "L3", "L4", "L5"]:
        svc.enroll(lid)
    learners["L2"] = set(); learners["L3"] = set()
    r = svc.drop("L1")
    assert r.skipped == ("L2", "L3") and r.promoted == ("L4",)
    assert svc.snapshot()["waitlist"] == ["L5"]


def test_newcomer_cannot_take_freed_seat_ahead_of_waitlist(learners):
    svc = make(learners, capacity=1)
    svc.enroll("L1"); svc.enroll("L2")
    svc.drop("L1")
    assert svc.enroll("L3").outcome is Outcome.WAITLISTED
    assert svc.snapshot()["enrolled"] == ["L2"]


def test_ids_are_exact_not_normalised(learners):
    learners[" L1"] = {PREREQ}
    svc = make(learners)
    svc.enroll("L1")
    assert svc.enroll(" L1").outcome is Outcome.ENROLLED     # documented assumption
