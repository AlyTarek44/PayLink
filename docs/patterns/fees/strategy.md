# Pattern note: Strategy (Fee calculation)

- **Module:** fees (`app/modules/fees/strategies.py`, `app/modules/fees/service.py`, `app/modules/fees/models.py`)
- **Owner:** Person A (Omar)
- **Tests:** `tests/test_fees.py` (8 tests: 7 original service tests + 1 direct strategy test added in the refactor commit)

## 1. Problem

PayLink calculates service fees differently depending on the bill category (Student Brief
Section 2.6):

- `ELECTRICITY` and `WATER`: fixed `2.50` EGP.
- `MOBILE_TOP_UP`: percentage `1.5%` (`0.0150`) of the amount, minimum `1.00` EGP.
- `INTERNET`: tiered (`2.00` EGP up to `200.00`, `4.00` EGP above `200.00`).

In addition, fees are stored in the database so admins can update them without redeploying
(FR-24), every calculation must use exact `Decimal` arithmetic (`ROUND_HALF_UP` to `0.01`,
never `float`), and a new biller or fee rule may be added later. Keeping all rule formulas
inside one `if/elif/else` block inside `FeeService.calculate_fee_for_category` couples the
service to every pricing formula, makes each formula harder to test in isolation without a
database, and prevents reusing the same validation when saving a rule in `upsert_fee_rule`.

## 2. Code before

Built with TDD as three separate commits on `feature/money-core` (merged into `main`):

- Red: `d3b11f0` (2026-12-16) — `Add unit tests for fee rules and commissions` (`tests/test_fees.py`, 7 tests)
- Green: `b0407a3` (2026-12-16) — `Implement fee service and commission models (Gemini)`
- Refactor: `61e390a` (2026-12-16) — `Omar: Refactor fee calculation to Strategy pattern (Gemini 4 Neon)`

This is `calculate_fee_for_category` in `app/modules/fees/service.py` after the green commit
(`b0407a3`), before the Strategy refactor:

```python
    def calculate_fee_for_category(
        self,
        *,
        category: str,
        biller_id: int | None,
        amount: Decimal,
        at: datetime,
    ) -> Decimal:
        """Calculate the fee using inline rule-type branching (to be refactored to Strategy)."""
        valid_amount = ensure_positive(amount, field="amount")
        if biller_id is not None and self._has_active_promotion(biller_id, at.date()):
            return Decimal("0.00")

        rule = self._session.scalar(select(FeeRule).where(FeeRule.category == category.upper()))
        if rule is None:
            raise FeeRuleNotFoundError(f"No fee rule configured for category {category!r}")

        rule_type = rule.rule_type.upper()
        if rule_type == "FIXED":
            if rule.fixed_fee is None:
                raise ValidationError(f"FIXED rule for {rule.category} missing fixed_fee")
            return ensure_non_negative(rule.fixed_fee, field="fixed_fee")

        elif rule_type == "PERCENTAGE":
            if rule.rate is None or rule.minimum_fee is None:
                raise ValidationError(
                    f"PERCENTAGE rule for {rule.category} missing rate/minimum_fee"
                )
            rate = to_decimal(rule.rate)
            if rate < Decimal("0"):
                raise ValidationError("rate cannot be negative")
            minimum_fee = ensure_non_negative(rule.minimum_fee, field="minimum_fee")
            raw_fee = quantize_egp(valid_amount * rate)
            return max(raw_fee, minimum_fee)

        elif rule_type == "TIERED":
            if not rule.tiers:
                raise ValidationError(f"TIERED rule for {rule.category} has no tiers")
            bounded = sorted(
                (t for t in rule.tiers if t.up_to_amount is not None),
                key=lambda t: to_decimal(t.up_to_amount),  # type: ignore[arg-type]
            )
            unbounded = [t for t in rule.tiers if t.up_to_amount is None]
            for tier in (*bounded, *unbounded):
                if tier.up_to_amount is None or valid_amount <= quantize_egp(tier.up_to_amount):
                    return ensure_non_negative(tier.fee, field="tier.fee")
            raise ValidationError(f"No fee tier covers amount {valid_amount}")

        else:
            raise ValidationError(f"Unsupported fee rule_type: {rule.rule_type!r}")
```

This worked and passed the 7 tests, but the pricing logic lived inline inside `FeeService`,
and `upsert_fee_rule` did not validate the saved `FeeRule` fields against a strategy.

## 3. AI refactor prompt and answer

- Tool: Gemini 4 Neon (Antigravity)
- Prompt (recorded in `docs/prompt-log.md`, 16 Dec — `Phase 2 - Fees & Commissions (Strategy Pattern, TDD)`):

  > Role: Senior Python backend engineer practicing TDD and refactoring.
  > Context: PayLink `app/modules/fees/` (`FeePort` in `app/modules/payments/ports.py`: `calculate_fee(service_id, amount, at)` and `calculate_commission(fee)`). Business rules: fixed 2.50 EGP for electricity/water, 1.5% min 1.00 EGP for mobile top-up, tiered 2.00/4.00 EGP for internet, zero-fee promotions per biller, and 40% agent commission.
  > Task: Follow strict 3-commit TDD: (1) write failing tests in `tests/test_fees.py`, (2) implement working `FeeService` with inline rule branching as the "before" code, (3) refactor into the Strategy pattern (`FeeStrategy`, `FixedFeeStrategy`, `PercentageFeeStrategy`, `TieredFeeStrategy`, `build_strategy_from_rule`).
  > Constraints: Keep `FeePort` unchanged, reject `float`, validate DB config rules on upsert, pass `ruff` and `pytest`.

- Answer: produced failing `tests/test_fees.py` first (7 tests), then the inline `if/elif`
  implementation in `b0407a3`, then extracted `app/modules/fees/strategies.py` and refactored
  `FeeService` in `61e390a` (plus an 8th test, `test_fee_strategies_directly`, leaving the
  original 7 tests unchanged).
- Logged in `docs/prompt-log.md` (verdict: **Fixed** — `ruff check` flagged an `E501`
  line-length violation over 100 chars on `test_fee_service_raises_when_rule_missing` in the
  initial test file, which was reformatted before committing).

## 4. Critique

Good:
- All 7 original tests in `tests/test_fees.py` stayed unchanged across the refactor, and
  `FeePort` (`calculate_fee`, `calculate_commission`) kept its exact signature.
- Each strategy (`FixedFeeStrategy`, `PercentageFeeStrategy`, `TieredFeeStrategy`) is a pure
  Python class with no SQLAlchemy dependency, so it can be tested directly without a database
  (`test_fee_strategies_directly`).
- `FeeService.calculate_fee_for_category` shrunk to two lines of delegation
  (`strategy = build_strategy_from_rule(rule)` and `return strategy.calculate(valid_amount)`).
- `upsert_fee_rule` now also calls `build_strategy_from_rule(rule)` after flushing, catching
  incomplete or unsupported rule configurations (e.g. a `FIXED` rule missing `fixed_fee`) at
  write time instead of waiting until a payment runs.
- `TieredFeeStrategy` stores frozen `TierSpec` entries sorted by `up_to_amount` ascending with
  open-ended (`None`) tiers placed last, so tier order in the input does not affect results.
- All monetary calculations use `app.core.money` helpers (`to_decimal`, `quantize_egp`,
  `ensure_positive`, `ensure_non_negative`), rejecting `float` and `bool`.

Weak points:
- `build_strategy_from_rule` still dispatches on `rule.rule_type.upper()` with an `if` chain
  rather than a registry dictionary, and `FeeRule` stores parameters in single-table columns
  (`fixed_fee`, `rate`, `minimum_fee`). Adding a new rule type with different parameters
  requires editing `strategies.py` and potentially `models.py` plus a migration.
- A new strategy instance is built on every call to `calculate_fee_for_category` rather than
  cached (safe for live DB config changes and lightweight, so this is a deliberate trade-off).
- `TieredFeeStrategy` does not reject duplicate open-ended (`up_to_amount=None`) tiers; if
  more than one were configured, only the first would ever match.
- Exception types are split: missing fields and negative rates raise `ValidationError`
  (`PayLinkError`, handled as HTTP 422 in `app/main.py`), while `ensure_non_negative`,
  `ensure_positive`, and `to_decimal` raise raw `ValueError` or `TypeError` on invalid values.
- Zero-fee promotions are checked inline inside `FeeService.calculate_fee_for_category`
  (`_has_active_promotion`) instead of being expressed as a strategy or decorator.
- `upsert_fee_rule` flushes the ORM changes to the caller's session before calling
  `build_strategy_from_rule(rule)`; this relies on the caller rolling back the session if
  `ValidationError` is raised (which `get_db()` does on unhandled exceptions).

## 5. Final code

See `app/modules/fees/strategies.py` (`FeeStrategy`, `FixedFeeStrategy`,
`PercentageFeeStrategy`, `TierSpec`, `TieredFeeStrategy`, `build_strategy_from_rule`),
`app/modules/fees/service.py` (`FeeService.calculate_fee_for_category`,
`FeeService.upsert_fee_rule`), and `app/modules/fees/__init__.py` (public exports).
