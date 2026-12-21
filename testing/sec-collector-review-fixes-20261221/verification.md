# Independent review corrections — offline only

Starting commit: `fa5553a2c9f1e072b1d4b7f23c2e9cb60e84db52` on
`feat/m2-offline-sec-research`, initially clean. Read the complete UTF-8 independent
report `sec-collector-review-fa5553a-task_ec0366549c77.md` from local Temp.
No external HTTP/SEC/model requests, shared M1 database operations, dependency
installation, push or PR. The existing M1/M2 implementation and tests are unchanged.

## Reproduction and correction evidence

`before.txt` runs the first 32 new cases against the original committed downloader,
temporarily substituted and restored in a PowerShell try/finally: **28 failed,
3 passed, 1 fixture error**. The uppercase-document fixture error reproduces M1.
Some helper-level tests fail because the corrected helper did not yet exist;
these failures alone are not treated as reproductions of old helper behavior.
F1, F3, F4 and F5 exercise existing public entry points and their actual failures.
`before-f2.txt` separately reproduces old F2 through collect: an undecodable index
aborts instead of retaining six file records (**1 failed, 33 deselected**).

`after.txt`: full M1/M2/collector suite **272 passed in 62.38s**.
After final redirect-reference and retrieval-chronology guards,
`collector-final.txt`: **58 passed in 24.59s** (24 existing collector cases plus
34 review regression cases). `git diff --check` passes, apart from Git notices
about Windows line-ending conversion. Tests use the existing socket/DNS/UDP block
and injected transports; successful timezone cases explicitly inject a fixed
test timezone and do not represent installed IANA data or real SEC success.

## Findings addressed

| Finding | Correction and coverage |
| --- | --- |
| F1 | Filter company-specific target original/amendment forms before parsing accepted time; unrelated blank timestamps ignored, malformed target timestamps fail closed. Test exercises both. |
| F2 | One shared conservative time verifier handles whitespace, exact local datetime syntax, UTF-8 failure, DST ambiguity/nonexistent times and missing zone data. Decode errors retain TIME_UNVERIFIED and continue collecting. Tests include collection-level bad encoding and valid whitespace. |
| F3 | Same-directory temporary files atomically replace raw first, metadata second. Validate metadata dictionary, source/final URL, status, retrieval instant and actual hash. Corrupt/incomplete cache becomes a miss; replay rejects it. Tests cover truncated/non-dict/missing metadata, atomic commit order and existing corrupt raw regression. |
| F4 | Reject controls/whitespace, empty userinfo, query/fragment markers and noncanonical authorities before urlsplit can normalize them. Validate redirect references before joining; missing Location stops after one request. Existing redirect cap and cross-host pacing retained. |
| F5 | Frozen replay requires cache metadata equality, canonical document/index/submissions identities, acceptance before cutoff, retrieval after acceptance, historical_PIT false, unique company periods, nonempty evidence of at least 80 characters, and six-file/two-period passing gates. Claimed accepted-time crosscheck must be reverified; unavailable timezone data fails that claim explicitly. Tests mutate each invariant, including rehashing a contradictory index. |

## Minor observations evaluated

All M1–M6 are in scope and addressed. M1 accepts `.HTM`/`.HTML`; M2 validates
strict real calendar period dates; M3 checks caps before retry backoff (no wasted
sleep); M4 rejects unexpected compression before body reads; M5 rechecks wall time
even when parser timeout raises ValueError; M6 tolerates an already removed lock
on cleanup. Exact-byte-budget completion remains deliberately fail-closed at
BYTE_CAP without an extra read beyond the hard limit. This is the conservative
behavior identified by the reviewer, not an invitation to extend the budget.

## Remaining real limitations and gate

Local `.venv` verification of `zoneinfo.ZoneInfo('America/New_York')` still raises
ZoneInfoNotFoundError and TZPATH is empty. Nothing was installed. Time verification
will remain TIME_UNVERIFIED in this environment, so real collection cannot pass
all gates here without a separately approved timezone-data solution. Replay of
a previously crosschecked claim also fails explicitly if the data is unavailable.

The bounded M2 10-K parser remains unchanged: size, DOCTYPE, hidden CSS and TOC
ambiguity may reject actual annual reports. No real HTML was downloaded or
claimed to pass. Nokia 20-F stays UNSUPPORTED for section parsing. Numerical XBRL,
models, broker, ledger and scheduling remain out of scope.

All item37 HTTP limits remain: one synchronous global request per 30 seconds,
official SEC allowlist, shared retry/redirect budget, 100 requests, 200 MiB actual
read bodies, 20-minute wall time, bounded streaming and timeout, immediate 403/429
stop, at most two backoff retries, persisted progress and no automatic new round.
README and docs/SEC-COLLECTOR.md explain the corrected behavior and limitations.

Next gate: Gemini 4 Neon independent review of the exact correction commit by the
coordinator. No live once-only collection may start before that review passes.
