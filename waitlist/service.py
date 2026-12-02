"""Enrollment, drop and FIFO waitlist promotion for ONE course offering.

Design spec: docs/DESIGN.md. Key policies (each one is enforced by tests):

* Prerequisite rule  - a learner is eligible if they have completed every
  course in the offering's `prerequisites` set.
* Enroll             - ineligible learners are REJECTED (never waitlisted).
* Waitlist policy    - SKIP-AND-REMOVE: if the learner at the front of the
  waitlist is no longer eligible when a seat opens, they are removed from the
  waitlist (with an audit event) and the next learner is checked. This avoids
  head-of-line blocking and keeps a seat from being left empty.
* Idempotency        - repeating a request never changes state twice; it
  returns a clear "already" result instead.
* Concurrency        - all state reads and writes happen under one lock per
  offering, so check-then-act sequences are atomic. The (potentially slow)
  prerequisite lookup for `enroll` runs BEFORE the lock is taken, so a slow
  lookup never blocks other learners.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class Outcome(str, Enum):
    ENROLLED = "ENROLLED"
    WAITLISTED = "WAITLISTED"
    ALREADY_ENROLLED = "ALREADY_ENROLLED"
    ALREADY_WAITLISTED = "ALREADY_WAITLISTED"
    PREREQUISITE_NOT_MET = "PREREQUISITE_NOT_MET"
    DROPPED = "DROPPED"
    LEFT_WAITLIST = "LEFT_WAITLIST"
    NOT_REGISTERED = "NOT_REGISTERED"
    INVALID_REQUEST = "INVALID_REQUEST"


SUCCESS = frozenset({Outcome.ENROLLED, Outcome.WAITLISTED,
                     Outcome.DROPPED, Outcome.LEFT_WAITLIST})


@dataclass(frozen=True)
class Result:
    """Every operation returns a Result instead of raising for business errors."""
    outcome: Outcome
    learner_id: str | None
    message: str
    promoted: tuple[str, ...] = ()   # learners promoted as a side effect of a drop
    skipped: tuple[str, ...] = ()    # learners removed from waitlist as ineligible

    @property
    def ok(self) -> bool:
        """True only if state changed as requested."""
        return self.outcome in SUCCESS


@dataclass(frozen=True)
class Event:
    """Audit-trail entry: lets an operator answer 'why did this happen?'."""
    at: datetime
    kind: str
    learner_id: str
    detail: str = ""


class InvariantViolation(AssertionError):
    """Raised if internal state ever becomes inconsistent (should never happen)."""


@dataclass
class CourseOffering:
    offering_id: str
    capacity: int
    prerequisites: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if isinstance(self.capacity, bool) or not isinstance(self.capacity, int) \
                or self.capacity < 1:
            raise ValueError("capacity must be a positive integer")
        self.prerequisites = frozenset(self.prerequisites)


# Look-up for a learner's completed courses. Returns None for an unknown learner.
CompletedCoursesLookup = Callable[[str], Iterable[str] | None]


class EnrollmentService:
    """One instance per course offering. Thread-safe."""

    def __init__(self, offering: CourseOffering,
                 completed_courses: CompletedCoursesLookup,
                 check_invariants: bool = True) -> None:
        self.offering = offering
        self._completed_courses = completed_courses
        self._check = check_invariants
        self._lock = threading.Lock()
        # OrderedDict = ordered set: O(1) membership, insert and delete;
        # iteration is in insertion (FIFO) order. Values are unused.
        self._enrolled: OrderedDict[str, None] = OrderedDict()
        self._waitlist: OrderedDict[str, None] = OrderedDict()  # first = earliest
        self._events: list[Event] = []

    # ------------------------------------------------------------------ API
    def enroll(self, learner_id: str) -> Result:
        if not _is_valid_id(learner_id):
            return _invalid_id()
        # Slow external call made OUTSIDE the lock (one lookup per request).
        completed = self._completed_courses(learner_id)
        if completed is None:
            return Result(Outcome.INVALID_REQUEST, learner_id, "Unknown learner.")
        missing = self.offering.prerequisites - set(completed)

        with self._lock:
            # Duplicate checks first: a repeat request is always a no-op.
            if learner_id in self._enrolled:
                return Result(Outcome.ALREADY_ENROLLED, learner_id,
                              "Learner is already enrolled; no change made.")
            if learner_id in self._waitlist:
                return Result(Outcome.ALREADY_WAITLISTED, learner_id,
                              "Learner is already on the waitlist; no change made.")
            if missing:
                self._log("ENROLL_REJECTED", learner_id, f"missing {sorted(missing)}")
                return Result(Outcome.PREREQUISITE_NOT_MET, learner_id,
                              f"Missing prerequisite(s): {', '.join(sorted(missing))}.")
            if len(self._enrolled) < self.offering.capacity:
                self._take_seat(learner_id)
                self._log("ENROLLED", learner_id)
                result = Result(Outcome.ENROLLED, learner_id, "Enrolled.")
            else:
                self._waitlist[learner_id] = None
                position = len(self._waitlist)
                self._log("WAITLISTED", learner_id, f"position {position}")
                result = Result(Outcome.WAITLISTED, learner_id,
                                f"Course full; waitlisted at position {position}.")
            self._verify()
            return result

    def drop(self, learner_id: str) -> Result:
        """Drop an enrolled learner (frees a seat) or remove a waitlisted learner.

        No prerequisite lookup is needed to drop, so unknown ids simply return
        NOT_REGISTERED.
        """
        if not _is_valid_id(learner_id):
            return _invalid_id()
        with self._lock:
            if self._waitlist.pop(learner_id, _MISSING) is not _MISSING:
                self._log("LEFT_WAITLIST", learner_id)
                self._verify()
                return Result(Outcome.LEFT_WAITLIST, learner_id, "Removed from waitlist.")
            if learner_id not in self._enrolled:
                return Result(Outcome.NOT_REGISTERED, learner_id,
                              "Learner is not enrolled or waitlisted; no change made.")

            # Phase 1 - PLAN (read-only). Eligibility lookups can fail (e.g. a
            # remote timeout); if one raises here, no state has changed yet.
            promote, skipped = self._plan_promotion()

            # Phase 2 - COMMIT (in-memory only; cannot fail part-way).
            # Done under the SAME lock, so no other request can take the freed
            # seat ahead of the waitlist.
            del self._enrolled[learner_id]
            self._log("DROPPED", learner_id)
            for lid, missing in skipped:
                del self._waitlist[lid]
                self._log("SKIPPED_INELIGIBLE", lid, f"missing {sorted(missing)}")
            if promote is not None:
                del self._waitlist[promote]
                self._take_seat(promote)
                self._log("PROMOTED", promote)
            self._verify()
            return Result(Outcome.DROPPED, learner_id, "Dropped; seat released.",
                          promoted=(promote,) if promote is not None else (),
                          skipped=tuple(lid for lid, _ in skipped))

    # ------------------------------------------------------- read-only views
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "offering_id": self.offering.offering_id,
                "capacity": self.offering.capacity,
                "enrolled": list(self._enrolled),
                "waitlist": list(self._waitlist),
                "seats_available": self.offering.capacity - len(self._enrolled),
            }

    @property
    def events(self) -> list[Event]:
        with self._lock:
            return list(self._events)

    # ------------------------------------------------------------ internals
    def _plan_promotion(self) -> tuple[str | None, list[tuple[str, set[str]]]]:
        """Pick who gets the freed seat: FIFO with SKIP-AND-REMOVE.

        Scans the waitlist from the front WITHOUT modifying it. Learners who
        are no longer eligible are collected for removal; the first eligible
        learner is chosen. Eligibility is re-checked here because it may have
        changed while the learner was waiting.

        Only one candidate is needed: invariant I5 guarantees the course is
        full whenever anyone is waiting, so a drop frees exactly one seat.
        """
        skipped: list[tuple[str, set[str]]] = []
        for candidate in self._waitlist:            # front = earliest
            missing = self._missing_prereqs(candidate)
            if missing:
                skipped.append((candidate, missing))
                continue
            return candidate, skipped
        return None, skipped

    def _take_seat(self, learner_id: str) -> None:
        # Single write point for a seat (tests override it to simulate a slow DB).
        self._enrolled[learner_id] = None

    def _missing_prereqs(self, learner_id: str) -> set[str]:
        completed = self._completed_courses(learner_id)
        return set(self.offering.prerequisites) - set(completed or ())

    def _log(self, kind: str, learner_id: str, detail: str = "") -> None:
        self._events.append(Event(datetime.now(timezone.utc), kind, learner_id, detail))

    def _verify(self) -> None:
        """Fail fast if state is ever inconsistent. O(n); can be disabled."""
        if not self._check:
            return
        problems = check_invariants(self.offering.capacity,
                                    list(self._enrolled), list(self._waitlist))
        if problems:
            raise InvariantViolation("; ".join(problems))


_MISSING = object()


def _is_valid_id(learner_id: object) -> bool:
    return isinstance(learner_id, str) and bool(learner_id.strip())


def _invalid_id() -> Result:
    return Result(Outcome.INVALID_REQUEST, None, "learner_id must be a non-empty string.")


def check_invariants(capacity: int, enrolled: list[str], waitlist: list[str]) -> list[str]:
    """Return a list of broken invariants (empty list == healthy).

    Takes plain lists so tests can check state from OUTSIDE the service.
    """
    problems = []
    if len(enrolled) > capacity:
        problems.append(f"I1 over capacity: {len(enrolled)} > {capacity}")
    if len(enrolled) != len(set(enrolled)):
        problems.append("I2 duplicate enrollment records")
    if len(waitlist) != len(set(waitlist)):
        problems.append("I3 duplicate waitlist entries")
    if set(enrolled) & set(waitlist):
        problems.append("I4 learner both enrolled and waitlisted")
    if waitlist and len(enrolled) < capacity:
        problems.append("I5 seat open while learners are waiting")
    return problems
