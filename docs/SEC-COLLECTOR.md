# Manual SEC sample collector

Baseline: accepted M2 `9b30e758bcba2eebd188c96ec98dedec4ea78142`. Scope follows
owner agreement item37. Development and tests in this change are offline only.
The coordinator must obtain Gemini 4 Neon review of the exact commit before
the separately coordinated once-only live execution.

Independent review of the first implementation requested changes. The correction
filters unrelated forms before acceptance parsing (malformed target timestamps
still fail closed), validates fiscal dates, accepts uppercase HTML extensions,
and handles undecodable index HTML as TIME_UNVERIFIED without abandoning the
remaining documents. Index timestamps must contain exactly one full local date
and time; surrounding whitespace is allowed, embedded offsets are rejected.

Cache data and metadata are each atomically replaced, data first. Readers verify
both files, final SEC URL, retrieval timestamp and body hash; interrupted pairs
or corrupt metadata are invalid cache entries and may be fetched again within the
same limits. Frozen replay instead rejects missing/corrupt metadata without HTTP.
Replay also rechecks canonical accession/source bindings, cutoff, period identity,
six-file passing gates and nonempty 10-K evidence. Claimed cross-checked index
acceptance must be reverified; missing timezone data makes such replay fail.

No dependency has been installed to address missing IANA timezone data. In this
Windows environment this remains a known obstacle to passing time verification.
The conservative M2 parser also remains unchanged. Those limitations must not be
converted into a passing real-file result. Correction review is required before
the coordinator notifies any live execution.

## Once-only command

In PowerShell, set `SEC_CONTACT_EMAIL` in the local process environment to the
owner-approved SEC contact address. No contact address belongs in tracked files,
examples, test fixtures, run manifests or reports. The collector requires that
environment setting; it never infers identity from Git or an account.

After review and the coordinator's execution instruction, run exactly once:

```powershell
.venv/Scripts/python -m tenseat.research.download --execute --output .sec-local
```

Exit 0 means the six-file collection gates passed; exit 1 means the run did not
pass. The output names the persisted manifest. Nothing automatically resumes,
schedules, extends the budget, or starts another round. A later invocation is
a new manual round with a new cutoff, not a continuation. A per-user machine lock
prevents overlapping CLI invocations even with different output directories.
After an abnormal process kill a stale lock may remain at
`~/.tenseat-sec-download.lock`; inspect the recorded PID before clearing it.

## Scope and limits

The UTC cutoff is frozen at collector creation. SEC submissions metadata selects
the latest two distinct report periods accepted on or before that cutoff:
Apple (CIK 320193) and Bloom Energy (1664703) original 10-K, Nokia (924613)
original 20-F. Amendments observed in fetched metadata are recorded only;
they are never selected or downloaded. Older submissions metadata is fetched
only when recent metadata lacks two qualifying periods. This is not an exhaustive
historical amendment search.

Only HTTPS `www.sec.gov` and `data.sec.gov` are allowed, with no credentials,
nonstandard ports, query, fragment, encoded path or traversal. Each redirect is
validated and counted; a chain stops after five redirects. Environment proxies
are disabled. One synchronous HTTP request starts at least 30 seconds after the
previous start across both hosts, retries and redirects. Cache hits issue no
HTTP. Validity requires the requested URL, success status and matching raw hash.

Hard limits per round: 100 HTTP starts, 200 MiB actual response-body bytes
(including consumed redirect/error bytes), 1200 seconds monotonic wall time.
The wall limit normally permits about 40 starts. Stop at the first limit; no
budget extension. Reads request at most the remaining byte budget in chunks of
64 KiB, with at most 15 seconds per operation or the remaining round time.
A disposable transport process lets the parent interrupt stalled DNS, connect,
headers or reads. Cleanup can take up to one second after termination. Transfer
protocol/TLS overhead is outside the response-body byte metric.

403/429 stop immediately without reading the body or retrying. HTTP 408,
500/502/503/504 and transport errors get at most two retries with 30/60-second
backoff and the shared spacing rule. Other HTTP errors stop the round.
There are no image, attachment, complete-submission or XBRL dataset downloads.
No dependencies are installed by this command.

## Evidence and honest acceptance

The ignored `.sec-local/cache` holds raw bytes and URL-keyed metadata, including
SHA-256, requested/final URL and actual retrieval UTC. Run manifests retain the
cutoff, counters, progress, observed amendments and stop reason. A cap during a
response discards that incomplete body but preserves counters and prior complete
cache entries. Unexpected errors and interruption are recorded as NOT_PASSED;
rate responses and caps are STOPPED. Partial progress never becomes PASSED.

Each selected original retains both submissions metadata (row number, accession,
acceptanceDateTime) and filing index raw/hash/source/retrieved_at. Index Accepted
time is interpreted in America/New_York and compared with submissions UTC.
Missing timezone data or any disagreement produces TIME_UNVERIFIED and fails
collection acceptance. No timezone package is silently installed.

All six need cross-checked acceptance. Four 10-K additionally need at least one
Item span containing 80 characters of text, source character offsets and raw
source, with identical extraction twice. The existing bounded M2 parser is
deliberately unchanged: large HTML, DTD, hidden CSS, split headings or repeated
TOC headings may fail. Real unsupported HTML must be reported NOT_PASSED;
synthetic success does not establish real SEC HTML support. Nokia always reports
20-F chapter parsing UNSUPPORTED; this is the agreed separate acceptance.

These are reconstructed historical filings observed now. Neither old acceptance
timestamps nor cache reuse proves historical point-in-time possession. The
manifest explicitly sets historical_PIT false. M1 DB, broker, ledger, model calls
and scheduling are not involved.

## Offline replay

For the exact frozen manifest, with no identity setting or network:

```powershell
.venv/Scripts/python -m tenseat.research.download --replay .sec-local/run-TIMESTAMP.json
```

Replay validates raw/index/submissions hashes, submissions row binding, parser
version and saved successful 10-K evidence. It reports REPLAY_CONSISTENT separately
from the original collection status; consistency of an incomplete run is not a
passing collection. Cache corruption or a changed parser fails verification.
Keep the manifest and its cache together. Replay uses the frozen files and never
downloads replacements.

Offline regression command (socket connections are forbidden by the test suite):

```powershell
.venv/Scripts/python -m pytest -q
```

## Versioned offline excerpt derivation

For saved runs rejected by the original narrow section parser, a separate
static-source excerpt path preserves the historical manifest and its parser:

```powershell
# Point only to an existing trusted offline IANA zoneinfo directory.
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python -m tenseat.research.derive .sec-local/run-20261221T083215346603.json .sec-local/derivations/review-copy-v1.json
```

The output must not already exist. Missing IANA data leaves time unverified;
there is no fixed-offset fallback or automatic installation. The CLI blocks
sockets, checks frozen source hashes and submissions bindings, recomputes index
acceptance, and records character/byte/hash source excerpts for 10-K only.
20-F remains unsupported. Excerpts do not claim complete Item sections,
historical PIT, new online collection success or dynamic browser visibility.
The original `download --replay` semantics and HTTP restrictions are unchanged.
See [derivation evidence and CSS/resource policy](../testing/sec-offline-derivation-v1-20261221/REPORT.md).

`visible-excerpts-v2` also excludes initial native hidden states: closed dialog,
all popover subtrees, closed details, and named details groups. Only unnamed
open details bodies and open dialog bodies are supported. Boolean `open` is
presence-based, including `open="false"`. Summary subtrees are always excluded
conservatively, including the first summary that a browser may show in closed
details. Nested open elements cannot undo an excluded ancestor. No user
interaction, details group arbitration or dynamic visibility is inferred.
See [native hiding correction evidence](../testing/sec-offline-native-v2-20261221/REPORT.md).
