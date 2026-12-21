# Native initial HTML hiding correction — pending independent review

Starting commit `822b86330a35e48c8403d12f0cabf2acb3711ccb`; tracked tree clean
before changes. Read the complete independent GPT report in
`C:/Users/VisMed/AppData/Local/Temp/sec-independent-822b863-review/REPORT.md`.
No network, installs, model APIs, shared M1 DB, push or PR. Original historical
NOT_PASSED artifacts and previous versioned derivations remain unchanged.

## Reproduction and fix

Before implementation, added the three exact native-hidden reproductions and ran
`.venv/Scripts/python.exe -m pytest -q tests/test_visible_offline.py -k native_initial_hidden`:
**3 failed, 25 deselected**. Closed details body, closed dialog and popover each
incorrectly emitted one excerpt. These are static HTML hiding defects, independent
of the previously documented JavaScript limitation.

Parser version is now `visible-excerpts-v2`; derivation JSON schema remains v1.
Closed dialog and every element with a popover attribute exclude their full
subtrees regardless of CSS or nested open attributes. Unnamed details with an
open attribute support body excerpts; closed details exclude their entire subtree.
All summary subtrees are deliberately excluded, including otherwise visible first
summaries: no summary-selection algorithm is claimed. Details with a name
attribute are excluded even when open, because named groups can close other
members during HTML tree construction. `open` is a boolean presence attribute:
`open="false"` is open. Every exclusion still propagates to descendants; leaving
the excluded container restores ordinary sibling extraction.

This policy accepts false negatives rather than treating unknown native state as
visible. Existing CSS, strict balancing, encoding, source traceability and resource
checks are retained. Scripts/interactions are never executed and no browser
dynamic visibility, complete Item parsing, new online success or historical PIT
is claimed. README now distinguishes the prior saved online collection from the
current offline work, correcting the stale inherited no-collection statement.

## Regression and saved-file evidence

23 additional cases cover the original three failures, open details/dialog
positives, boolean open values, conservative summary/name handling, nested open
inside closed containers, closed inside open containers, popover variants,
hidden/CSS combinations, sibling restoration and Unicode byte/span/hash checks.
Full blocked-sockets M1/M2/collector/excerpt suite: **320 passed in 64.79s**.
All 128 resulting saved-file source spans are identical to v1, independently
compared after the v2 run; the defect repair does not alter this frozen corpus.

Commands from repository root, using the existing local IANA package only:

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
$env:PYTHONDONTWRITEBYTECODE='1'
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider
.venv/Scripts/python.exe -m testing.sec-offline-native-v2-20261221.verify_saved
git diff --cached --check
```

The saved-file verifier blocks TCP/DNS/UDP before importing project code, checks
all 33 original input hashes before/after, calls historical replay and new
derivation, independently checks all 128 character/byte/hash spans against raw
cache files, and emits a compact artifact with one longest excerpt per 10-K.
Full output: `.sec-local/derivations/offline-v2-native.json`; hash is recorded in
`derivation-v2.json`. Existing output names are never overwritten. An initial
verifier attempt replaced socket.socket before stdlib ssl imported and failed
locally with TypeError before derivation; corrected to block connection methods
while preserving the socket class, with no network attempts or file changes.

| Accession | v1 -> v2 parser status / excerpts | Recomputed time |
|---|---|---|
| 0000320193-26-000026 | VISIBLE_EXCERPTS 32 -> 32 | CROSSCHECKED_ACCEPTANCE |
| 0000320193-25-000079 | VISIBLE_EXCERPTS 32 -> 32 | CROSSCHECKED_ACCEPTANCE |
| 0001628280-26-006516 | VISIBLE_EXCERPTS 32 -> 32 | CROSSCHECKED_ACCEPTANCE |
| 0001628280-25-008747 | VISIBLE_EXCERPTS 32 -> 32 | CROSSCHECKED_ACCEPTANCE |
| 0001628280-26-015034 | UNSUPPORTED 0 -> 0 | CROSSCHECKED_ACCEPTANCE |
| 0000924613-25-000008 | UNSUPPORTED 0 -> 0 | CROSSCHECKED_ACCEPTANCE |

IANA data remains existing Conda tzdata 2025b h04d1e81_0, with America/New_York
SHA-256 `d7f2206b3a45989fc9ad63d558922532fa7352280d5f87176bf1db79cb1d1fa9`.
Historical replay is REPLAY_CONSISTENT; historical collection is NOT_PASSED,
historical_PIT=false and online_success=false. No raw giant files or personal
email are included in tracked evidence. Limits remain 4MB/150,000 nodes/depth128/
32 excerpts/5 seconds/256MiB; original section parser and collector HTTP caps
are unchanged. Source hashes establish local consistency, not SEC authenticity.

Coordinator must return the exact new commit to the original independent GPT
reviewer under the owner-approved exception. This report asserts no independent
acceptance verdict.
