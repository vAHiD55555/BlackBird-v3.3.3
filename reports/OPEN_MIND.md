# Open Mind — build report

Branch: `feat/open-mind` (from `master`). Paper only. Every rule ships disabled.

## What works

1. **One source of truth.** `constitution/constitution.yaml` holds 9 articles and
   12 clauses with bounded parameters, an enforcement point (`module` + `stage`)
   and a declared test per rule.
2. **Strict loader.** `blackbird/rules/yamlite.py` is a stdlib-only YAML subset
   reader. Anchors, tags, tabs and multi-document input raise `YamlError`; the
   project keeps zero dependencies.
3. **Strict schema.** `blackbird/rules/schema.py` refuses unknown fields, unknown
   parameters, out-of-range values, duplicate ids, a wrong article count, a
   `proven` rule without a test, and `mode != paper`.
4. **Declarative engine.** `blackbird/rules/engine.py` reads every threshold from
   the constitution. `ConstitutionEngine.evaluate` mirrors `RuleBook.evaluate`
   step by step (same EMA/ATR helpers, same rounding, same order of filters).
5. **Parity.** `tests/test_rules_parity.py` replays 1,880 bars of a recorded
   1h candle set. Result: **1,126 proposals, 1,126 identical, 100.0% match**
   (side, entry, stop, target and confidence equal; position size equal too).
   `RuleBook` stays the reference.
6. **Dry run.** `ops.dryrun()` replays an edit over stored candles and returns
   trades, expectancy in R, max drawdown, edge/cost ratio and the honest cost
   (0.22% market, 0.18% maker entry). It never enables anything. On the 4,000
   stored BTCUSDT 1h candles the default rule gives 154 trades,
   **expectancy −0.0245R**, max drawdown 5.94%, edge/cost 4.95×. So the enable
   gate correctly refuses the default rule: the dry run is not positive.
7. **Proof ledger.** `ops.run_proofs()` really executes each declared test module
   and writes `constitution/proofs.json`. `ops.proof_report()` marks a rule
   enableable only when its declared test exists and passed.
8. **Enable gate.** `ops.enable()` refuses unless every article has a green proof
   and the current parameters produce a positive-expectancy dry run with at least
   one trade. Enabling is refused by the server for any role below admin.
9. **Versioning.** Every edit, enable, disable and rollback appends
   `constitution/history/vNNNN.json` plus a YAML snapshot and a line in
   `index.jsonl`. Rollback writes a new version; old files are never touched.
10. **Monitoring.** `ops.compliance_replay()` counts proposals and every block
    reason (daily cap, cooldown, ATR below cost, edge below 1.5× cost, wrong
    regime, warm-up). `ops.drift_check()` compares the constitution with
    `LiveConfig` and reports parameters the engine never reads.
11. **Panel.** `/openmind` (session required, linked from the rail) with three
    parts: Rule Studio, Proof ledger, Monitoring, plus the version history.
    Data comes from `/api/openmind*` which call the real engine and the real
    constitution — no mocks. UI is Persian, reuses the existing design tokens,
    works in light and dark, and has no inline script.

Checks run: schema suite, parity suite, the full `unittest` suite (**166 tests,
OK**), and the HTTP routes against a live process: `/openmind` redirects without a
session, `/api/openmind` and `/api/openmind/dryrun` answer 401 without a session,
and both static files return 200. The page itself could not be opened because the
dashboard needs a Google session, so nobody has looked at the rendered panel.

On master the public entry is the AngryBird gate (`run_dashboard.py`), which
proxies the BlackBird server. `/openmind` sits behind that gate like every other
dashboard page.

## What is unproven

| Rule | Why unproven |
|------|--------------|
| A9.c1 — promotion needs ≥ 77% council approval | The threshold exists in `blackbird/ministry/`, but no test proves the trading cycle refuses below it. |
| A9.c2 — every trade and financial day reported to Telegram + council copy | Reporting code exists; nothing asserts the trader cannot skip it. |
| C9 — lawyer confirms no conflict before each trade | `blackbird/legal/` exists but the trade path never calls it. |

These three are marked `status: unproven` in the YAML, so the panel greys out
their switches and shows the reason. They do not block enabling the engine,
because they do not gate a trade today — the gate is per rule, not cosmetic.

## What is still hardcoded

1. **The live runner does not use the constitution engine yet.** `run_live.py`
   and `live/runner.py` still build `RuleBook`. The constitution engine is used
   by the dry run, the backtest path and the panel. Parity is proven, but the
   swap is a separate change and was not made here.
2. **A8 session parameters** (`session_ttl_sec`, `session_absolute_ttl_sec`) are
   declared and bounded but `security/access.py` still uses its own constants
   and env vars.
3. **A4–A7 limits** are declared and compared against `LiveConfig` by the drift
   check, but `LiveConfig` remains the runtime input for `RuleBook`.
4. **Funding (C8)** is charged only in the research engine (`scripts/`), not on
   the live/paper path.
5. **Not in the constitution:** minimum notional, stale-price window,
   consecutive-loss cooldown, council ratio internals, bank promotion thresholds.
   They are still constants in `live/risk_limits.py`, `live/config.py` and
   `ministry/`.
6. **Dry-run data** comes from `var/cache/m3lab/` when present, else from
   `tests/fixtures/candles_openmind.json` (2,000 synthetic 1h candles, seeded).
   The synthetic source is reported in the payload only indirectly (bar count),
   so treat the dry-run numbers as a smoke test, not as an edge estimate.

## Branch base and the one borrowed fix

`feat/open-mind` is based on `master` (`75a41dd`). Master's cost model still
charges `2·maker_fee + slip` (0.09%) and has no maker-entry variant, so A1's
0.22% rule cannot be true there. The branch therefore carries the reviewed cost
fix (`7111dac`: taker on both legs, `round_trip_cost_for`) as a separate first
commit. Drop that commit if the fix lands on master first.

## Needs from the user

- Confirm the admin role set that may edit the constitution. The panel currently
  maps edits to `admin` and dry run/proofs to any signed-in member.
- Decide whether to swap `LiveConfig`/`RuleBook` for the constitution engine in
  the live runner. That is the next real step; without it the constitution is the
  source of truth for the panel and the backtest, not yet for the trading loop.
- The dry-run numbers come from the stored BTCUSDT 1h window in
  `var/cache/m3lab/`. If that cache is absent, the panel falls back to 2,000
  synthetic candles. Replace it with a longer, frozen window before you trust any
  expectancy number.
