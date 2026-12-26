"""An AI proposes a payment reminder. Fixed rules decide, at the moment of sending, whether it may leave."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class Answer(StrEnum):
    SENT = "SENT"
    STOP = "STOP"  # nothing is owed any more
    WAIT = "WAIT"  # allowed later, or after a hold is lifted
    BLOCKED = "BLOCKED"  # the proposal itself is wrong
    REVIEW = "REVIEW"  # a person has to decide
    UNKNOWN = "UNKNOWN"  # it may have gone out, so it is not repeated


@dataclass(frozen=True)
class Step:
    name: str
    after_days: int  # since the previous step, or since the due date for the first one
    channels: frozenset[str]
    human: bool = False


@dataclass(frozen=True)
class Policy:
    """A jurisdiction or a creditor is data. The code below does not change."""

    steps: tuple[Step, ...]
    from_hour: int = 8
    to_hour: int = 20


@dataclass(frozen=True)
class Proposal:
    """What the model may choose. It writes {amount} and never a figure."""

    case_id: str
    step: str
    channel: str
    text: str


@dataclass(frozen=True)
class Decision:
    answer: Answer
    why: str
    text: str = ""


SCHEMA = """
CREATE TABLE IF NOT EXISTS cases(
    case_id TEXT PRIMARY KEY, policy TEXT NOT NULL, owed INTEGER NOT NULL, currency TEXT NOT NULL,
    last_step_at TEXT NOT NULL, steps_done INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS holds(case_id TEXT, reason TEXT, until TEXT, PRIMARY KEY(case_id, reason));
CREATE TABLE IF NOT EXISTS approvals(case_id TEXT, digest TEXT, person TEXT NOT NULL, PRIMARY KEY(case_id, digest));
CREATE TABLE IF NOT EXISTS log(n INTEGER PRIMARY KEY, entry TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS log_no_update BEFORE UPDATE ON log BEGIN SELECT RAISE(ABORT, 'the log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS log_no_delete BEFORE DELETE ON log BEGIN SELECT RAISE(ABORT, 'the log is append-only'); END;
"""


def _link(previous: str, entry: str) -> str:
    return hashlib.sha256(f"{previous}\n{entry}".encode()).hexdigest()


class DunningGate:
    """All times are the debtor's local time. All amounts are in minor units, such as cents."""

    def __init__(self, path: str, policies: dict[str, Policy]):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.executescript(SCHEMA)
        self.policies = policies

    # facts, written by your systems and never by the model

    def open_case(self, case_id: str, policy: str, owed: int, currency: str, due: datetime) -> None:
        if type(owed) is not int or owed <= 0:
            raise ValueError("owed must be a positive number of minor units")
        with self._transaction():
            self.db.execute(
                "INSERT INTO cases(case_id, policy, owed, currency, last_step_at) VALUES(?,?,?,?,?)",
                (case_id, policy, owed, currency, due.isoformat()),
            )
            self._write(due, case_id, "opened", f"{owed} {currency}")

    def payment(self, case_id: str, amount: int, at: datetime) -> None:
        if type(amount) is not int or amount <= 0:
            raise ValueError("amount must be a positive number of minor units")
        with self._transaction():
            self._change(case_id, "owed = owed - ?", amount)
            self._write(at, case_id, "payment", str(amount))

    def hold(self, case_id: str, reason: str, at: datetime, until: datetime | None = None) -> None:
        """A dispute, a payment plan, a payment nobody has matched yet."""
        with self._transaction():
            self._change(case_id)
            self.db.execute("INSERT OR REPLACE INTO holds VALUES(?,?,?)", (case_id, reason, until and until.isoformat()))
            self._write(at, case_id, "hold", f"{reason} until {until or 'released'}")

    def release(self, case_id: str, reason: str, at: datetime, person: str) -> None:
        if not person.strip():
            raise ValueError("a hold is released by a named person")
        with self._transaction():
            if self.db.execute("DELETE FROM holds WHERE case_id=? AND reason=?", (case_id, reason)).rowcount != 1:
                raise KeyError(f"{case_id} has no hold '{reason}'")
            self._change(case_id)
            self._write(at, case_id, "release", f"{reason} by {person}")

    def approve(self, proposal: Proposal, at: datetime, person: str) -> None:
        """Covers exactly this text on the case as it stands now. Any later change to the case ends it."""
        if not person.strip():
            raise ValueError("an approval needs a name")
        with self._transaction():
            digest = self._digest(proposal, self._case(proposal.case_id)["version"])
            self.db.execute("INSERT OR REPLACE INTO approvals VALUES(?,?,?)", (proposal.case_id, digest, person))
            self._write(at, proposal.case_id, "approval", person)

    # the decision

    def send(self, proposal: Proposal, now: datetime, deliver: Callable[[str, str], object]) -> Decision:
        with self._transaction():
            decision = self._decide(proposal, now)
            if decision.answer is Answer.SENT:  # claimed before the message leaves, so no second worker can send it
                self._change(proposal.case_id, "steps_done = steps_done + 1, last_step_at = ?", now.isoformat())
            word = "claimed" if decision.answer is Answer.SENT else decision.answer
            self._write(now, proposal.case_id, word, f"{proposal.step}: {decision.why}", decision.text or proposal.text)
        if decision.answer is not Answer.SENT:
            return decision
        try:
            deliver(proposal.channel, decision.text)
        except Exception as error:
            decision = Decision(Answer.UNKNOWN, f"the provider failed ({type(error).__name__}), a person checks", decision.text)
        with self._transaction():
            self._write(now, proposal.case_id, decision.answer, f"{proposal.step}: {decision.why}")
        return decision

    def _decide(self, proposal: Proposal, now: datetime) -> Decision:
        case = self._case(proposal.case_id)
        policy = self.policies.get(case["policy"])
        if policy is None:
            return Decision(Answer.REVIEW, f"no policy for {case['policy']}")
        if case["owed"] <= 0:
            return Decision(Answer.STOP, "already paid" if case["owed"] == 0 else "overpaid, a refund is due")
        for reason, until in self.db.execute(
            "SELECT reason, until FROM holds WHERE case_id=? ORDER BY reason", (proposal.case_id,)
        ):
            if until is None or now < datetime.fromisoformat(until):
                return Decision(Answer.WAIT, f"on hold: {reason}")
        if case["steps_done"] >= len(policy.steps):
            return Decision(Answer.REVIEW, "every step is done")
        step = policy.steps[case["steps_done"]]
        if proposal.step != step.name:
            return Decision(Answer.BLOCKED, f"the next step is '{step.name}', not '{proposal.step}'")
        if proposal.channel not in step.channels:
            return Decision(Answer.BLOCKED, f"'{step.name}' may not go by {proposal.channel}")
        earliest = datetime.fromisoformat(case["last_step_at"]) + timedelta(days=step.after_days)
        if now < earliest:
            return Decision(Answer.WAIT, f"not before {earliest:%Y-%m-%d %H:%M}")
        if not policy.from_hour <= now.hour < policy.to_hour:
            return Decision(Answer.WAIT, f"only between {policy.from_hour}:00 and {policy.to_hour}:00")
        if proposal.text.count("{amount}") != 1:
            return Decision(Answer.BLOCKED, "the text must contain {amount} once")
        if re.search(r"\d", proposal.text):
            return Decision(Answer.BLOCKED, "the model typed a figure, figures come from the ledger")
        if step.human and not self.db.execute(
            "SELECT 1 FROM approvals WHERE case_id=? AND digest=?",
            (proposal.case_id, self._digest(proposal, case["version"])),
        ).fetchone():
            return Decision(Answer.REVIEW, f"'{step.name}' needs a person's approval of this text")
        amount = f"{case['owed'] // 100:,}.{case['owed'] % 100:02d} {case['currency']}"
        return Decision(Answer.SENT, "every rule passed", proposal.text.replace("{amount}", amount))

    # the audit trail

    def verify(self) -> str:
        """Recomputes the whole chain. Returns its last hash: keep a copy elsewhere to notice a cut-off end."""
        previous = ""
        for expected, (n, entry, found) in enumerate(self.db.execute("SELECT n, entry, hash FROM log ORDER BY n"), 1):
            previous = _link(previous, entry)
            if n != expected or found != previous:
                raise ValueError(f"the log was changed at entry {expected}")
        return previous

    def history(self, case_id: str) -> list[dict]:
        entries = (json.loads(entry) for (entry,) in self.db.execute("SELECT entry FROM log ORDER BY n"))
        return [entry for entry in entries if entry["case"] == case_id]

    def _write(self, at: datetime, case_id: str, what: str, why: str, text: str = "") -> None:
        last = self.db.execute("SELECT n, hash FROM log ORDER BY n DESC LIMIT 1").fetchone() or (0, "")
        entry = json.dumps({"at": at.isoformat(), "case": case_id, "what": str(what), "why": why, "text": text})
        self.db.execute("INSERT INTO log VALUES(?,?,?)", (last[0] + 1, entry, _link(last[1], entry)))

    # storage

    def _case(self, case_id: str) -> dict:
        cursor = self.db.execute("SELECT * FROM cases WHERE case_id=?", (case_id,))
        row = cursor.fetchone()
        if row is None:
            raise KeyError(f"unknown case {case_id}")
        return dict(zip((column[0] for column in cursor.description), row))

    def _change(self, case_id: str, change: str = "", *values) -> None:
        self._case(case_id)
        self.db.execute(
            f"UPDATE cases SET version = version + 1{', ' + change if change else ''} WHERE case_id=?", (*values, case_id)
        )

    @staticmethod
    def _digest(proposal: Proposal, version: int) -> str:
        parts = [proposal.case_id, proposal.step, proposal.channel, proposal.text, version]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def _transaction(self) -> "_Transaction":
        return _Transaction(self.db)


class _Transaction:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def __enter__(self) -> None:
        self.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, kind, *_) -> None:
        self.db.execute("ROLLBACK" if kind else "COMMIT")
