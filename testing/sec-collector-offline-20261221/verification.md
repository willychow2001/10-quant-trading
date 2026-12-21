# SEC collector offline verification — 2026-12-21

Accepted starting commit: `9b30e758bcba2eebd188c96ec98dedec4ea78142`.
Initial branch: `feat/m2-offline-sec-research`; initial tracked/untracked status clean.
Read complete item37 through owner approval e410 and closure e413.
No real HTTP, model, broker, ledger, scheduler, dependency installation, push or PR.

## Checks actually executed

1. `.venv/Scripts/python -m pytest -q`: **238 passed in 70.17s**.
   Existing M1/M2 tests retained without changes. The suite forbids sockets/DNS/UDP
   via its autouse fixture. Downloader tests use injected responses and fake time.
2. After the final DST ambiguity guard, downloader-specific rerun:
   `.venv/Scripts/python -m pytest tests/test_download.py -q`:
   **24 passed in 5.63s**. This small guard does not change M1/M2 code.
3. `.venv/Scripts/python -m tenseat.research.download --help`: succeeded.
4. `git diff --check`: passed (only Git Windows LF/CRLF notices).

## Offline coverage

Shared 30-second spacing across redirect and host boundaries and retries;
three-attempt retry exhaustion and 30/60-second backoff; immediate 403/429;
request/actual streamed byte limits; wall deadline during pacing and reading;
persisted counters/stop status; unsafe URL/redirect refusal and redirect cap;
verified cache reuse and corrupt-cache refetch; cutoff filtering and original
period selection; synthetic six-document collection and four 10-K spans;
Nokia UNSUPPORTED; identical cache-only repetition; frozen replay and corruption
rejection. No sample contains the owner's identity.

## Limits and pending gates

Synthetic HTML only: no real SEC HTML parsed or downloaded. The existing M2
parser is unchanged and conservative; real 10-K may be NOT_PASSED. Full SEC
format coverage and numerical XBRL remain out of scope. Windows lacking IANA
timezone data records TIME_UNVERIFIED rather than inventing a UTC conversion.
The synthetic end-to-end test explicitly allows this honest nonpassing time
status while requiring six files, four evidence extractions and identical replay.

The production disposable HTTP subprocess and TLS exchange have not been live
verified; all transport behavior exercised here is injected. Exact-commit
Gemini 4 Neon independent review remains with the coordinator. No worker was
spawned by this implementation worker, as instructed. After review the coordinator
must separately notify execution; this report does not authorize another round.

Executable commands, cache layout, failure meanings and offline replay are in
`docs/SEC-COLLECTOR.md`. The contact email is only accepted from local environment
at execution time; it was not persisted by this implementation.
