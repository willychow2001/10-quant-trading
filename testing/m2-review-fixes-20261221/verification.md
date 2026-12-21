# M2 Neon review fixes — 2026-12-21

Workspace: `C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton`.
Branch: `feat/m2-offline-sec-research`.
Reviewed baseline: `f887ccdb6e6a843b77058977f162158ddb045dfb`.
Fix commit: resolve the commit containing this new evidence with `git log -1 --format=%H -- testing/m2-review-fixes-20261221/verification.md`.
Review input: `C:/Users/VisMed/AppData/Roaming/orca/chat-scratch/7018fdfe18cfc6052c4ec5b15dc1e9db/M2-offline-review-task_277448e186c2.md` (Neon **CHANGES REQUESTED**).

## Reproduction and corrections

Before changing production code, eight new regression cases failed against `f887ccd`: two noncanonical dates, five invalid time-source cases, and direct artifact insertion. See [captured failing reproduction](reproduction.txt). The corrected disjoint-span and DST tests also replace the earlier insufficient fixtures; their old names/descriptions were not proof of those cases.

| Finding | Change and regression evidence |
| --- | --- |
| F1 — lexical period comparison | Enforce canonical `YYYY-MM-DD` in ingestion and parse dates when comparing prior/current or amendment periods. Tests reject compact ISO and ISO-week dates, including the reversed-period reproducer, plus canonical reversed dates. |
| F2 — supporting provenance | Require canonical per-kind SEC URLs and `accepted <= first_seen <= fetched_at <= cutoff` for every archived time-source body version. Invalid or naive source timestamps return `TIME_UNVERIFIED`. Tests exercise ingestion and direct eligibility checks for before-acceptance source bodies, empty/foreign URLs and both naive observation fields; existing late-source/cutoff tests remain. |
| F3 — raw registration bypass | Generic `put('artifact', ...)` is refused. Freeze loads artifact-kind objects, requires a matching raw blob/hash and re-ingests original bytes to validate the full manifest, spans and family. Tests reject generic objects, legacy artifact records with missing/corrupt blobs, and a forged family even when the original raw blob exists. Failed freezes create no run. |
| F4 — misleading coverage | Seat 1 now cites only Item 1 and seat 10 only Item 1A; the test asserts both valid results and nonempty disjoint citation-ID sets before checking shared-family rejection. DST fixtures use a synthetic Eastern `tzinfo` and matching UTC candidates chosen for fold=0, so removing the fold ambiguity guard would make the tests fail; a positive unambiguous winter conversion is also asserted. The separate missing-NY-data test remains. These are algorithm tests, not installed IANA database acceptance. |
| Scoped hygiene | Parser v2 stops Items before the next Part/Item heading without leaking the next opening heading tag; quarterly assertions check raw and normalized boundaries. Amendment scope must be a nonempty list of strings, with string/dict/numeric/nested-list rejection tests. Run deletion, identity changes and reopening after closure are blocked by new triggers and tested across reopen. Valueless style attributes are handled. Optional raw SGML records are checked/hashed and tested. Dependency sets for repeated families are unioned rather than overwritten (current ingested dependencies still default to empty). |

Parser version changes are explicit: v1 artifact records are not silently rewritten to v2. Their original frozen reports remain stored; changed parser evidence requires a new revision and cannot rebind an existing run hash. The new persistence triggers install on reopening existing research databases without modifying stored research content.

## Final checks

1. `.venv/Scripts/python -m pytest -q --tb=short`: **214 passed in 38.51s** — 135 unchanged M1 cases and 79 research cases. See [final pytest output](pytest.txt). An earlier targeted pass was 78 research cases before adding the last canonical reversed-date test.
2. `.venv/Scripts/python -m compileall -q tenseat/research tests/test_research.py`: passed.
3. `.venv/Scripts/python -m tenseat.research demo --db :memory:`: `REVIEW`, `coverage=2/10`, `revealed_in_m1=0`.
4. `git diff --exit-code ebe6ef232cff24725be3d34074cb9cf70445741f -- tenseat/__init__.py tenseat/__main__.py tenseat/cli.py tenseat/engine.py tenseat/fixtures.py tenseat/models.py tenseat/store.py tests/conftest.py tests/test_engine.py tests/test_review_regressions.py tests/test_bar_identity.py`: passed; M1 source and original tests remain unchanged. The existing socket/DNS/UDP guard remains enabled.
5. `git diff --check`: passed. No dependencies installed/changed, provider SDKs or keys accessed, live calls made, shared M1 ledger initialized, push or PR created.

## Remaining acceptance

Separate **Gemini 4 Neon recheck is pending**; this worker does not claim an independent PASS. The earlier planning PASS and the reviewed baseline's 196 passing tests are distinct from acceptance of these fixes. Scope limitations in [M2-OFFLINE.md](../../docs/M2-OFFLINE.md) remain: local invented fixtures, narrow HTML parsing/annotated amendment completeness, no numeric/iXBRL-context analysis, no real SDK/tokenizer/billing implementation, absent host NY timezone data, and no M1 session/bridge integration. These changes add no live SEC/provider access or trading authority.
