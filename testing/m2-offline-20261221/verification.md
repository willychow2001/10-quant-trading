# M2 offline implementation evidence — 2026-12-21

Workspace: `C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton`.
Branch: `feat/m2-offline-sec-research`.
Baseline: `ebe6ef232cff24725be3d34074cb9cf70445741f`.
Original implementation commit: `f887ccdb6e6a843b77058977f162158ddb045dfb`. This evidence file was later corrected as noted below. No push, PR, deployment or external service verification.

**Follow-up correction:** this section records the original `f887ccd` run. Neon subsequently requested changes for date/provenance/registration defects and found that its DST and disjoint-span test descriptions overstated what those original tests exercised. The corrected tests and current acceptance evidence are in [review-fix verification](../m2-review-fixes-20261221/verification.md); the original 196-pass result alone is not acceptance of those findings. Resolve the original implementation commit with `git log --reverse --format=%H -- tenseat/research` rather than the latest edit of this evidence file.

## Checks

1. `.venv/Scripts/python -m pytest -q --tb=short`: **196 passed**, comprising 135 original M1 cases plus 61 research cases. See [captured pytest output](pytest.txt). The existing autouse socket/DNS/UDP guard is unchanged. Parser and fake-provider child processes also disable their network APIs internally.
2. `.venv/Scripts/python -m compileall -q tenseat/research tests/test_research.py`: passed.
3. `.venv/Scripts/python -m tenseat.research demo --db :memory:`: **REVIEW, coverage 2/10, revealed_in_m1 0**; the two statuses are VALID, with fake BUY and NO_BUY results. Both fake requests use the same normalized packet. Raw source HTML and raw provenance bodies are excluded from requests.
4. `git diff --exit-code ebe6ef232cff24725be3d34074cb9cf70445741f -- tenseat/__init__.py tenseat/__main__.py tenseat/cli.py tenseat/engine.py tenseat/fixtures.py tenseat/models.py tenseat/store.py tests/conftest.py tests/test_engine.py tests/test_review_regressions.py tests/test_bar_identity.py`: passed, confirming M1 source and tests unchanged. CLI tests poison M1 Store/Engine imports while executing the research demo; a separate disposable M1 database is rejected without byte changes.
5. `git diff --check`: passed. No dependency added or installed. `pyproject.toml` changes only package-data inclusion for local fixtures. Runtime is Python 3.13.14, SQLite 3.50.4, Pydantic 2.12.5, pytest 9.0.2 on Windows; frozen runs also record actual runtime versions.

## Research test coverage

| Area | Evidence |
| --- | --- |
| Parser/provenance | Raw hashes and exact raw ranges; normalized citations; invalid UTF-8, DTD/entity declarations, depth/node/byte/deadline limits; incomplete HTML, duplicate Items/TOC and hidden CSS refusal; no external-tag fetching; table text; manifest-family forgery rejection. Parser children enforce a 256 MiB Windows Job Object memory cap in this environment. A deliberate allocation stress test is not performed. |
| Time/filings | Exact cutoff microseconds and equivalent offsets; lone Z, contradictory source records, absent/mismatched raw provenance and late supporting artifacts; reconstructed history; missing NY timezone data; ambiguous/nonexistent SGML fixture rejection; 10-K and 10-Q Part Item comparisons; 10-K/A and 10-Q/A full-Item overlays retaining unaffected Items; invalid/late/ambiguous amendments; quarter/issuer/form mismatch; companyfacts accession join without date-only availability promotion. |
| Isolation/families | Same packet/separate role requests without peer results; request flags, schema and cap; raw HTML excluded; issuer-level duplicate family and dependency/equivalence cycles; shared-family BUY rejection; only real configured seats 1 and 10 with eight absent; fixed REVIEW result. |
| Validation/state | Prior/current exact quotes per Item, fabricated IDs, absent prior support, self-asserted verification, wrong model, truncated/malformed results, empty BUY, explicit abstention/refusal/unavailable; persisted seals/nonces and cross-reopen replay; snapshot conflicts and immutable records; explicit finish, clock rollback, deadline closure and late-response quarantine. |
| Failure/recovery | Single-attempt 429/error and hanging transport; process termination of local waits; durable sending intent; injected crash after intent or after response before seal; explicit reopen/resume to UNKNOWN with no resend or reservation removal. Fake reservation is zero and not a billing implementation. |

The initial targeted run had four pytest setup errors because large byte parameters generated oversized temporary directory names. Short explicit test IDs fixed the harness issue. Subsequent targeted/full runs passed. Later source inspection caught raw HTML in a request manifest, removed it, and added request assertions before the final full run.

## Acceptance limits

- Neon implementation review of `f887ccd` returned **CHANGES REQUESTED**; the corrected implementation requires a separate Neon recheck. The earlier Neon PASS applies to planning only.
- This is a local fixture parser and injected request-contract implementation. Real SEC fetch coverage, XML/iXBRL fact contexts, three-way numeric/restatement analysis and broad filing parsing remain unsupported. Item-level amendment completeness relies on explicit fixture annotations; no full-filing review is claimed.
- No provider SDK transport/runtime, token counting, actual billing reservation, API entitlement, provider latency or live retention behavior was tested. Request contracts must not be promoted as live integration. All actual fake transport calls run offline; no keys were accessed.
- NY timezone data is absent in this environment. Naive SGML input is rejected; no positive IANA/DST conversion acceptance is claimed. Explicit-offset fixtures exercise cutoff behavior.
- M1 bridge, nonces/commit-reveal/outbox integration, session-aware event/account changes and live pilots are deferred to separately authorized gates. SQLite content hashes/triggers are not privileged-tamper protection.

See [implementation scope and runnable instructions](../../docs/M2-OFFLINE.md).
