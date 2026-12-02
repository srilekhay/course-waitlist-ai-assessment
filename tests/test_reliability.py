"""Reliability tests: concurrency (AC6) and randomized invariant checking.

These go beyond the example-based tests: they hammer the service with many
threads / thousands of random operations and assert that the five state
invariants (see docs/DESIGN.md) are never broken.
"""
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from waitlist import CourseOffering, EnrollmentService, Outcome, check_invariants


def slow_lookup(table, delay=0.002):
    """Simulates a remote prerequisite service (realistic latency)."""
    def lookup(lid):
        time.sleep(delay)
        return table.get(lid)
    return lookup


class SlowWriteService(EnrollmentService):
    """Simulates a slow persistence write between 'seat check' and 'seat taken'.

    Why this exists: in CPython the GIL makes `check + add` effectively atomic,
    so with NO lock the race tests still passed (found by deleting the lock on
    purpose - see docs/AI_USAGE.md). A real database write has latency; this
    delay reproduces that window so a missing lock is caught (20/20 runs).
    With the lock present the result is correct regardless of timing.
    """
    def _take_seat(self, learner_id):
        time.sleep(0.002)
        super()._take_seat(learner_id)


def _state(svc):
    s = svc.snapshot()
    return s["capacity"], s["enrolled"], s["waitlist"]


def test_concurrent_enrollment_never_oversells_seats():
    """50 learners race for 10 seats at the same instant."""
    learners = {f"L{i}": set() for i in range(50)}
    svc = SlowWriteService(CourseOffering("C", capacity=10), slow_lookup(learners),
                            check_invariants=False)  # let the test, not the
    # self-check, observe the outcome
    start = threading.Barrier(50)

    def go(lid):
        start.wait()                 # release all threads together
        return svc.enroll(lid).outcome

    with ThreadPoolExecutor(max_workers=50) as pool:
        outcomes = list(pool.map(go, learners))

    assert outcomes.count(Outcome.ENROLLED) == 10
    assert outcomes.count(Outcome.WAITLISTED) == 40
    assert check_invariants(*_state(svc)) == []


def test_concurrent_duplicate_requests_create_one_record():
    """The same learner double-clicks 20 times concurrently."""
    svc = SlowWriteService(CourseOffering("C", capacity=5),
                           slow_lookup({"L1": set()}), check_invariants=False)
    start = threading.Barrier(20)

    def go(_):
        start.wait()
        return svc.enroll("L1").outcome

    with ThreadPoolExecutor(max_workers=20) as pool:
        outcomes = list(pool.map(go, range(20)))

    assert outcomes.count(Outcome.ENROLLED) == 1
    assert outcomes.count(Outcome.ALREADY_ENROLLED) == 19
    assert svc.snapshot()["enrolled"] == ["L1"]


def test_concurrent_mixed_enroll_and_drop_keeps_invariants():
    learners = {f"L{i}": set() for i in range(40)}
    svc = EnrollmentService(CourseOffering("C", capacity=5), learners.get)
    rng = random.Random(7)
    ops = [(rng.choice(["enroll", "drop"]), rng.choice(list(learners)))
           for _ in range(2000)]
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda op: getattr(svc, op[0])(op[1]), ops))
    assert check_invariants(*_state(svc)) == []


def test_randomized_operations_never_break_invariants():
    """Seeded fuzz: 5,000 random enroll/drop/revoke/restore actions.

    The service also self-checks after every write (raises InvariantViolation),
    so any bug surfaces at the exact operation that caused it.
    """
    rng = random.Random(2026)
    learners = {f"L{i}": {"PRE"} for i in range(25)}
    svc = EnrollmentService(CourseOffering("C", 4, {"PRE"}), learners.get)
    for _ in range(5000):
        lid = rng.choice(list(learners))
        action = rng.random()
        if action < 0.45:
            svc.enroll(lid)
        elif action < 0.85:
            svc.drop(lid)
        elif action < 0.93:
            learners[lid] = set()          # prerequisite revoked
        else:
            learners[lid] = {"PRE"}        # prerequisite restored
        assert check_invariants(*_state(svc)) == []


def test_slow_prerequisite_lookup_does_not_block_other_learners():
    """Efficiency: enroll's prerequisite lookup runs OUTSIDE the lock.

    Deterministic (no sleeps): learner 'slow' is frozen inside its lookup.
    While it is frozen, learner 'fast' must still complete. If the lookup were
    inside the lock, 'fast' would be blocked and the join below would time out.
    """
    slow_in_lookup = threading.Event()
    release_slow = threading.Event()

    def lookup(lid):
        if lid == "slow":
            slow_in_lookup.set()
            release_slow.wait(timeout=10)
        return set()

    svc = EnrollmentService(CourseOffering("C", capacity=5), lookup)
    slow = threading.Thread(target=svc.enroll, args=("slow",))
    slow.start()
    assert slow_in_lookup.wait(timeout=5)

    fast = threading.Thread(target=svc.enroll, args=("fast",))
    fast.start()
    fast.join(timeout=2)
    fast_finished = not fast.is_alive()
    release_slow.set()                 # always unblock before asserting
    slow.join(timeout=5)
    fast.join(timeout=5)

    assert fast_finished, "a slow lookup blocked another learner"
    assert svc.snapshot()["enrolled"] == ["fast", "slow"]


def test_invariant_checker_detects_each_violation():
    """Proves the checker itself works (a test for the safety net)."""
    assert any("I1" in p for p in check_invariants(1, ["a", "b"], []))
    assert any("I2" in p for p in check_invariants(3, ["a", "a"], []))
    assert any("I3" in p for p in check_invariants(1, ["a"], ["b", "b"]))
    assert any("I4" in p for p in check_invariants(1, ["a"], ["a"]))
    assert any("I5" in p for p in check_invariants(2, ["a"], ["b"]))
    assert check_invariants(2, ["a", "b"], ["c"]) == []


def test_concurrent_drop_and_enroll_never_lets_newcomer_jump_queue():
    """Drop of L1 races enroll of newcomer L3. Whichever runs first, the
    waitlisted L2 must get the seat and L3 must end up waiting."""
    for _ in range(50):
        learners = {"L1": set(), "L2": set(), "L3": set()}
        svc = SlowWriteService(CourseOffering("C", capacity=1), learners.get)
        svc.enroll("L1"); svc.enroll("L2")
        start = threading.Barrier(2)

        def run(op, lid, svc=svc, start=start):
            start.wait()
            return getattr(svc, op)(lid)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run, ["drop", "enroll"], ["L1", "L3"]))
        assert svc.snapshot()["enrolled"] == ["L2"]
        assert svc.snapshot()["waitlist"] == ["L3"]
