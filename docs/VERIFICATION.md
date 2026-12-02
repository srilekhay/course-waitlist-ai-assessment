# Verification Evidence

Captured on 2026-12-02 06:21 UTC, Python 3.13.18, pytest 9.1.1, Linux.
Reproduce with the commands shown. Results on your machine should match, apart from timings.

## 1. Test suite: `python -m pytest -v`
```
============================== 39 passed in 0.42s ==============================
```

## 2. Repeatability: suite run 10 times in a row
```
39 passed in 0.39s
39 passed in 0.38s
39 passed in 0.40s
39 passed in 0.38s
39 passed in 0.38s
39 passed in 0.39s
39 passed in 0.40s
39 passed in 0.37s
39 passed in 0.38s
39 passed in 0.39s
```

## 3. Mutation check: `python scripts/mutation_check.py`
```
KILLED    M1 remove the lock
KILLED    M2 stop at first ineligible learner (seat left empty)
KILLED    M3 LIFO instead of FIFO
KILLED    M4 no duplicate-waitlist check
KILLED    M5 off-by-one capacity check
KILLED    M6 skip eligibility re-check at promotion
KILLED    M7 waitlist ineligible learners
KILLED    M8 skip-but-RETAIN instead of skip-and-remove
KILLED    M9 drop forgets to promote
KILLED    M10 slow lookup inside the lock (efficiency)
KILLED    M11 change state before lookups (non-atomic drop)

11/11 mutants killed
```

## 4. How reliably a missing lock is detected (planted bug M1, run 20 times)
```
M1 (lock removed) caught in 20/20 runs
```

## 5. Static checks
```
$ ruff check .
All checks passed!
$ mypy waitlist
Success: no issues found in 3 source files
```

## 6. Demo: `python -m waitlist.cli`
```
enroll alice  -> ENROLLED               Enrolled.
enroll bob    -> ENROLLED               Enrolled.
enroll carol  -> PREREQUISITE_NOT_MET   Missing prerequisite(s): PY101.
enroll dave   -> WAITLISTED             Course full; waitlisted at position 1.
enroll erin   -> WAITLISTED             Course full; waitlisted at position 2.
enroll dave   -> ALREADY_WAITLISTED     Learner is already on the waitlist; no change made.
enroll zoe    -> INVALID_REQUEST        Unknown learner.
  drop alice  -> DROPPED                Dropped; seat released.  promoted=['erin'] skipped=['dave']
  drop alice  -> NOT_REGISTERED         Learner is not enrolled or waitlisted; no change made.

Final state: {'offering_id': 'PY201-2027S', 'capacity': 2, 'enrolled': ['bob', 'erin'], 'waitlist': [], 'seats_available': 0}

Audit trail:
  ENROLLED             alice  
  ENROLLED             bob    
  ENROLL_REJECTED      carol  missing ['PY101']
  WAITLISTED           dave   position 1
  WAITLISTED           erin   position 2
  DROPPED              alice  
  SKIPPED_INELIGIBLE   dave   missing ['PY101']
  PROMOTED             erin   
```
(Timestamps removed from the audit trail above for readability.)
