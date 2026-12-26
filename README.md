# dunning-gate

A payment reminder is queued for Friday morning. On Thursday night the customer objects. Does the reminder still go out?

```
python demo.py
```

```
Tue 03 Nov 09:00  C-101  reminder  SENT     Hi! 1,290.00 NOK is still open.
Fri 20 Nov 08:30  C-101  notice    WAIT     on hold: disputed
Mon 23 Nov 12:00  C-101  notice    SENT     Hi! 1,000.00 NOK is still open.

Fri 20 Nov 12:00  C-102  reminder  BLOCKED  the text must contain {amount} once
Fri 20 Nov 12:00  C-102  legal     BLOCKED  the next step is 'reminder', not 'legal'
Fri 20 Nov 23:00  C-102  reminder  WAIT     only between 8:00 and 20:00
```

(Output shortened.) Python 3.11+, standard library only, no API key. Nobody is contacted.

## The idea

A model writes the message and proposes the next step. Fixed rules decide **at the moment of sending**, not when the
message was queued:

- **Paid, disputed, promised, or a payment nobody has matched yet:** the message stays.
- **The model never types a figure.** It writes `{amount}`, and the ledger fills it in.
- **Steps, waiting days, channels and hours are data.** Another country or creditor is another policy, not other code.
- **Serious steps need a person.** An approval covers one exact text on the case as it was. A payment or an objection
  after it ends the approval.
- **One step goes out once.** It is claimed before the message leaves. If the provider fails halfway, a person checks;
  nothing is repeated.
- **Every decision is in a log** that refuses changes. Each entry carries the hash of the one before it.

If something is missing, such as a policy, the answer is a person and not a guess.

## Limits

- The policies in the demo are sample numbers. They are not legal advice for any country.
- No LLM runs here. The proposals are written by hand.
- Interest and fees are not calculated. The amount owed comes from your ledger.
- Someone with full access to the database file can rewrite the whole log. Keep the last hash somewhere else to notice.
- Times are the debtor's local time, and one SQLite file is shared by all workers. Several machines need Postgres.

## Tests

```
pip install pytest
python -m pytest
python break_it.py
```

42 tests, including 20 parallel workers on one reminder. `break_it.py` breaks the code in 25 ways, one at a time, to see
whether the tests notice. They catch all 25. The first version of the tests missed one: log entries that were no longer
linked to each other.

Built with an AI coding agent. MIT license.
