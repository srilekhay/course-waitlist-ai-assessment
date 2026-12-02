# AI Prompt & Use Record

**AI tool:** Claude (Anthropic), used in a chat workspace that can run code. Claude wrote and ran code and tests in a sandbox.
**Ownership:** AI was used for design drafting, implementation, test generation, and code review. I directed the work and own the result. Every claim below about a test or check passing comes from a command that was actually run. The output is reproduced in `docs/VERIFICATION.md`.
**Data hygiene:** no credentials, secrets, or confidential employer data went into prompts.

The record is split into **Round 1, initial build** (existing evidence), **Round 2, independent review** (later work), and **my own verification**.

---

## Round 1: Initial build

### Prompt 1.1
> "This is my Charles Schwab assessment, the first round of it. Many people are given the same assessment. I want to stand out in this. I attached my resume and JD. Make it simple and understandable but yet standout."
> *(Attached: the assessment brief PDF, the job description, and my resume.)*

*Hindsight:* the resume wasn't needed for an engineering task. Next time I would share only the brief.

### What Claude did
| Activity | Output |
|---|---|
| Read the brief and identified ambiguities | Proposed policies: reject ineligible learners at enroll; **skip-and-remove** an ineligible learner at the front of the queue; idempotent duplicates; `NOT_REGISTERED` for repeat drops |
| Wrote the design | 5 state invariants, including **I5 "no free seat while someone is waiting"** |
| Implementation | `EnrollmentService` using `deque` (waitlist) + `set` + `list`, one lock, `Result`/`Outcome` return values, audit events, invariant self-check |
| Tests | 24 pytest tests, including 50-thread and seeded random-operation tests |
| Docs | Design spec, README, and this file |

### Verification in Round 1 and what it found
**Mutation test (planting bugs on purpose)**

- **What Claude did:** deleted the lock, swapped FIFO to LIFO, introduced an off-by-one, and so on, then re-ran the tests.
- **Result:** the tests caught 6 of 7 bugs. **With the lock deleted, all 24 tests still passed.**
- **Root cause:** CPython's GIL made each check-and-add effectively atomic, so the concurrency test *could not fail*.
- **Action:** Claude added simulated latency to the prerequisite lookup and the seat write. With that, the missing lock made 2 tests fail. It turned the bug-planting into the repeatable `scripts/mutation_check.py`.

**Readability**

- **What Claude did:** replaced an unclear assertion (`snapshot() | {} == {...}`) with explicit field checks.

### A defect in the AI-written documentation (found in Round 2)
The Round 1 version of this file presented a tidy story that **didn't match what happened**:
- It claimed a "single-pop promotion" suggestion was *rejected*, but the code used a loop from the start.
- It said "I added I5", but the AI proposed I5.
- It listed invented counts ("6 accepted, 6 edited, 1 rejected").

That's the AI producing a plausible narrative instead of a factual record. It was found when the record was checked against the actual session history, and it was rewritten into this version. **Lesson: AI-written documentation needs the same review as AI-written code.**

---

## Round 2: Independent review (later work)

### Prompts 2.1 and 2.2
> 2.1: "Review it and see if you can make it better. I need to crack this at any cost. Think of it in all possible ways. Make it efficient."
>
> 2.2 (structured review brief, summarised): act as a senior engineer and independent reviewer. Inspect every file before changing anything. Find logical defects, race conditions, uncovered edge cases, weak or misleading tests, and documentation gaps. Don't assume passing tests prove correctness. Avoid timing-dependent tests. Keep scope bounded. Don't invent prompts or results.

### Findings and decisions

| # | Finding | Type | Decision | How it was verified |
|---|---|---|---|---|
| R1 | **Drop wasn't atomic.** If the prerequisite lookup raised during promotion, the dropper was already removed and the next learner already popped off the waitlist. That learner was lost, and the free seat could be taken by a newcomer ahead of the queue. | Logic defect | **Changed:** drop now **plans** (read-only lookups) and then **commits** (in-memory writes that can't fail part-way). | New tests `test_lookup_failure_during_promotion_changes_nothing` and `..._during_enroll_...`. Planted bug **M11** (writing before the lookups) is caught. |
| R2 | The enroll lookup was called **twice** and **while holding the lock**, so one slow lookup blocked every learner. | Efficiency | **Changed:** one lookup per request, made before taking the lock. | Deterministic event-based test. Planted bug **M10** (lookup moved back inside the lock) is caught. |
| R3 | The **first fix for R2 was tested with a timer** (`elapsed < 1.0s`). That's timing-dependent and could be flaky on a slow CI machine. | Weak test | **Rejected and replaced:** the new test freezes one lookup using `threading.Event` and proves another learner still completes. No sleeps on the success path. | Passes on every run; M10 still caught. |
| R4 | `deque` + `list` gave O(n) membership checks and mid-queue removal, and order was tracked twice. | Efficiency / simplicity | **Changed** to two `OrderedDict`s, which give O(1) operations and one source of truth for each piece of state. | Full suite + mutation check. |
| R5 | `CourseOffering(capacity=True)` was accepted, because `bool` is a subclass of `int` in Python. | Edge case | **Changed:** bools are rejected. Parametrised tests cover 0, -1, 1.5, True, and "2". | Tests. |
| R6 | **The mutation script edited the real `service.py`.** During this review the run was interrupted and **left a planted bug in the source**. The project's own tests then hung. | Tooling defect (happened) | **Changed:** mutants now run in a temporary copy of the project. | Source checksum is identical before and after the run. |
| R7 | A planted-bug text pattern **matched two places**. It changed the wrong function as well and caused a deadlock instead of the intended bug. | Tooling defect (happened) | **Changed:** each pattern must match exactly once, or the script stops with an error. | The script verifies the match count itself. |
| R8 | A newcomer could in principle race a drop for the freed seat. | Race-condition review | **No code change needed:** drop and promotion already share one critical section. **Added a test** that races them 50 times. | Test passes. Behaviour holds with either thread order. |
| R9 | Missing tests: audit-trail content, no-op requests writing no events, drop needing no lookup, several skipped learners, capacity-1 boundary, exact-string ids. | Coverage gap | **Added** (7 new tests). | Tests. |
| R10 | The demo CLI changed module-level data, so running it twice gave different results. | Minor defect | **Changed** to use a local copy. | The CLI runs cleanly repeatedly. |
| R11 | Suggestion considered: a configurable eligibility policy and pluggable storage. | Scope | **Rejected:** the brief forbids a policy engine and new infrastructure. Documented the database design in prose instead (DESIGN §7). | n/a |
| R12 | The race tests rely on a simulated 2 ms write to expose a missing lock. Is that timing-dependent? | Test honesty | **Kept, with an explicit note.** With the lock present, correctness doesn't depend on timing. *Detection* of a missing lock is probabilistic. | Measured: missing lock caught **20/20** times (see VERIFICATION.md). |

### Final results of Round 2
- 39 tests pass, verified on repeated runs.
- 11 out of 11 planted bugs are caught.
- `ruff` and `mypy` report no issues.

Exact output is in `docs/VERIFICATION.md`.

---

## My independent verification
*(To complete on my own machine before submission. The record above covers what the AI did and verified. This section covers what I checked myself.)*

| Check | Command | My result |
|---|---|---|
| Full test suite | `python -m pytest -v` | ☐ |
| Mutation check | `python scripts/mutation_check.py` | ☐ |
| Demo | `python -m waitlist.cli` | ☐ |
| Manual review: I read `service.py` end to end and can explain plan/commit, skip-and-remove, and why the lookup sits outside the lock | — | ☐ |
| Own experiment: I changed one rule by hand and confirmed a test failed | — | ☐ |

## Takeaways
1. AI was fast at drafting, but **the AI's first test suite contained a test that could not fail**, and its first record contained claims that weren't true. Both were found by verification, not by reading.
2. A passing test suite only counts as evidence once you've shown it can fail. That's why the mutation check is part of the deliverable.
3. The most valuable defect (R1, non-atomic drop) came from asking a *failure-mode question*, "what if the dependency fails half-way?", rather than a happy-path question.
