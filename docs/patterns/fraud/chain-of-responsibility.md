# Pattern note: Chain of Responsibility (Fraud rules)

- **Module:** fraud (`app/modules/fraud/rules.py`, `app/modules/fraud/chain.py`)
- **Owner:** Person B (Ali)
- **Tests:** `tests/payments/test_fraud_chain.py` (7 tests)

## 1. Problem

Before taking money, a payment must pass several checks: account blocked, amount limits,
daily limit, and velocity (too many payments in a short time). Putting all checks in one big
function makes it hard to test, to reorder, or to add a rule. We also need the first failure
to stop the check and give a clear reason.

## 2. Code before

There is no "before" version for this pattern. The fraud rules were not built with TDD: they
were written directly as separate rules and a chain, and the tests were written afterwards.
For this reason the TDD evidence (red, green, refactor commits) comes from the State pattern,
not from this one.

## 3. AI refactor prompt and answer

The chain was written with an AI assistant in chat. Because there was no earlier version to
refactor, there is no refactor prompt. See `docs/prompt-log.md` for the AI use log.

## 4. Critique

- Each rule is a pure function of a `FraudContext` (customer, amount, total, blocked flag,
  limits, spent today, recent attempts), so it is tested without a database.
- Order is Blocked -> Amount -> Daily -> Velocity, and `FraudChain.evaluate` stops at the
  first rejection and returns a `RejectionReason`.
- This is the ordered-list form of the pattern: the chain loops over a list and the rules
  have no `next` links. It is simpler, and still keeps the idea (each rule decides, or passes
  on).
- `recent_attempts` means attempts before the current one (a rule rejects when the count is
  at least `max_payments`).
- The chain only decides; it does not block the account. The orchestrator must call
  `block_account` after a velocity rejection.

## 5. Final code

See `app/modules/fraud/rules.py` and `app/modules/fraud/chain.py`.
