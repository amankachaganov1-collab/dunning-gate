import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from dunning_gate import Answer, DunningGate, Policy, Proposal, Step, _link

SMS = frozenset({"sms"})
POLICIES = {"no": Policy((Step("reminder", 1, SMS), Step("notice", 14, SMS), Step("legal", 14, frozenset({"letter"}), human=True)))}
DUE = datetime(2026, 11, 2, 9)
DAY = timedelta(days=1)
TEXT = "Hi! {amount} is still open."


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "gate.db")


@pytest.fixture
def gate(path):
    gate = DunningGate(path, POLICIES)
    gate.open_case("C1", "no", 129050, "NOK", DUE)
    return gate


@pytest.fixture
def outbox():
    return []


def ask(gate, outbox, when=DUE + DAY, step="reminder", channel="sms", text=TEXT, case="C1"):
    return gate.send(Proposal(case, step, channel, text), when, lambda channel, message: outbox.append((channel, message)))


def test_a_clean_reminder_goes_out_with_the_ledger_amount(gate, outbox):
    decision = ask(gate, outbox)
    assert decision.answer is Answer.SENT
    assert outbox == [("sms", "Hi! 1,290.50 NOK is still open.")]


def test_the_amount_follows_a_partial_payment(gate, outbox):
    gate.payment("C1", 29000, DUE)
    ask(gate, outbox)
    assert outbox[0][1] == "Hi! 1,000.50 NOK is still open."


@pytest.mark.parametrize("paid, why", [(129050, "already paid"), (130000, "overpaid")])
def test_a_paid_case_is_never_chased(gate, outbox, paid, why):
    gate.payment("C1", paid, DUE)
    decision = ask(gate, outbox)
    assert decision.answer is Answer.STOP and why in decision.why
    assert outbox == []


def test_a_dispute_stops_a_reminder_that_was_already_queued(gate, outbox):
    queued = Proposal("C1", "reminder", "sms", TEXT)
    gate.hold("C1", "disputed", DUE + DAY)
    decision = gate.send(queued, DUE + DAY, lambda *a: outbox.append(a))
    assert (decision.answer, decision.why) == (Answer.WAIT, "on hold: disputed")
    assert outbox == []


def test_every_hold_has_to_go(gate, outbox):
    gate.hold("C1", "disputed", DUE)
    gate.hold("C1", "unmatched payment", DUE)
    gate.release("C1", "disputed", DUE, "Jo")
    assert ask(gate, outbox).why == "on hold: unmatched payment"
    gate.release("C1", "unmatched payment", DUE, "Jo")
    assert ask(gate, outbox).answer is Answer.SENT


def test_a_promise_holds_until_its_date(gate, outbox):
    gate.hold("C1", "promised to pay", DUE, until=DUE + 5 * DAY)
    assert ask(gate, outbox, DUE + 5 * DAY - timedelta(minutes=1)).answer is Answer.WAIT
    assert ask(gate, outbox, DUE + 5 * DAY).answer is Answer.SENT


def test_only_a_named_person_releases_a_hold_that_exists(gate):
    gate.hold("C1", "disputed", DUE)
    with pytest.raises(ValueError):
        gate.release("C1", "disputed", DUE, " ")
    with pytest.raises(KeyError):
        gate.release("C1", "promise", DUE, "Jo")


def test_steps_go_in_order(gate, outbox):
    assert ask(gate, outbox, step="notice").answer is Answer.BLOCKED
    ask(gate, outbox)
    assert ask(gate, outbox, DUE + 20 * DAY).why == "the next step is 'notice', not 'reminder'"
    assert len(outbox) == 1


def test_the_waiting_time_counts_from_the_last_step(gate, outbox):
    sent = DUE + 3 * DAY
    ask(gate, outbox, sent)
    assert ask(gate, outbox, sent + 14 * DAY - timedelta(minutes=1), "notice").why == "not before 2026-11-19 09:00"
    assert ask(gate, outbox, sent + 14 * DAY, "notice").answer is Answer.SENT


def test_the_first_step_counts_from_the_due_date(gate, outbox):
    assert ask(gate, outbox, DUE + timedelta(hours=23)).answer is Answer.WAIT


@pytest.mark.parametrize("hour, answer", [(7, "WAIT"), (8, "SENT"), (19, "SENT"), (20, "WAIT")])
def test_quiet_hours(gate, outbox, hour, answer):
    assert ask(gate, outbox, (DUE + 2 * DAY).replace(hour=hour)).answer == answer


def test_a_channel_the_policy_does_not_allow(gate, outbox):
    assert ask(gate, outbox, channel="phone").answer is Answer.BLOCKED


@pytest.mark.parametrize("text", ["You owe 1290.50 NOK", "Pay {amount} or 200 more", "Pay now", "{amount} {amount}", "Pay {amount} by ٣ May"])
def test_the_model_cannot_write_figures(gate, outbox, text):
    assert ask(gate, outbox, text=text).answer is Answer.BLOCKED
    assert outbox == []


def test_no_policy_means_a_person(gate, outbox):
    gate.open_case("C2", "xx", 100, "EUR", DUE)
    assert ask(gate, outbox, case="C2").answer is Answer.REVIEW


def test_an_unknown_case_is_an_error(gate, outbox):
    with pytest.raises(KeyError):
        ask(gate, outbox, case="C9")


LEGAL = Proposal("C1", "legal", "letter", "Final notice: {amount}.")


def before_legal(gate, outbox):
    ask(gate, outbox)
    ask(gate, outbox, DUE + 15 * DAY, "notice")
    return DUE + 29 * DAY


def test_a_serious_step_needs_an_approval(gate, outbox):
    when = before_legal(gate, outbox)
    assert gate.send(LEGAL, when, lambda *a: outbox.append(a)).answer is Answer.REVIEW
    gate.approve(LEGAL, when, "Jo")
    assert gate.send(LEGAL, when, lambda *a: outbox.append(a)).answer is Answer.SENT
    assert gate.send(LEGAL, when + 60 * DAY, lambda *a: outbox.append(a)).why == "every step is done"
    assert len(outbox) == 3


def test_an_approval_covers_one_text(gate, outbox):
    when = before_legal(gate, outbox)
    gate.approve(LEGAL, when, "Jo")
    assert ask(gate, outbox, when, "legal", "letter", "Pay {amount} or else.").answer is Answer.REVIEW


@pytest.mark.parametrize("change", ["payment", "hold and release"])
def test_a_change_after_the_approval_ends_it(gate, outbox, change):
    when = before_legal(gate, outbox)
    gate.approve(LEGAL, when, "Jo")
    if change == "payment":
        gate.payment("C1", 100, when)
    else:
        gate.hold("C1", "disputed", when)
        gate.release("C1", "disputed", when, "Jo")
    assert gate.send(LEGAL, when, lambda *a: outbox.append(a)).answer is Answer.REVIEW


def test_an_approval_needs_a_name(gate):
    with pytest.raises(ValueError):
        gate.approve(LEGAL, DUE, "")


def test_a_failed_send_is_not_repeated(gate, outbox):
    def broken(*_):
        raise TimeoutError

    assert gate.send(Proposal("C1", "reminder", "sms", TEXT), DUE + DAY, broken).answer is Answer.UNKNOWN
    assert ask(gate, outbox).answer is Answer.BLOCKED
    assert outbox == []
    assert [e["what"] for e in gate.history("C1")] == ["opened", "claimed", "UNKNOWN", "BLOCKED"]


def test_twenty_workers_send_one_reminder(gate, path):
    sent = []

    def work(_):
        return ask(DunningGate(path, POLICIES), sent).answer

    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(work, range(20)))
    assert answers.count(Answer.SENT) == 1 and len(sent) == 1
    gate.verify()


def test_the_log_keeps_the_exact_text(gate, outbox):
    ask(gate, outbox)
    assert gate.history("C1")[1]["text"] == outbox[0][1]


def test_the_log_refuses_changes(gate):
    for sql in ("UPDATE log SET entry='x'", "DELETE FROM log"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            gate.db.execute(sql)


@pytest.mark.parametrize("sql", ["UPDATE log SET entry=replace(entry, '129050', '1') WHERE n=1", "DELETE FROM log WHERE n=2", "DELETE FROM log WHERE n=1"])
def test_verify_notices_someone_who_removed_the_triggers(gate, outbox, sql):
    ask(gate, outbox)
    gate.verify()
    gate.db.executescript("DROP TRIGGER log_no_update; DROP TRIGGER log_no_delete;")
    gate.db.execute(sql)
    with pytest.raises(ValueError, match="changed at entry"):
        gate.verify()


def test_a_changed_entry_with_a_fresh_hash_still_breaks_the_chain(gate, outbox):
    ask(gate, outbox)
    entry = gate.db.execute("SELECT entry FROM log WHERE n=1").fetchone()[0].replace("129050", "1")
    gate.db.executescript("DROP TRIGGER log_no_update;")
    gate.db.execute("UPDATE log SET entry=?, hash=? WHERE n=1", (entry, _link("", entry)))
    with pytest.raises(ValueError, match="changed at entry 2"):
        gate.verify()


def test_a_cut_off_end_shows_in_the_last_hash(gate, outbox):
    ask(gate, outbox)
    kept_elsewhere = gate.verify()
    gate.db.executescript("DROP TRIGGER log_no_delete; DELETE FROM log WHERE n=3;")
    assert gate.verify() != kept_elsewhere


@pytest.mark.parametrize("amount", [0, -5, 1.5, "100", True])
def test_amounts_are_positive_whole_minor_units(gate, amount):
    with pytest.raises(ValueError):
        gate.payment("C1", amount, DUE)
    with pytest.raises(ValueError):
        gate.open_case("C3", "no", amount, "NOK", DUE)
