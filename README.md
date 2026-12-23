# 十席量化模擬交易台 — M1

An **offline, invented-data-only** Python simulator. Ten synthetic seats vote on a frozen event; an independent risk gate decides whether a simulated day buy-limit order may enter. This is a test harness, not a trading recommendation, validated strategy, live data feed or trading system.

Gate D 訂閱優先離線 adapter：`python -m tenseat.subscription --db gate-d-demo.db demo --now 2026-12-21T00:00:00Z`。只支援 fake／recorded、兩席固定 `2/10 REVIEW`；無 API／真 CLI／憑證／M1 橋接。詳見[繁中操作與限制](docs/GATE-D-OFFLINE-zh.md)。

M2 now adds a separate **offline SEC fixture research demo**: `python -m tenseat.research demo`. It writes only its own research database, uses fake GPT/Gemini-shaped transports and reports `REVIEW / coverage 2/10`; see [M2 scope, commands and limitations](docs/M2-OFFLINE.md). M1 commands and account behavior below are unchanged.

There are no network clients, API keys, broker SDKs, real holdings, real orders, schedulers or deployment components. `FAKE` and all bundled evidence, events, votes and bars are invented. GitHub hosting of this source is separate from running the simulator.

## Reproduce

Python 3.11+; validated on Python 3.13.14, Pydantic 2.12.5, SQLite 3.50.4 and pytest 9.0.2 on Windows. Dependency installation needs a package index or a prepopulated local wheelhouse; simulator commands themselves are offline.

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[test]"
.venv/Scripts/python -m pytest -q
```

From the repository directory, without an editable install, installing `pydantic==2.12.5 pytest==9.0.2` into the venv also suffices. On POSIX, replace `.venv/Scripts/python` with `.venv/bin/python`.

1. Decide **one invented event** (no execution bars, so no fill):

   ```powershell
   .venv/Scripts/python -m tenseat run-once
   ```

2. Replay the bundled chronological event and two invented OHLC bars:

   ```powershell
   .venv/Scripts/python -m tenseat replay
   ```

3. Persist, reopen and report the same account at an explicit simulation time:

   ```powershell
   .venv/Scripts/python -m tenseat --db paper.db replay
   .venv/Scripts/python -m tenseat --db paper.db report --at 2026-01-05T10:30:00+08:00
   ```

4. Export the local JSON fixture and replay it:

   ```powershell
   .venv/Scripts/python -m tenseat fixture | Set-Content -Encoding utf8 fake-replay.json
   .venv/Scripts/python -m tenseat replay --input fake-replay.json
   ```

   Windows PowerShell 5 may write a UTF-8 BOM; the reader accepts UTF-8 with or without a BOM. `--input` always reads a local file, never a URL. `--db` and `--config` are global options, before the subcommand. Default storage is disposable `:memory:`.

## Expected invented replay

Eight BUY and two ABSTAIN votes pass with a denominator of ten. The first bar opens at USD 99 below the USD 100 limit: 101 shares cost USD 9,999 plus a USD 1 fee, leaving USD 90,000 cash. At its USD 102 close, unrealized P&L is USD 302 including the entry fee.

The next bar gaps below the USD 95 stop to USD 94. After 0.1% exit slippage and conservative cent rounding the sell price is USD 93.90. Final cash/equity is **USD 99,482.90**, realized P&L **−USD 517.10**, unrealized P&L zero, total fees **USD 2**, and no position remains. Drawdown is approximately **0.8166%** from the marked USD 100,302 equity high, not merely the loss from initial capital. The report includes all ten revealed votes, reasons, snapshot/config versions, fills, positions, cash, equity, fees, P&L, unit NAV, current and maximum drawdown, halt reasons and reconciliation errors.

## Frozen voting and risk rules

| Rule | M1 behavior |
| --- | --- |
| Snapshot | Pydantic frozen models, nested tuples and canonical SHA-256 content hash. Event, supplied evidence, quote timestamp, plan, 05:30 `Asia/Hong_Kong` cutoff and full versioned config are stored once in SQLite. Hong Kong is fixed UTC+08:00; no Windows timezone database is needed. |
| Identity and resume | Account-wide `(event.id, strategy_version)` is permanent. A changed snapshot or config cannot replace it or create a second entry, including after a closed position. A changed snapshot returns `REVIEW / SNAPSHOT_CONFLICT`; replay stops on conflict. Same-input replays, including identified deposits, are idempotent. The actual `decided_at` is persisted; execution bars must be strictly later than that decision and the cutoff. |
| Commit then reveal | Every seat's SHA-256 commitment must be durable before any reveal. Reveals verify exact vote plus nonce. Commitments and finished reveals cannot be replaced. `unfinished_seats` plus `begin_event`, `commit_vote`, `reveal_vote` and `finalize_event` support restart at any seat. `run_once` is the convenience API using deterministic **test-only** nonces. |
| Ten ordinary votes | Seats 1–10 choose BUY, NO_BUY or ABSTAIN. Eight BUY votes are required; abstentions retain the denominator. A skeptic's NO_BUY is one ordinary vote, not a veto. No real analyst agents or model calls are implemented. |
| Review precedence | Missing/timeout votes, missing evidence, critical unverified data, BUY support that is missing/unverified, lookahead, stale data, snapshot conflict, explicit risk veto or account halt block buys regardless of count. The fake timeout is an explicit input flag; there are no timers or background seat jobs. Missing commitments prevent reveals; an incomplete commit round reports missing votes rather than fabricating ballots. |

Data published after the event-day 05:30 HK cutoff is rejected even if it is present when replay runs. Quotes must also be as of the cutoff. Decision time must be at or after cutoff and on that HK calendar day; the default maximum quote age is 3,600 seconds. All timestamps require offsets and comparison uses actual instants. The injected clock, not system wall time, governs decisions, execution, aging and reports.

Evidence IDs are exact supplied identities. Shared evidence among BUY seats requires **each affected BUY seat** to supply an additional verified ID, unique among BUY seats and explicitly marked `independent=true`. `independent` defaults to false; invented fixtures explicitly set it. Different prose, different seats, or an unsupported assertion are not extra support. M1 never infers semantic equivalence between distinct IDs or verifies real-world provenance: a human/data producer must assign honest IDs and independence flags. All supplied future-published evidence is rejected, even if unused.

## Portfolio and execution mechanics

All defaults are **test-only**: USD 100,000 cash; per-entry risk 1% of equity; aggregate per-symbol concentration 10% of equity; flow-adjusted maximum drawdown 10%; USD 1 fee per buy and per sell; 0.1% sell slippage. There is no buy slippage. The **account drawdown limit is fixed at account creation**, retained on restart and reported separately; later event configs cannot loosen it or choose a different threshold for a gap versus an intrabar exit. Account dollars use Decimal; ledger, fills, position cost and cash use integer cents; shares are positive integers. Binary float money, NaN/infinity, unknown fields, boolean seat IDs, invalid OHLC and sub-cent input prices are rejected. Fees round upward to cents, sells/slippage downward to cents. Deposits round to the nearest cent and must remain positive after rounding and fit SQLite integer cents.

For execution entry price `P` cents, stop exit `S = floor(stop * (1 - sell_slippage) * 100)`, fee `F` cents, equity `E` cents, existing symbol exposure `X` cents, cash `C`, already-open positions' total frozen exit-fee reserve `R`, risk fraction `r` and concentration `c`:

```text
cash_shares          = floor((C - R - 2*F) / P)
risk_shares          = floor((E*r - 2*F) / max(1, P - S))
concentration_shares = floor((E*c - X - F) / P)
shares = max(0, min(cash_shares, risk_shares, concentration_shares))
```

Zero shares reject without a fill or fee. Both entry and future exit fees are reserved in cash, including exit fees for existing positions; estimated stop-exit slippage is included in risk sizing. Thus USD 100 cannot buy one USD 99 share with USD 1 per-side fees, while USD 101 can. A recovered original-M1 position lacking that reserve is still allowed to exit: any fee shortfall is recorded as negative cash (an explicit simulated fee liability), with a permanent `FEE_DEFICIT` halt. Fees are never silently waived and holdings are never stranded by an expense. Risk is a sizing estimate; a gap through the stop can lose more. Concentration is checked on entry and includes existing positions in the same symbol; subsequent market movement may move it above the entry cap. There is no separate aggregate portfolio stop-risk cap.

1. A buy-limit is valid only on its event's HK calendar day. An open below/equal limit fills at open; otherwise a low touching the limit fills at limit. An open at/below the required stop invalidates entry. No fill exceeds the limit. Orders are all-or-none, one entry and at most one full exit per event/strategy.
2. On a fresh simultaneous bar batch, **all positions** are marked at open for sizing and gap stops exit first. Other intrabar exits run **after all new entries**: new entries cannot use this bar's future close or uncertain intrabar sale proceeds. The entire batch is marked at close and all exits finish before close drawdown is evaluated; there are no per-position hybrid open/close NAV checks. This deliberately conservative ordering may skip a trade that a known tick path would permit. Stops gap at `min(open, stop)` minus sell slippage. If stop and target both occur, **stop first**. An entry-bar low through stop is conservatively assumed to follow entry and is reported as `ENTRY_BAR_AMBIGUITY_STOP_FIRST`, even if the low might have preceded a touch entry.
3. A target reached on a touch-entry bar is not presumed to follow the entry; M1 retains the position and reports `ENTRY_BAR_TARGET_ORDER_UNKNOWN`. That reason remains in the final audit trail even after a later exit. An open-entry bar can reach target after open. Later-bar targets fill at target less slippage, even on a favorable gap. Optional maximum holding days count HK **calendar days** from entry and exit at the supplied close after that elapsed period. Stops/targets take priority. A sub-cent net exit after slippage may round conservatively to zero cents; full fees still apply.
4. Position marks use the last supplied **fresh** bar close. An explicitly stale input bar/decision quote persists a `STALE_PRICE` halt and never updates marks or fabricates exits. **Aging of previous marks alone** is a temporary valuation/data-availability block: actual buys and deposits wait/refuse until fresh trusted quotes arrive. It does not permanently halt an overnight portfolio merely because the next symbol's simultaneous quote has not yet been processed. Morning event approval is provisional; actual entry still requires fresh portfolio valuations. Fresh quotes may exit after a persistent halt; a corrupt ledger permits no execution. Deposits never clear persistent halts, and there is no unhalt command.
5. Deposits issue new units at pre-flow unit NAV and journal the issued units atomically. Current/max drawdown use the unit NAV high-water mark; deposits cannot reset loss history or clear a halt. Deposits are refused for stale valuations, ledger mismatch or nonpositive NAV. Withdrawals are out of scope.

The stream must already be chronological; it is never silently sorted. Execution-bar timestamps must **strictly follow both cutoff and actual decision time**, and must not exceed the injected clock. The timestamp is a completed simulated bar; intervals/ticks are not modeled, so callers must supply the next eligible bar rather than one spanning a decision. Exact already-processed records can be replayed idempotently, while changed bar IDs fail. `replay` groups contiguous same-instant bars into one atomic valuation/execution batch; provide every symbol's simultaneous bars together, with at most one bar per symbol/instant. `process_bars` is the equivalent embedding API. Separate `process_bar` calls never permanently halt solely because another quote is arriving, but may defer new entries if a same-instant close has already been used; use batches for accurate simultaneous entries.

The Engine/storage boundary durably enforces **one observation per exact symbol and UTC instant**, independent of the caller's bar ID or timezone offset. A different ID for an already processed symbol/instant is rejected before any state change, even with identical OHLC or after restart; it cannot reinterpret an ambiguous entry bar as a profitable later bar. Exact same-ID/payload retries remain no-ops. The UTC identity retains microseconds and commits/rolls back with the bar and financial transaction. Opening a pre-guard M1 database transactionally backfills identity records from its stored bars; conflicting legacy symbol/instant histories fail closed with an instruction to use a new simulation database. No historical bar or financial record is deleted, selected over its conflicting peer, or automatically repaired.

`replay` treats the end of its input as the end of that simulated day and expires remaining day orders. To pause mid-day with unfilled orders, use the Engine APIs and reopen the same database rather than ending a partial day through `replay`. Both cross-run positions and partially revealed seat rounds persist. Original-M1 approved orders without recorded decision times fail closed with `DECISION_TIME_UNKNOWN`; existing positions may still exit.

## Local JSON and APIs

`fixture` prints the complete Pydantic-compatible replay schema. Event records have `kind: "event"`, `at`, `event` and `votes`. Bar records have `kind: "bar"` and `bar`; its `at` is the timestamp of an already completed bar. A deposit record is `{"kind":"deposit","id":"fake-deposit-001","at":"2026-01-05T10:30:00+08:00","amount":"1000.00"}`. Deposits now **require a stable unique ID**: exact ID/instant/rounded-cents retries are no-ops, and changed content conflicts before mutation. Different genuine deposits need different IDs, even at the same instant. Full-stream preflight validates money, required IDs, conflicting IDs/bars and duplicate vote seats before applying any record; a dynamically refused deposit raises an explicit error rather than being dropped. This is preflight plus per-action atomicity, not whole-stream rollback. `run-once --input` takes `at`, `event` and `votes` (optional `kind: "event"`). Monetary JSON values should be decimal strings.

`--config` accepts local JSON using the fields in `tenseat.models.Config`; omitted fields keep test defaults. Version any deliberate config change. Pending orders/positions retain their frozen sizing plan and costs; new events use the current config. The initial account drawdown limit and persistent halts survive later config changes.

`Engine(Store(path), injected_clock, Config(...))` is the embedding interface. `run_once`, `process_bar`, `process_bars`, `report`, `deposit` and `expire_day` are synchronous. `deposit(amount, deposit_id="stable-id")` offers durable retry protection; omitting the ID is reserved for deliberately distinct manual API cash flows and has no retry deduplication. `Store.close()` closes the connection. Never share one connection concurrently between threads; separate processes/connections serialize mutations with `BEGIN IMMEDIATE` and database uniqueness constraints. Reports run all reads inside one consistent read transaction and **never write account state**. They distinguish `persisted_halt_reasons` from read-time `observation_reasons`; a later stale observation cannot poison an earlier valid resume. The local database is the authoritative recovery record; keep it private.

## Atomicity, verification and boundaries

Every execution batch wraps its fills, cash ledger, position mutations, order states, marks and processed-bar records in one SQLite transaction. Injected failures after fill, ledger, position and before commit prove rollback and safe retry. Deposit identity, unit issuance and ledger updates commit/roll back together. Every vote commit/reveal is its own transaction. Reconciliation compares cash against ledger, units against flow journal, deposit identities against flows, fill gross/fees against ledger, run snapshot hashes and identities, and open positions' symbol/frozen plan/entry time against the authoritative run and unmatched buy. A mismatch persistently halts execution at the next mutation boundary; read-only reports expose it immediately as untrusted. M1 is not a tamper-proof accounting/audit service or a migration tool for arbitrary databases.

Actual verification on 2026-12-16: **135 pytest cases passed**, with socket connections, DNS and UDP sends blocked by an autouse fixture. Coverage includes 7 vs 8 votes, fixed denominator and ordinary skeptic, veto/missing/timeout/data verification, exact duplicate support and independent additions, cutoff/lookahead/offsets, commit/reveal protection and restart, cash/risk/concentration sizing, zero shares, limit fills and expiration, costs/P&L, gap and simultaneous stop/target, retained entry ambiguity, no same-bar future-close/exit-cash reuse, holding period, stale and drawdown halts, replayed deposits and unit reconciliation, complete-stream preflight, instrument/plan corruption refusal, buy/exit/deposit transaction failpoints, immutable account drawdown thresholds, read-only consistent reports under a concurrent writer, simultaneous multi-symbol valuation, penny/legacy-deficit exits, durable symbol/UTC-instant uniqueness and legacy conflict handling, changed-snapshot/config double-entry prevention, deterministic replay/restart and CLI round trips. Run `python -m pytest -q` to obtain current results.

Limitations: no exchange session/holiday calendar (HK dates are simulation partitions), corporate actions, dividends, shorting, FX, fractional shares, volume/queue modeling, partial fills, intrabar path reconstruction, taxes, real evidence verification or performance claims. Drawdown observes supplied fresh opens/closes and actual fills; no unsupplied intrabar account values are invented. Stop gap losses can exceed the budget. Fixed fees/slippage and synthetic prices are assumptions, not calibrated brokerage costs. No live verification, services, real trades or deployment were performed.
# Manual SEC sample collection and offline derivation

The one-shot collector is described in [docs/SEC-COLLECTOR.md](docs/SEC-COLLECTOR.md).
It is separate from the M1 ledger and the M2 model runner. One earlier authorized
SEC collection is saved locally with historical result NOT_PASSED. Subsequent
offline derivation reuses those frozen bytes and existing IANA data, with bounded
static-source excerpts for four 10-Ks; Nokia 20-F remains unsupported. This does
not represent a new online collection, complete Item parsing, historical PIT or
browser visibility after scripts run. See the versioned reports under `testing`;
the native HTML hiding correction still requires independent review.

### Offline static 10-K sections and period text diff

Run only against the saved collector manifest; no download or dependency installation is required:

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python -m tenseat.research.sections .sec-local/run-20261221T083215346603.json .sec-local/derivations/sections-v2-new.json
.venv/Scripts/python -m pytest -q tests/test_sections.py
```

Choose a new output name each time. Existing outputs are refused. Version `10k-static-v2` uses normalization `adjacent-inline-block-whitespace-v2`: inline text/entity callbacks concatenate before whitespace collapse, while block and table-cell boundaries supply separators. Markup-only changes do not split words, numbers or punctuation. Tables are emitted by row as `kind=table_row`; cell relationships and XBRL/accounting interpretation are unsupported. Item 8 is text only. No investment advice is produced.

Each section has `text_coverage` with included/excluded/source character counts (entity-decoded, before whitespace collapse, including the heading), table block counts, and exclusion reasons; `omissions` provides exact raw byte spans and SHA256 hashes. Four saved filings recover the material prose lost in v1; every remaining excluded text token in the twenty focus sections is independently checked to be page furniture. Actual saved-source sections retain `PARTIAL` because those tokens are excluded; unexcluded synthetic sections can report `STATIC_TEXT_EXTRACTED`. Neither status interprets financial data. `TEXT_DIFF_COMPLETE` means the complete extracted block sequences were compared without cap truncation. Canonical Item titles, non-link/non-navigation context, nonempty body text, unique headings and adjacent Item order are required; unsupported templates fail closed.

The CLI disables sockets and applies a 512 MiB process cap; input/node/depth/diff/output caps remain explicit, and there is no wall-clock deadline. Full texts remain ignored under `.sec-local`; tracked evidence contains only small summaries and synthetic tests. See [Chinese coverage, before/after evidence and limitations](docs/10k-sections-v2-zh.md) and `testing/sections-v2/summary.json`. Original v1 evidence and the 33 frozen inputs are preserved. Saved-source tests skip explicitly when private raw files are unavailable. The complete offline suite is `.venv/Scripts/python -m pytest -q -p no:cacheprovider`; its autouse fixture blocks connection, DNS and UDP calls.
