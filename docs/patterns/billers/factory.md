# Pattern note: Factory (Biller adapter selection)

- **Module:** billers (`app/modules/billers/factory.py`, `app/modules/billers/config.py`, `app/modules/billers/errors.py`)
- **Owner:** Person C (Abdelrahman)
- **Tests:** `tests/test_billers_factory.py` (14 collected cases), and `tests/hard_cases/test_hard_case_8_add_biller.py` (2), which registers a new biller through `BillerFactory.register()`.

## 1. Problem

Callers need the right `BillerAdapter` for a biller code (`"ELECTROCO"`, `"AQUACO"`,
`"TOPUPNET"`, `"NETCO"`), wired with environment settings such as base URLs,
`BILLER_TIMEOUT_SECONDS`, the TopUpNet callback URL, the NetCo batch folder, and the ElectroCo
API version (`ELECTROCO_API_VERSION=v1` or `v2` with `ELECTROCO_V2_SECRET`). Putting
`if/elif` constructor logic inside `PaymentService` or route handlers would scatter setup
rules, make hard case 8 (adding a new biller) require edits outside `billers/`, and make fake
injection harder.

## 2. Code before

The factory was written together with the first adapter (C4, 15 Dec), so there is no earlier
working version in the repository. This is the design it replaces, shown only to explain the
choice:

```python
# NOT in the repository: the design we did not choose
def adapter_for(biller_code: str) -> BillerAdapter:
    if biller_code == "ELECTROCO":
        if os.environ["ELECTROCO_API_VERSION"] == "v2":
            return ElectroCoV2Adapter(os.environ["ELECTROCO_URL"], 10.0, os.environ["SECRET"])
        return ElectroCoAdapter(os.environ["ELECTROCO_URL"], 10.0)
    if biller_code == "AQUACO":
        return AquaCoAdapter(os.environ["AQUACO_URL"], 10.0)
    raise ValueError(biller_code)
```

Every new biller edits this function, settings are read in several places, and tests cannot
swap in a fake biller without patching it.

## 3. AI prompt and answer

- **Tool:** Gemini Hydrogen. The factory came from the C4 prompt (15 Dec) and was extended in
  C5, C6 part B and C10; full prompts are in `docs/prompt-log.md`.
- **Prompt (C4, summary):** the same prompt as the Adapter note: a senior Python engineer who
  knows the Adapter and Factory patterns builds `BillerAdapter`, the ElectroCo adapter and a
  factory that returns the adapter for a biller code from settings, with no database or
  FastAPI dependency.
- **Answer:** `factory.py` with a per-instance registry (`DEFAULT_REGISTRY` of builder
  functions copied into each `BillerFactory`) and a `register()` method; `config.py` with
  `BillerSettings` and `load_biller_settings()`; tests for each biller code and for invalid
  settings. C10 added the V1/V2 switch in `_build_electroco_adapter`.

## 4. Critique of the AI answers

- **Wrong (C4):** the same 4 `I001` import-order errors as the Adapter note, fixed with
  `ruff check --fix .`.
- **Risky (C10):** the AI could not see `config.py`, `factory.py` and `main.py`, so it
  returned edit snippets for them; they were merged by hand and checked with the factory
  tests, which also cover the V2 secret (`v2` without `ELECTROCO_V2_SECRET` raises
  `ValueError`).
- **Good choice kept:** the registry is copied per `BillerFactory`, so `register()` in a test
  or for a new biller never changes global state. Codes are normalised with `.strip().upper()`;
  an unknown code raises `UnknownBillerError`, an unsupported ElectroCo version raises
  `UnsupportedBillerVersionError`, and `v2` without a secret raises `ValueError`.
- **Trade-off:** `for_biller_code` builds a fresh adapter on each call instead of caching
  one. It avoids shared state between requests; adapters are cheap to build.
- **Not money:** `BillerSettings.timeout_seconds` is a validated positive `float` because it
  is a duration; all money stays `Decimal` inside the adapters.

## 5. Final code

`app/modules/billers/factory.py` (`AdapterBuilder`, `_build_electroco_adapter`,
`_build_aquaco_adapter`, `_build_topupnet_adapter`, `_build_netco_adapter`,
`DEFAULT_REGISTRY`, `BillerFactory.register`, `BillerFactory.for_biller_code`) and
`app/modules/billers/config.py` (`BillerSettings`, `_parse_retry_delays`,
`load_biller_settings`). The payment engine reaches it through `BillerFactory.for_biller_code`
in `app/modules/payments/api.py`.
