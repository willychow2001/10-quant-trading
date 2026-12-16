# M1 verification — 2026-12-16

Workspace: `C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton`.

Environment: Windows, Python 3.13.14, SQLite 3.50.4, Pydantic 2.12.5, pytest 9.0.2. The repository initially contained only its Git metadata and initial commit; no existing source or SOUL file was modified.

## Executed checks

1. `.venv/Scripts/python -m pip install -e ".[test]"` — succeeded, editable package built and installed. Package installation used the package index; simulation execution did not use a service.
2. Baseline `.venv/Scripts/python -m pytest -q` — 77 passed; **post-review suite: 123 passed in 1.36s**, with an autouse fixture rejecting socket connections, DNS resolution and UDP sends for every test.
3. Documented PowerShell `fixture`, persisted `replay --input`, and reopened `report --at 2026-01-05T10:30:00+08:00` — succeeded; parsed report objects were exactly equal. Final cash USD 99,482.90, realized P&L −USD 517.10, fees USD 2, two fills and no open positions.
4. `git diff --check` — passed. Local virtual environment, caches, package metadata and SQLite databases are ignored; temporary CLI JSON output is removed from the deliverable.

## Review coverage

Tests exercise vote thresholds and denominator, ordinary skeptic vote, risk veto and review precedence, timeout/missing/unverified inputs, exact evidence duplication and explicit independent additions, cutoff and lookahead, immutable snapshot/commit/reveal and interrupted-seat recovery, cash/risk/concentration sizing, zero-share refusal, improved-open/touch/day-expiry fills, costs/P&L, gap and stop/target ordering, entry-bar ambiguity, no sizing from future close/uncertain same-bar exit proceeds, target and holding exits, stale/drawdown halts, deposits/unit NAV and unit reconciliation, corrupt-ledger refusal, atomic rollback of buys and exits at four failpoints, deterministic replay/restart, snapshot/config double-entry prevention, input validation and CLI persistence.

## Independent-review fixes

Both GPT and Gemini Neon reviewed baseline commit `130713046f22ed826a0bdef81e995a05e3714064` and requested changes. This worker assessed all findings as valid; the fixes and additional regression cases are in `tests/test_review_regressions.py` (the original cash-sizing test also now requires the exit-fee reserve).

| Finding group | Fix and executed evidence |
| --- | --- |
| GPT deposit replay/preflight; Gemini P1-1/P2-3 | Replay deposits require stable IDs; a durable identity/ledger row is committed atomically. Exact retries return before chronological mutation; changed content conflicts. Deposit-only, mid-stream, trailing and suffix replays survive SQLite restart without duplicate cash. Invalid NaN/infinite/non-numeric/nonpositive/round-to-zero/overflow/float/bool amounts, duplicate seats, conflicting IDs/bars and split simultaneous batches fail full preflight with no earlier stream application. A refused live deposit raises explicitly. Deposit failpoint proves identity/units/ledger rollback together. |
| GPT position identity/reconciliation | Reconciliation verifies run hashes/keys, position symbol, frozen event/config and entry time against snapshot and buy fill, and deposit identities against flows. Symbol, stop, config, entry-time, malformed-plan and snapshot corruptions are refused before marks/exits; reports are untrusted and the mutation boundary persists LEDGER_MISMATCH. |
| Gemini P1-2: report writes/torn reads | `report` uses a single read transaction for every query and performs zero account writes. A stale 12:00 inspection leaves the saved 10:00 account unchanged and a fresh 10:10 resume unhalted. WAL concurrent-writer regression confirms a report sees one coherent pre-deposit SQLite snapshot rather than torn cash/ledger values. Zero-unit corruption returns untrusted/null NAV instead of dividing by zero. |
| Gemini P1-3/P1-4: stale sequencing/hybrid drawdown | Simultaneous bars are processed in an atomic batch; all open marks precede sizing and all close marks/exits precede the close risk check. Prior-quote aging is an entry/deposit valuation block rather than a permanent halt. Explicit stale inputs still persist their halt. Overnight same-instant multi-symbol refreshes do not self-halt; swapping hold/target event IDs produces equity 100000, drawdown 0, max drawdown 0 and no halt in both same-symbol and multi-symbol cases. Batch failpoint rolls back both symbols together. |
| Gemini P2-1/P2-2/P3-1/P3-2 and hardening | Cash sizing now reserves existing exit fees and both new-side fees; a USD 101 account can buy USD 99 and pay both USD 1 fees even with a zero-cent penny-gap exit. A seeded original-M1 unreserved position exits with cash -0.51 and an explicit FEE_DEFICIT halt instead of stranding. Actual decision time is persisted; a completed same-instant bar cannot enter. Ambiguity reasons survive later exit. One initial account drawdown threshold applies consistently across gap/close/restart/config changes. Boolean seats are rejected, ledger unit summation orders by ID, rollback checks transaction state, and the offline socket guard includes DNS/UDP. |

### Independent reproducer rerun

Ran the original GPT reproducer from a temporary copy with **only stable deposit IDs added**, as now required by the validated replay schema; the supplied original report/script were not modified. Command: `.venv/Scripts/python -B C:/Users/VisMed/AppData/Local/Temp/m1_gpt_crosscheck_with_ids.py`.

```text
deposit_only_replay 150000 150000 []
risk_100_stop_80 49
invalid_deposit_partial_apply ValidationError ... fills=0
symbol_mismatch False ['position identity or frozen plan mismatch'] 1 WRONG
nav_deposit_example 92000 142000 0.92 0.9199999999999999999999999999
  drawdown=0.1007323943661971830985915494 halt=['DRAWDOWN']
```

The full deposit-containing replay no longer throws; the persisted full/suffix restart regressions also assert report equality. Documented prefix end-of-day expiration and exact duplicate-bar no-op behavior remain unchanged (reviewers classified them as non-bugs). Gemini's reported scenarios are implemented as targeted regression tests, including the same numerical hold/target and legacy-fee cases.

### Conservative choices and compatibility

Deposit replay IDs are now mandatory because equal timestamp/amount cannot distinguish a genuine second deposit from a retry. Manual `deposit` calls may omit an ID only when each call intentionally represents a distinct flow. New buys reserve exit fees; negative cash is allowed only to account honestly for an already-held position's exit expense, followed by a persistent halt. Recovery of an insolvent account is outside M1.

The account-level drawdown limit is fixed at creation to avoid phase-dependent position thresholds and later config changes erasing protection. Prior-mark aging is transient missing valuation data, while actual explicitly stale input remains a persistent halt; no deposit or report clears a persisted halt. Same-instant symbol bars must be contiguous in replay and should be supplied with `process_bars` in embeddings. Singleton calls may conservatively defer same-instant new entries rather than use a previously processed symbol's future close. Bars must strictly follow recorded decision time; interval/tick-level eligibility is outside the supplied OHLC schema. These choices and migration behavior are documented in README.md; no reviewer finding was dismissed.

## Remaining boundaries

Independent GPT and Gemini Neon **rechecks of the fixes** are pending with the coordinator; their baseline reviews are complete. No independent approval of the final fixes is claimed by this implementation worker. No live data, real accounts, real trades, scheduling or deployment were accessed or performed.

The owner-requested private GitHub repository creation and push are **deferred pending those reviews and coordinator authorization**. The worker performed read-only GitHub authentication/name checks, but created no repository and pushed no code. Conservative assumptions and unsupported trading/accounting mechanics are documented in README.md.
