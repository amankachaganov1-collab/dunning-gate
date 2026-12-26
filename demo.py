"""python demo.py - no install, no API key, nobody is contacted. The proposals are written by hand."""
import sys
from datetime import datetime

from dunning_gate import DunningGate, Policy, Proposal, Step

ANY = frozenset({"sms", "email"})
# Sample numbers that show the mechanism. They are not legal advice for any country.
POLICIES = {
    "sample-a": Policy((Step("reminder", 1, ANY), Step("notice", 14, ANY), Step("legal", 14, frozenset({"letter"}), human=True))),
    "sample-b": Policy((Step("reminder", 7, frozenset({"email"})), Step("legal", 30, frozenset({"letter"}), human=True)), 9, 17),
}
DUE = datetime(2026, 11, 2, 9)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    delivered: list[str] = []
    gate = DunningGate(":memory:", POLICIES)

    def ask(when: datetime, case: str, step: str, channel: str = "sms", text: str = "Hi! {amount} is still open.") -> None:
        decision = gate.send(Proposal(case, step, channel, text), when, lambda _, message: delivered.append(message))
        print(f"{when:%a %d %b %H:%M}  {case:<7}{step:<10}{decision.answer:<9}{decision.text or decision.why}")

    print("1. The reminder for Friday was queued on Tuesday. The customer objected on Thursday night.\n")
    gate.open_case("C-101", "sample-a", 129000, "NOK", DUE)
    ask(datetime(2026, 11, 3, 9), "C-101", "reminder")
    gate.hold("C-101", "disputed", datetime(2026, 11, 19, 23, 50))
    ask(datetime(2026, 11, 20, 8, 30), "C-101", "notice")
    gate.release("C-101", "disputed", datetime(2026, 11, 23, 10), "case manager")
    gate.payment("C-101", 29000, datetime(2026, 11, 23, 11))
    ask(datetime(2026, 11, 23, 12), "C-101", "notice")

    print("\n2. What the model may not do\n")
    gate.open_case("C-102", "sample-a", 45000, "NOK", DUE)
    noon = datetime(2026, 11, 20, 12)
    ask(noon, "C-102", "reminder", text="You owe 540.00 NOK.")
    ask(noon, "C-102", "legal", "letter")
    ask(noon.replace(hour=23), "C-102", "reminder")
    ask(noon, "C-102", "reminder")
    ask(noon, "C-102", "reminder")

    print("\n3. The approval covers the case as it was. A payment arrived after it.\n")
    legal = Proposal("C-101", "legal", "letter", "Final notice before legal steps: {amount}.")
    gate.approve(legal, datetime(2026, 12, 8, 9), "case manager")
    gate.payment("C-101", 50000, datetime(2026, 12, 8, 10))
    ask(datetime(2026, 12, 8, 11), "C-101", "legal", "letter", legal.text)

    print("\n4. Another country is another policy, not other code\n")
    gate.open_case("C-201", "sample-b", 45000, "EUR", DUE)
    ask(datetime(2026, 11, 5, 12), "C-201", "reminder", "email")
    ask(datetime(2026, 11, 12, 12), "C-201", "reminder", "sms")

    print(f"\n{len(delivered)} messages left. The log has {gate.db.execute('SELECT COUNT(*) FROM log').fetchone()[0]} entries, chain ok: {bool(gate.verify())}")


if __name__ == "__main__":
    main()
