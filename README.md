# Course Waitlist: AI-Assisted Engineering Assessment

Enrollment, drop, and FIFO waitlist promotion for **one** course offering. It's a small Python service with an in-memory store, the fallback the brief allows when no starter project is supplied. There are no third-party runtime dependencies.

**At a glance:** 39 tests · 5 state invariants checked after every write · drop is all-or-nothing even if a dependency fails · **11/11 planted bugs caught** · ruff + mypy clean

## Deliverables
| Deliverable | Location |
|---|---|
| Runnable code | `waitlist/service.py` (service), `waitlist/cli.py` (demo) |
| Automated tests | `tests/test_service.py` (behaviour), `tests/test_reliability.py` (concurrency and random operations) |
| Design specification | [`docs/DESIGN.md`](docs/DESIGN.md) |
| AI prompt & use record | [`docs/AI_USAGE.md`](docs/AI_USAGE.md) |
| Verification evidence | [`docs/VERIFICATION.md`](docs/VERIFICATION.md) (actual command output) |
| Setup / run instructions | below |
| Limitations & follow-up risks | below |

## Setup and run
Requires **Python 3.10+**. The only dependency is pytest, for tests.
```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install pytest

python -m pytest -v                 # 39 tests, under 1 second
python -m waitlist.cli              # walk-through demo, with audit trail
python scripts/mutation_check.py    # plants 11 bugs; confirms tests catch each (~10 s)
```

## Project layout
```
waitlist/service.py        EnrollmentService, Result/Outcome, invariant checker
waitlist/cli.py            demo scenario
tests/test_service.py      acceptance criteria, boundaries, failure injection
tests/test_reliability.py  thread races, random-operation run, non-blocking lookup
scripts/mutation_check.py  proves the tests can fail
docs/                      DESIGN, AI_USAGE, VERIFICATION
```

## Key assumptions (full list in DESIGN §5)
* **Prerequisite:** the learner must have completed every required course. Eligibility is checked at enroll **and again at promotion**.
* **Ineligible at enroll:** rejected and never waitlisted.
* **Ineligible when they reach the front of the queue:** **skipped and removed**, with an audit event, and the next eligible learner is promoted.
* **Duplicates and repeat drops:** a clear `ALREADY_*` or `NOT_REGISTERED` result, with no state change.
* **Dependency failure:** if the prerequisite lookup raises, the error reaches the caller and **nothing changes**, so the request is safe to retry.

## Acceptance criteria → proof
| AC | Requirement | Test(s) |
|---|---|---|
| 1 | Enroll with capacity + prerequisite | `test_enroll_succeeds_when_capacity_remains`, `test_capacity_one_boundary`, `test_prerequisite_failure_is_rejected_not_waitlisted` |
| 2 | Waitlist when full; no duplicates | `test_full_course_waitlists_eligible_learner`, `test_duplicate_enroll_creates_no_duplicate_records`, `test_concurrent_duplicate_requests_create_one_record` |
| 3 | Drop → FIFO promotion | `test_drop_promotes_earliest_waitlisted_learner`, `test_drop_with_empty_waitlist_just_frees_seat`, `test_newcomer_cannot_take_freed_seat_ahead_of_waitlist` |
| 4 | Ineligible never enrolled or promoted; policy applied consistently | `test_ineligible_learner_is_not_waitlisted_even_when_full`, `test_ineligible_head_of_queue_is_skipped_and_removed`, `test_skips_several_ineligible_then_promotes_first_eligible`, `test_all_waitlisted_ineligible_leaves_seat_open_and_queue_empty`, `test_skipped_learner_can_reapply_after_regaining_eligibility` |
| 5 | Invalid requests and repeat drops don't corrupt state | `test_invalid_learner_id_is_rejected_without_state_change` (×4), `test_unknown_learner_cannot_enroll`, `test_repeated_drop_is_safe_and_does_not_double_promote`, `test_drop_of_never_registered_learner`, `test_lookup_failure_during_promotion_changes_nothing`, `test_lookup_failure_during_enroll_changes_nothing` |
| 6 | Coverage + concurrency | all of the above, plus `test_concurrent_enrollment_never_oversells_seats`, `test_concurrent_drop_and_enroll_never_lets_newcomer_jump_queue`, `test_concurrent_mixed_enroll_and_drop_keeps_invariants`, `test_randomized_operations_never_break_invariants`, `test_slow_prerequisite_lookup_does_not_block_other_learners` |
| 7 | AI use recorded and verified | `docs/AI_USAGE.md`, `docs/VERIFICATION.md`, `scripts/mutation_check.py` |

## Limitations and follow-up risks
1. **Single process only.** The lock and the in-memory state don't protect multiple instances, and state is lost on restart. Production needs a database transaction with a row lock (or optimistic versioning) plus a unique `(offering, learner)` constraint. See DESIGN §7.
2. **Promotion lookups run under the lock.** That's correct (the choice of who gets the seat must be consistent), but a slow prerequisite service would slow down drops for that offering. Mitigations: a timeout on the lookup client, or caching eligibility.
3. **The enroll eligibility check can be a few milliseconds old** when the seat is taken, because the lookup happens outside the lock. This is an accepted trade-off (DESIGN §7). Promotion always re-checks.
4. **No notifications.** Promoted or skipped learners aren't told. The audit events are the hook for this.
5. **Skip-and-remove trade-off.** A learner who regains eligibility re-applies at the back of the queue. This needs business confirmation.
6. **The audit trail is in memory and unbounded.** In production it would go to a log or event stream.
7. **Detecting a missing lock is probabilistic.** The race tests rely on a simulated 2 ms write to expose it (caught 20/20 times). With the lock present, correctness doesn't depend on timing.
8. **The invariant self-check is O(n) per write.** That's fine for class sizes. It can be turned off (`check_invariants=False`) for very large offerings.
9. **Not in scope:** capacity changes, drop deadlines, waitlist size limits, priority rules.
