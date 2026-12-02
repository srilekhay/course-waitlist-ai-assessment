"""Tiny CLI demo:  python -m waitlist.cli

Walks through the full lifecycle on an in-memory store and prints the
result of every step plus the audit trail.
"""
from .service import CourseOffering, EnrollmentService

LEARNERS = {
    "alice": {"PY101"}, "bob": {"PY101"}, "carol": set(),
    "dave": {"PY101"}, "erin": {"PY101"},
}


def main() -> None:
    learners = {lid: set(done) for lid, done in LEARNERS.items()}  # local copy
    svc = EnrollmentService(CourseOffering("PY201-2027S", capacity=2,
                                           prerequisites=frozenset({"PY101"})),
                            completed_courses=learners.get)
    steps = [
        ("enroll", "alice"), ("enroll", "bob"),      # fills the 2 seats
        ("enroll", "carol"),                         # prereq missing -> rejected
        ("enroll", "dave"), ("enroll", "erin"),      # waitlisted 1, 2
        ("enroll", "dave"),                          # duplicate -> no change
        ("enroll", "zoe"),                           # unknown learner
    ]
    for op, who in steps:
        _show(op, who, getattr(svc, op)(who))

    learners["dave"] = set()  # dave's prerequisite is revoked while waiting
    for op, who in [("drop", "alice"), ("drop", "alice")]:
        _show(op, who, getattr(svc, op)(who))

    print("\nFinal state:", svc.snapshot())
    print("\nAudit trail:")
    for e in svc.events:
        print(f"  {e.at:%H:%M:%S.%f}  {e.kind:<20} {e.learner_id:<6} {e.detail}")


def _show(op: str, who: str, r) -> None:
    extra = ""
    if r.promoted or r.skipped:
        extra = f"  promoted={list(r.promoted)} skipped={list(r.skipped)}"
    print(f"{op:>6} {who:<6} -> {r.outcome.value:<22} {r.message}{extra}")


if __name__ == "__main__":
    main()
