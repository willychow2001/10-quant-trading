# Offline derivation v1 — ready for independent review

Baseline: `8e0eb200b41191049bfb634ee71629cfa83ae306`, branch
`feat/m2-offline-sec-research`; tracked tree initially clean. No AGENTS.md exists
inside this checkout; task-supplied instructions apply. Read item38 and the saved
independent REPORT.md in Temp before implementation. No network, installs,
models, shared M1 DB, broker, scheduler, email, SOUL, push or PR operations.

## Results

All six change from TIME_UNVERIFIED to CROSSCHECKED_ACCEPTANCE using actual
IANA data, frozen index Accepted text and the exact matching submissions row.
The original run remains NOT_PASSED and historical_PIT=false. This is a new
offline derivation, not a new collection or historical PIT reconstruction.

| Accession | UTC accepted, recomputed from index ET | Before parser | New static source excerpts |
|---|---|---|---|
| 0000320193-26-000026 | 2026-11-03 13:05:15Z | hidden CSS rejected | 32 |
| 0000320193-25-000079 | 2025-10-31 10:01:26Z | hidden CSS rejected | 32 |
| 0001628280-26-006516 | 2026-02-09 22:16:15Z | 2MB cap rejected | 32 |
| 0001628280-25-008747 | 2025-02-27 22:14:33Z | 2MB cap rejected | 32 |
| 0001628280-26-015034 | 2026-03-05 15:19:13Z | UNSUPPORTED | UNSUPPORTED |
| 0000924613-25-000008 | 2025-03-13 17:24:32Z | UNSUPPORTED | UNSUPPORTED |

`derivation-v1.json` contains one exact original text excerpt per 10-K, character
and UTF-8 byte offsets, excerpt SHA-256, full source/index/submissions metadata,
historical manifest hash and frozen input inventory. The complete 128 excerpts
remain in `.sec-local/derivations/offline-v1-release.json`; its hash is recorded
in the compact tracked derivation. Earlier local experimental derivations are
not acceptance artifacts. No raw giant files or personal email are tracked.

## Offline timezone inventory and dependency evidence

Default Python 3.13 TZPATH was empty; `tzdata` Python module absent; Git's
`usr/share/zoneinfo/America/New_York` absent. Existing local Conda cache supplies
`tzdata-2025b-h04d1e81_0/share/zoneinfo`, with package `info/index.json` declaring
version 2025b, build h04d1e81_0, CC-PDDC OR BSD-3-Clause license. No package was
installed or copied, and dependency declarations remain unchanged.

America/New_York is 1744 bytes; SHA-256
`d7f2206b3a45989fc9ad63d558922532fa7352280d5f87176bf1db79cb1d1fa9`
matches the existing package `info/paths.json` entry. This is local package
consistency evidence; no remote authenticity or freshness claim is possible.
Use the explicit environment setting below; unavailable IANA data continues
to leave time unverified. No fixed offset or guessed timestamp fallback exists.

## Parser policy and resource limits

The old bounded-html-v2 section parser remains unchanged so historical replay
and M2 section semantics remain stable. New `visible-excerpts-v1` provides
conservative source excerpts, explicitly without Item/section completeness claims.
It excludes ix:hidden/header, head, script, template/noscript, hidden attributes,
and unknown/unsafe inline-CSS subtrees including descendants. It rejects global
stylesheets, link elements, class attributes, duplicate attributes, DTD/entities,
unknown processing instructions and unbalanced HTML. Only the exact XML header
subset in source is accepted. CSS uses explicit property/value full matches;
only black text and white backgrounds are accepted. Position/opacity/clipping,
CSS escapes/comments/functions, zero font size and unknown declarations cannot
provide evidence. SEC -sec-ix-hidden references alone do not hide a visible
original presentation span; actual ix:hidden fact content stays excluded.

Limits: 4,000,000 input bytes, 150,000 start/data nodes, depth 128, 32 excerpts,
5 second child deadline, 256 MiB enforced child process memory. Old 2MB section
parser limits and all collector HTTP caps remain unchanged. The child blocks
socket creation/DNS and uses the existing hard memory enforcement. Near-4MB
input succeeds under that ceiling; over-byte, over-node, over-depth and deadline
cases reject. Peak RSS was not separately measured.

Excerpts are contiguous text runs inside p/div source containers, at least 80
characters, never reconstructed joined text or complete-section claims. Entity
references split runs; selected source text is checked verbatim against both
character and byte spans. JavaScript is never executed, and script bodies never
provide evidence. Saved pages contain scripts: these results describe static
source under the supported inline-CSS policy, not proof of browser-rendered
visibility after JavaScript or external resources execute. SEC origin cannot
be independently authenticated from self-consistent saved hashes alone.

## Reproduction and checks

PowerShell, repository root:

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe -m tenseat.research.derive .sec-local/run-20261221T083215346603.json .sec-local/derivations/offline-v1-review-copy.json
git diff --check
```

Use a new output name each time: existing derivations are never overwritten.
Project .venv uses Python 3.13.14. System Python lacks pytest; no installation
was attempted. Full blocked-socket suite: **297 passed in 64.00s** (272 existing
M1/M2/collector plus 25 new). After the final conservative presentation-attribute
guard, new tests rerun: **25 passed in 3.44s**. Final saved-file replay produced
six matching time crosschecks, four sets of 32 excerpts and two UNSUPPORTED.
Historical replay remains REPLAY_CONSISTENT with collection NOT_PASSED; frozen
input hashes are verified again before writing the new output. Tests block
TCP/DNS/UDP via existing autouse fixture; parser and derivation CLI additionally
block sockets inside their own process. No claims about unrelated processes.

Final complete suite after all source changes: **297 passed in 62.91s**;
captured in `pytest.txt`. `git diff --cached --check` passes.

No independent verdict is asserted here. Coordinator must arrange agy Sonnet5.5
read-only review of the exact delivered commit and local derivation.
