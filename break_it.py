"""Break the code on purpose, one line at a time, and see whether the tests notice: python break_it.py"""
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SRC = Path(__file__).parent
MUTANTS = {
    "paid case chased": ("dunning_gate.py", 'if case["owed"] <= 0:', "if False:"),
    "overpaid case chased": ("dunning_gate.py", 'if case["owed"] <= 0:', 'if case["owed"] == 0:'),
    "holds ignored": ("dunning_gate.py", "if until is None or now < datetime.fromisoformat(until):", "if False:"),
    "open-ended hold ignored": ("dunning_gate.py", "if until is None or now < datetime.fromisoformat(until):", "if until and now < datetime.fromisoformat(until):"),
    "promise ends a moment late": ("dunning_gate.py", "now < datetime.fromisoformat(until)", "now <= datetime.fromisoformat(until)"),
    "steps in any order": ("dunning_gate.py", "if proposal.step != step.name:", "if False:"),
    "any channel": ("dunning_gate.py", "if proposal.channel not in step.channels:", "if False:"),
    "no waiting time": ("dunning_gate.py", "if now < earliest:", "if False:"),
    "waiting time from the due date": ("dunning_gate.py", "steps_done = steps_done + 1, last_step_at = ?", "steps_done = steps_done + 1, currency = coalesce(currency, ?)"),
    "night allowed": ("dunning_gate.py", "if not policy.from_hour <= now.hour < policy.to_hour:", "if not policy.from_hour <= now.hour:"),
    "early morning allowed": ("dunning_gate.py", "if not policy.from_hour <= now.hour < policy.to_hour:", "if not now.hour < policy.to_hour:"),
    "figures allowed": ("dunning_gate.py", r'if re.search(r"\d", proposal.text):', "if False:"),
    "amount optional": ("dunning_gate.py", 'if proposal.text.count("{amount}") != 1:', "if False:"),
    "no approval needed": ("dunning_gate.py", "if step.human and not", "if False and not"),
    "approval survives changes": ("dunning_gate.py", "proposal.text, version]", "proposal.text]"),
    "approval covers any text": ("dunning_gate.py", "proposal.channel, proposal.text, version]", "proposal.channel, version]"),
    "step not claimed": ("dunning_gate.py", "if decision.answer is Answer.SENT:  # claimed", "if False:  # claimed"),
    "failure looks sent": ("dunning_gate.py", "decision = Decision(Answer.UNKNOWN, ", "decision = Decision(Answer.SENT, "),
    "no lock": ("dunning_gate.py", '"BEGIN IMMEDIATE"', '"BEGIN"'),
    "missing policy passes to a crash": ("dunning_gate.py", "if policy is None:", "if False:"),
    "chain not linked": ("dunning_gate.py", 'f"{previous}\\n{entry}"', 'f"{entry}"'),
    "gaps not noticed": ("dunning_gate.py", "if n != expected or found != previous:", "if False:"),
    "log can be edited": ("dunning_gate.py", "BEFORE UPDATE ON log BEGIN SELECT RAISE(ABORT, 'the log is append-only')", "BEFORE UPDATE ON log BEGIN SELECT 1"),
    "anyone releases a hold": ("dunning_gate.py", 'if not person.strip():\n            raise ValueError("a hold is', 'if False:\n            raise ValueError("a hold is'),
    "fractions of a cent": ("dunning_gate.py", "if type(amount) is not int or amount <= 0:", "if amount == 0:"),
}

def run(item):
    name, change = item
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(SRC, work, ignore=shutil.ignore_patterns("__pycache__", ".github"))
        if change:
            file, old, new = change
            text = (work / file).read_text(encoding="utf-8")
            assert text.count(old) == 1, f"{name}: {text.count(old)} matches"
            (work / file).write_text(text.replace(old, new), encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "test_dunning_gate.py"],
            cwd=work, capture_output=True, text=True, timeout=60,
        )
        return name, done.returncode, (done.stdout.strip().splitlines() or [done.stderr[-200:]])[-1]


if __name__ == "__main__":
    missed = []
    with ThreadPoolExecutor(8) as pool:
        for name, code, last in pool.map(run, [("ORIGINAL", None), *MUTANTS.items()]):
            fine = (code == 0) == (name == "ORIGINAL")
            missed += [] if fine else [name]
            print(f"{'ok    ' if fine else 'MISSED'} {name}: {last}")
    sys.exit(1 if missed else 0)
