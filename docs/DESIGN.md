# Design Specification: Course Waitlist (single offering)

## 1. Scope
This covers one course offering: **enroll**, **drop**, and **FIFO waitlist promotion**.
No starter project was supplied, so this follows the brief's fallback: a small Python service with an in-memory store, plus a CLI demo.

Out of scope, as the brief requires: frontend, catalog, payments, identity, multiple terms, a database, deployment, and a configurable policy engine.

## 2. Service boundary

```
        caller (CLI demo / tests / a future HTTP layer)
                          │
                          ▼
  ┌──────────────────────────────────────────────────┐
  │ EnrollmentService   (one instance per offering)  │
  │   enroll(learner_id) -> Result                   │
  │   drop(learner_id)   -> Result                   │
  │   snapshot()         -> dict   (read-only copy)  │
  │   events             -> list[Event] (audit trail)│
  └────────────────────────┬─────────────────────────┘
                           │ completed_courses(learner_id)
                           ▼
        Prerequisite lookup: an injected function.
        Returns the learner's completed courses, or None = unknown learner.
```

**Why inject the lookup?** The service shouldn't know where learner records live. Tests pass a dictionary. Production would pass a client for the real learner-records system. Injection also lets tests simulate a slow or failing dependency.

## 3. Data structures and rationale

| State | Structure | Why |
|---|---|---|
| Enrolled learners | `OrderedDict[str, None]` (an ordered set) | O(1) membership check, insert, and delete. Keeps enrollment order for readable output. |
| Waitlist | `OrderedDict[str, None]` (first entry = earliest) | O(1) "already waiting?" check and O(1) removal from any position, which the "leave waitlist" and "skip ineligible" cases need. Iteration order is FIFO. |
| Audit trail | `list[Event]` | Append-only timeline: who, what, when (UTC), and why. |

The first draft used `deque` + `list`. Membership checks and mid-queue removal were O(n) there, and order was tracked in two places. The `OrderedDict` version gives each piece of state a single source of truth.

Every call returns a **`Result`**: an `Outcome` enum, a readable message, and any `promoted`/`skipped` learners. Business errors are **returned, not raised**, so a caller can't miss them by forgetting a `try`.

| Outcome | Meaning | State changed? |
|---|---|---|
| `ENROLLED` | seat taken | yes |
| `WAITLISTED` | course full; added to the end of the queue | yes |
| `ALREADY_ENROLLED` / `ALREADY_WAITLISTED` | duplicate request | **no** |
| `PREREQUISITE_NOT_MET` | ineligible | **no** (rejection is logged) |
| `DROPPED` | seat released, plus any promotion | yes |
| `LEFT_WAITLIST` | a waitlisted learner withdrew | yes |
| `NOT_REGISTERED` | drop for someone not enrolled or waitlisted, including a repeat drop | **no** |
| `INVALID_REQUEST` | blank or non-string id, or unknown learner (enroll) | **no** |

## 4. Workflows

### Enroll
```
enroll(id)
  ├─ id blank / not a string? ──────────────────────► INVALID_REQUEST
  ├─ lookup completed courses   (OUTSIDE the lock)
  │     └─ None (unknown)? ─────────────────────────► INVALID_REQUEST
  └─ acquire lock
       ├─ already enrolled? ────────────────────────► ALREADY_ENROLLED   (no-op)
       ├─ already waitlisted? ──────────────────────► ALREADY_WAITLISTED (no-op)
       ├─ missing prerequisite? ────────────────────► PREREQUISITE_NOT_MET
       ├─ seat free?  → take seat ──────────────────► ENROLLED
       └─ else        → append to waitlist ─────────► WAITLISTED (position N)
       check invariants, release lock
```
Duplicate checks run **before** the prerequisite check. A repeat request is always reported as a harmless no-op, even if the learner's eligibility has since changed.

### Drop (with FIFO promotion)
```
drop(id)
  ├─ id blank / not a string? ──────────────────────► INVALID_REQUEST
  └─ acquire lock
       ├─ on waitlist? → remove ────────────────────► LEFT_WAITLIST (no seat freed)
       ├─ not enrolled? ────────────────────────────► NOT_REGISTERED (no-op)
       ├─ PHASE 1 · PLAN   (read-only)
       │     scan waitlist from the front:
       │       ineligible → add to "skip" list, keep scanning
       │       eligible   → this is the promotee, stop
       ├─ PHASE 2 · COMMIT (in-memory only, cannot fail part-way)
       │     remove dropper → remove skipped → seat promotee
       └─ check invariants, release lock ───────────► DROPPED (+ promoted, skipped)
```

**Why plan, then commit?** The eligibility lookups in Phase 1 can fail, for example on a remote timeout. The first version removed learners while it was still looking them up. A failing lookup left the dropper gone, a waitlisted learner lost, and an empty seat that a newcomer could take. Now a failure in Phase 1 leaves state **exactly** as it was, and the caller can retry. This is tested and covered by planted bug M11.

**Why only one promotion per drop?** Invariant I5 means that whenever anyone is waiting, the course is full. A drop therefore frees exactly one seat.

## 5. Prerequisite evaluation and policies (assumptions)
1. **Rule:** eligible = has completed *every* course in `prerequisites`. An empty set means anyone is eligible.
2. **Checked twice:** at enroll time, and again at promotion time, because eligibility can change while a learner waits (for example, a grade correction).
3. **Ineligible at enroll:** rejected and **never waitlisted**. A waitlist place should mean "will get the next seat".
4. **Ineligible at the front of the queue: SKIP-AND-REMOVE.** The learner is removed from the waitlist with a `SKIPPED_INELIGIBLE` audit event, and the next learner is considered.
   * *Alternative rejected: skip-but-retain.* The learner would hold a place they can't use, be re-checked on every drop, and make "position N" messages misleading. Planted bug M8 shows the tests would catch an accidental switch to that policy.
   * *Trade-off:* someone who regains eligibility must re-apply and goes to the back of the queue. The audit event is the hook for notifying them.
5. **Unknown learner:** if a waitlisted learner's record disappears (the lookup returns `None`), they're treated as ineligible at promotion and skipped. `enroll` returns `INVALID_REQUEST` for an unknown learner. `drop` returns `NOT_REGISTERED`, because dropping someone who isn't registered is harmless and needs no lookup.
6. **Learner ids are exact strings.** They aren't trimmed or case-folded; identity normalisation belongs to the identity system.
7. **Capacity** is a fixed positive integer. `0`, negatives, floats, and `True` are rejected.

## 6. State invariants
Checked after **every** write by `check_invariants()`, a pure function. The tests also call it on state taken from outside the service.

| ID | Invariant | Protects against |
|---|---|---|
| I1 | enrolled count ≤ capacity | overselling |
| I2 | no duplicate enrollment records | double-booking |
| I3 | no duplicate waitlist entries | queue duplicates |
| I4 | nobody is both enrolled and waitlisted | inconsistent status |
| I5 | no free seat while someone is waiting | stranded seats, queue-jumping |

I2 and I3 can't currently be broken, because dictionary keys are unique. They are kept as cheap guards in case the storage changes, for example to a list or a database.

If a check fails, the service raises `InvariantViolation` immediately. Fail-fast means a bug surfaces at the exact operation that caused it, rather than being found later as a wrong count. The check is O(n) and can be turned off with `check_invariants=False` for very large classes.

## 7. Concurrency strategy
* **One `threading.Lock` per offering.** Every read and write of enrollment state happens under it, so check-then-act sequences ("is a seat free? → take it") are atomic. Two requests can't both take the last seat.
* **Drop and promotion share one critical section**, so a concurrent enroll can't take the freed seat ahead of the waitlist (tested).
* **The enroll lookup runs before the lock is taken.** One slow lookup doesn't block every other learner (deterministic test, planted bug M10).
  *Trade-off:* the eligibility answer may be milliseconds old when the seat is taken. That's acceptable, because any answer from an external system is a point-in-time read. Promotion lookups do run under the lock, because the choice of who gets the seat must be consistent.

**In-process lock vs. multiple instances.** This lock only protects one Python process. If the service ran as several instances, each would have its own lock and memory, and overselling would become possible again. The production equivalent is:
1. **Database row lock:** `SELECT … FROM offering WHERE id = ? FOR UPDATE`, then do the same checks inside one transaction. Alternatively, use optimistic locking with a `version` column and retry on conflict.
2. **A unique constraint** on `(offering_id, learner_id)` as a second line of defence against duplicates.
3. **A waitlist position column** with an index, so the "earliest eligible" query stays FIFO.

The plan-then-commit structure maps directly onto a transaction: plan, then write, then commit.

## 8. Persistence assumptions
State is in memory and lost on restart, as the brief allows. The service owns all writes through a single write point, `_take_seat`, and has no hidden global state. That keeps moving the state to a repository or database a local change.

## 9. Failure handling

| Failure | Behaviour |
|---|---|
| Invalid input (blank, `None`, non-string) | `INVALID_REQUEST`; no lookup, no state change |
| Unknown learner | enroll: `INVALID_REQUEST`; drop: `NOT_REGISTERED` |
| Duplicate enroll or repeat drop | "already…" or `NOT_REGISTERED`; no state change, no audit event |
| Prerequisite lookup raises (enroll) | Exception reaches the caller; nothing changed |
| Prerequisite lookup raises (promotion) | Exception reaches the caller; **drop not applied**; safe to retry |
| Internal bug breaks an invariant | `InvariantViolation` raised immediately |

Dependency failures are raised, not turned into a `Result`, on purpose. Reporting "you're not eligible" when the truth is "we couldn't check" would be wrong. The caller decides whether to retry or show an error.

## 10. Observability
Each state change appends an `Event`: `ENROLLED`, `WAITLISTED`, `ENROLL_REJECTED`, `DROPPED`, `LEFT_WAITLIST`, `SKIPPED_INELIGIBLE`, `PROMOTED`. Each has a UTC timestamp and a reason. No-op requests log nothing. In production these events would feed metrics (waitlist depth, promotions, skips, rejections) and support tickets ("why didn't I get the seat?"). An `InvariantViolation` would trigger an alert.

## 11. Testing strategy
* **Behaviour tests** (`tests/test_service.py`): every acceptance criterion, plus boundaries (capacity 1, exactly full), policy edge cases (several learners skipped, re-applying after a skip), failure injection, and audit-trail content.
* **Reliability tests** (`tests/test_reliability.py`):
  * a 50-thread race for 10 seats, and 20 concurrent duplicate clicks
  * drop vs. newcomer race, repeated 50 times
  * 2,000 concurrent mixed operations, and a seeded 5,000-step random sequence with invariants checked after every step
  * a deterministic, event-based proof that a slow lookup doesn't block other learners
* **Mutation check** (`scripts/mutation_check.py`): plants 11 realistic bugs in a temporary copy of the code and confirms each one makes the suite fail.

**Honest note on the race tests.** With the lock in place, they pass for any thread timing, because the lock guarantees the result. *Detecting a missing lock* is probabilistic: CPython's GIL hides the race unless there is a delay between check and write. The tests therefore simulate a 2 ms database write (`SlowWriteService`). With the lock removed, the suite failed 20 out of 20 times.
