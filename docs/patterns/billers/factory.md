# Pattern note: Factory (Biller adapter selection)

- **Module:** billers (`app/modules/billers/factory.py`, `app/modules/billers/config.py`, `app/modules/billers/errors.py`)
- **Owner:** Person C (Abdelrahman)
- **Tests:** `tests/test_billers_factory.py` (confirm exact path; attached copy was `test_billers_factory_2.py`: 11 test functions, 14 collected cases including 4 parametrized invalid-timeout cases)

## 1. Problem

Callers need the right `BillerAdapter` for a biller code (`"ELECTROCO"`, `"AQUACO"`,
`"TOPUPNET"`, and `"NETCO"` once registered), wired with environment settings such as base
URLs, `BILLER_TIMEOUT_SECONDS`, callback URL, and ElectroCo API version flags
(`ELECTROCO_API_VERSION=v1` or `v2` with `ELECTROCO_V2_SECRET`). Putting `if/elif` constructor
logic inside `PaymentService` or route handlers would scatter setup rules, make Hard Case 8
(adding a new biller) require edits outside `billers/`, and make fake injection harder.

## 2. Code before

TDD status: `UNKNOWN`. No git history, branch name, or pre-refactor version was attached, and
`docs/prompt-log.md` was not attached in this session. Following the
`chain-of-responsibility.md` format, no "before" version or commit hash is recorded here.

*(If `BillerFactory` was built with TDD red/green/refactor commits, replace this section with
the green-commit code and branch/commit evidence matching `state-pattern.md`.)*

## 3. AI refactor prompt and answer

- Tool: `UNKNOWN`
- Prompt: `UNKNOWN` (`docs/prompt-log.md` was not attached)
- Answer: `UNKNOWN`

See `docs/prompt-log.md` for the team AI use log.

## 4. Critique

- **Registry-based lookup:** `DEFAULT_REGISTRY: dict[str, AdapterBuilder]` maps normalized
  uppercase biller codes to `Callable[[BillerSettings], BillerAdapter]` builder functions.
  `BillerFactory.__init__` copies `DEFAULT_REGISTRY` into `self._registry`, so calling
  `register(biller_code, builder)` in tests or extensions does not mutate global state.
- **Explicit validation and errors:** Both `register` and `for_biller_code` normalize with
  `.strip().upper()`. Unknown codes raise `UnknownBillerError`, unsupported ElectroCo
  versions raise `UnsupportedBillerVersionError`, and `ELECTROCO_API_VERSION=v2` without
  `ELECTROCO_V2_SECRET` raises `ValueError`.
- **Clean V1/V2 swap:** `_build_electroco_adapter` isolates version selection so upgrading
  from ElectroCo V1 to V2 (with piaster conversion and HMAC signing) requires no changes in
  `PaymentService` or other modules.
- **Non-monetary `float` vs. `Decimal`:** `BillerSettings.timeout_seconds` uses a validated
  positive finite `float` because it is an HTTP timeout duration, not money; monetary values
  remain `Decimal` inside the adapters and domain types.
- **Gaps in the attached snapshot:** `factory.py` currently registers `ELECTROCO`, `AQUACO`,
  and `TOPUPNET`, not `NETCO` yet (and `config.py` does not yet include `netco_batch_dir` or
  `TOPUPNET_CALLBACK_TIMEOUT_SECONDS`). Update this note once those changes are committed.
- **Fresh instance per lookup:** `for_biller_code` invokes `builder(self._settings)` on every
  call rather than caching adapters. That avoids shared mutable state across requests, though
  adapters should stay lightweight.

## 5. Final code

See `app/modules/billers/factory.py` (`AdapterBuilder`, `_build_electroco_adapter`,
`_build_aquaco_adapter`, `_build_topupnet_adapter`, `DEFAULT_REGISTRY`, `BillerFactory`),
`app/modules/billers/config.py` (`BillerSettings`, `_parse_retry_delays`,
`load_biller_settings`), and `tests/test_billers_factory.py`.