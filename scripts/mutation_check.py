"""Verify the tests are meaningful: plant a known bug, confirm tests fail.

    python scripts/mutation_check.py

Each "mutant" is a realistic mistake an engineer (or an AI assistant) could
make. A mutant is KILLED if at least one test fails or the suite hangs
(timeout). Every mutant must be killed.

Safety: mutants are applied to a TEMPORARY COPY of the project, never to the
real source, so an interrupted run cannot leave a bug behind. Each pattern
must match exactly once, so a mutant cannot silently change the wrong code.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVICE = pathlib.Path("waitlist") / "service.py"
TIMEOUT_SECONDS = 30

MUTANTS = {
    "M1 remove the lock": [
        ("self._lock = threading.Lock()",
         "import contextlib; self._lock = contextlib.nullcontext()")],
    "M2 stop at first ineligible learner (seat left empty)": [
        ("                continue\n            return candidate, skipped",
         "                return None, skipped\n            return candidate, skipped")],
    "M3 LIFO instead of FIFO": [
        ("for candidate in self._waitlist:", "for candidate in reversed(self._waitlist):")],
    "M4 no duplicate-waitlist check": [
        ("if learner_id in self._waitlist:\n                return",
         "if False:\n                return")],
    "M5 off-by-one capacity check": [
        ("if len(self._enrolled) < self.offering.capacity:",
         "if len(self._enrolled) <= self.offering.capacity:")],
    "M6 skip eligibility re-check at promotion": [
        ("missing = self._missing_prereqs(candidate)", "missing = set()")],
    "M7 waitlist ineligible learners": [
        ('            if missing:\n                self._log("ENROLL_REJECTED"',
         '            if False:\n                self._log("ENROLL_REJECTED"')],
    "M8 skip-but-RETAIN instead of skip-and-remove": [
        ("                del self._waitlist[lid]\n", "                pass\n")],
    "M9 drop forgets to promote": [
        ("if promote is not None:", "if False:")],
    "M10 slow lookup inside the lock (efficiency)": [
        ("(one lookup per request).\n        completed =",
         "(one lookup per request).\n        with self._lock: completed =")],
    "M11 change state before lookups (non-atomic drop)": [
        ("            promote, skipped = self._plan_promotion()\n",
         ("            del self._enrolled[learner_id]\n"
          "            promote, skipped = self._plan_promotion()\n")),
        ('            del self._enrolled[learner_id]\n            self._log("DROPPED"',
         '            self._log("DROPPED"')],
}


def run_mutant(name: str, edits: list[tuple[str, str]], original: str) -> bool:
    """Return True if the mutant is killed."""
    src = original
    for old, new in edits:
        count = src.count(old)
        if count != 1:
            raise SystemExit(f"{name}: pattern matched {count} times (expected 1)")
        src = src.replace(old, new)
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp) / "project"
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
            "__pycache__", ".pytest_cache", ".ruff_cache", ".git"))
        (work / SERVICE).write_text(src)
        try:
            run = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"],
                cwd=work, capture_output=True, text=True, check=False,
                timeout=TIMEOUT_SECONDS)
            return run.returncode != 0
        except subprocess.TimeoutExpired:     # e.g. infinite promotion loop
            return True


def main() -> int:
    original = (ROOT / SERVICE).read_text()
    survivors = []
    for name, edits in MUTANTS.items():
        killed = run_mutant(name, edits, original)
        print(f"{'KILLED  ' if killed else 'SURVIVED'}  {name}")
        if not killed:
            survivors.append(name)
    print(f"\n{len(MUTANTS) - len(survivors)}/{len(MUTANTS)} mutants killed")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
