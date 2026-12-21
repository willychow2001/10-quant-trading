# M2 steps 1–3: offline Gates A/B

Status: implemented locally for independent review. No SEC retrieval, provider SDK integration, paid inference, scheduler, holdings, market data or M1 account integration ships here. All bundled filings, URLs, acceptance records and model outputs are invented fixtures. The SEC-shaped URLs identify fixture provenance fields, not pages that were fetched or authenticated.

## Run

Use the existing M1 environment; there are **no new dependencies**:

```powershell
.venv/Scripts/python -m tenseat.research demo --db m2-research.db
.venv/Scripts/python -m tenseat.research report --db m2-research.db
.venv/Scripts/python -m pytest -q
```

Demo output is `REVIEW`, `coverage: 2/10`, `revealed_in_m1: 0`. Seat 1's fake BUY and seat 10's fake NO_BUY illustrate the contracts only. Eight seats remain absent. Same-input demo reruns retain the original seals. Default `:memory:` storage is disposable. A database containing M1 or other foreign tables is refused before research schema creation. Never use a shared ledger path.

To ingest other **local fixture** files, import `ingest(raw_bytes, metadata)` and `ResearchStore.artifact(artifact, raw_bytes)`; the demo's `--fixtures` directory takes `prior`, `current`, `amendment` HTML/JSON pairs. `Research.freeze` supports comparisons without amendments as well as explicit ordered amendment lists. The supplied metadata is an archive assertion, not cryptographically authenticated SEC provenance.

## Implementation and approved scope

1. **Evidence and comparison — Gate A.** Store original UTF-8 bytes by SHA-256, canonical metadata/manifests, exact raw character ranges and deterministic normalized Item spans. Capture source URL, HTTP status, accession, document, period, observation times, source-body hashes, parser version and acceptance candidates. Archived submissions JSON accession lookup and index HTML acceptance values must match declared candidates. Acceptance and public availability remain separate. Only complete local observations at/before cutoff qualify in forward mode. Reconstructed history, date-only companyfacts, a lone `Z`, missing source bodies and contradictory candidates never become point-in-time support. Companyfacts can join by accession for context review only.
2. **Independent seat contracts — Gate B.** Freeze a single selected-Item packet, comparison, full artifact manifests, dependency graph, rubric, schema, role/provider/model configuration, input/output caps and persisted deadline. Seat 1 uses a GPT SEC-delta role and seat 10 a Gemini skeptic role. Their packet strings are identical; no peer response, vote count, summary, conversation or tool execution enters either request. All transports run in disposable network-disabled Python children. The built-in transport returns explicitly fake data.
3. **Persistence and acceptance — Gate B.** Durable one-attempt sending intents precede transport invocation. Responses and validation status are sealed atomically with random nonce, run/seat/request binding and content hash. Crash after intent or after response but before seal yields `UNKNOWN` on explicit recovery. No resend, automatic paid retry, model fallback or reservation release occurs. Timeout while a call may have completed also yields `UNKNOWN`; unstarted jobs past the deadline yield `TIMEOUT`. Refusal, valid abstention, missing, unavailable, malformed and invalid-citation outputs remain distinct. Every partial round is checked, but its decision always remains research `REVIEW` with a fixed ten-seat denominator.

The research package imports neither M1 Store nor Engine. It implements no bridge, `run_once`, M1 commit/reveal, account initialization or cross-database outbox. The approved review allowed moving bridge work to Gate E; that is the chosen boundary. The only M1 Store use added in tests creates a fresh disposable database to prove refusal without byte changes. Original M1 code, imports and dependencies are unchanged.

## Evidence and family rules

An Item citation binds artifact identity, original raw range, normalized text, parser and family. The raw range uses Unicode character offsets into strict UTF-8 decoded source. The normalized quote must exactly occur in that stored span, and each non-abstaining claim must cite both prior and current versions of every referenced Item. Full source text remains local; requests contain selected normalized text and traceability metadata. `verified` cannot mean the issuer's statement or the model's conclusion is true; validation only establishes the specified local traceability checks. Semantic entailment requires human review.

Period ends require canonical `YYYY-MM-DD` and comparisons use parsed dates. Every archived time-source body must have its canonical SEC URL and explicit-offset observation times satisfying `accepted <= first_seen <= fetched_at <= cutoff`; malformed/naive source timestamps return `TIME_UNVERIFIED`. Optional raw SGML headers are checked against the declared SGML value and included in provenance hashes. These checks validate local fixture assertions; they do not authenticate an SEC archive.

Freeze accepts only artifact-kind objects registered with original bytes. It reloads the raw blob, verifies its hash, and re-ingests it to verify the entire manifest/span/family binding, including legacy records. Generic `put` cannot register artifacts. Parser revision `bounded-html-v2` stops Items at the next Item/Part heading boundary; earlier artifact versions are never silently rewritten. Use a new research revision when newly parsed evidence changes an existing frozen snapshot.

Families are deliberately coarse: **all accessions, spans, mirrors, amendments and parser versions for one issuer use the same issuer family**. Models cannot set family identity, verified flags or independent support. A verifier-owned transitive dependency/equivalence closure only adds families, handles cycles and refuses unknown roots. Two BUY seats sharing that family receive `SHARED_SOURCE_FAMILY_NO_INDEPENDENT_ADDITIONS`; no independent additions are approved in this release. This sacrifices possible independence rather than inferring it from different accessions. There is no optimistic cross-issuer or claim-equivalence classification and no projection into M1.

Amendment scope is a fixture annotation: `amends_accession`, `amended_items`, and `full_items: true` must match the issuer/form/period and parsed complete Item set. Only those full Items replace originals; unamended Items retain their original source ranges. Missing/ambiguous scope, duplicate ordering, mismatched identity and late amendments fail closed. The parser supports Part I/II Item keys for 10-Q. Repeated Item keys, TOCs, split headings and incomplete envelopes are rejected rather than guessed. No full-filing coverage is claimed.

## Limits and unsupported runtime pieces

| Area | Implemented limit or remaining gap |
| --- | --- |
| HTML/parser | Strict UTF-8, at most 2,000,000 raw bytes, 50,000 start/text nodes, depth 128, five-second parent deadline, 256 MiB hard process memory ceiling (Windows Job Object / POSIX address-space limit). Network APIs disabled; HTML is never executed. DTD/entity declarations, compression and unsupported hidden CSS are refused. Failure to enforce the memory ceiling refuses parsing. This is a small deterministic fixture parser, not broad SEC/iXBRL production parsing. |
| XML/iXBRL/numbers | iXBRL source and table text retained as HTML. No XML contexts, custom taxonomy, units/dimensions, incorporation-by-reference or structured numeric extraction. `prior-as-filed / new comparative / current` numeric contexts are explicitly `UNSUPPORTED`; no silent restatement substitution. A real SEC parser pilot remains blocked on those coverage decisions. |
| Time | Explicit-offset source fixtures work without timezone packages. Named NY SGML timestamps require `America/New_York` data plus an explicit interpretation basis; ambiguous/nonexistent times fail closed. This environment lacks `tzdata`/NY data, recorded in the frozen runtime manifest. No package was installed or pinned. Real timezone-dependent ingestion must first establish a reviewed timezone dependency/runtime. No dissemination time is inferred from acceptance or filing date. |
| Provider/SDK | Request dictionaries specify offline-only execution, zero retries, store=false, no tools, explicit connect/read/overall budgets, schema and output cap; Gemini has background=false, high thinking, no previous interaction or sampling/cache settings. These are **injected request contracts**, not tested OpenAI Responses or Gemini Interactions SDK wire integrations. There are no SDK pins and no entitlement/API-surface/retention guarantees. Store=false does not imply zero provider retention. |
| Budget/recovery | Full serialized request including schema/system must fit 100,000 UTF-8 bytes. This is not a verified tokenizer/billing bound; a paid pilot is blocked until actual counting and overhead are proven. Output cap is 65,536 in the offline contracts. Reservation is persistently **fake zero** because all calls are offline; no real pricing/billing reservation service is implemented. UNKNOWN retains the durable attempt and cannot be retried under the same run. Exact provider response bytes are not available: canonical fake response JSON is retained. |

Persisted deadlines never extend on resume; clock rollback closes unfinished jobs. Results after terminal closure are quarantined in the audit log and cannot upgrade seats. Recovery is explicit and assumes the previous dispatcher is stopped; do not run recovery alongside a live dispatcher. SQLite serializes mutations, but there is no distributed worker lease service. Immutability triggers/content hashes are accidental-change guards, not WORM storage or protection from a privileged database editor. Keep the research database private.

Run identities cannot be renamed/deleted and closed runs cannot reopen through ordinary SQL updates; the guards are also installed when reopening an existing research database. Synthetic timezone tests cover conversion/ambiguity logic without claiming that this Windows host has IANA data. Disjoint-Item BUY fixtures explicitly assert disjoint citation IDs before checking the shared issuer-family rejection.

## Planning and remaining gates

Planning baseline read for this work:

- `C:/Users/VisMed/AppData/Local/Temp/M2-design-v2-task_068343b8f4a1.md` (approved revised plan).
- `C:/Users/VisMed/AppData/Roaming/orca/chat-scratch/772c977f50806ad18a16f8e56fc2734d/M2-recheck-v2-task_017b0cabeeaf.md` (Neon planning PASS, three minor notes).

Next acceptance is a separate Gemini 4 Neon review of the implementation commit and test evidence. Gate A/B here is intentionally limited to local fixtures and fake/injected contracts. Gates C/D need separate owner authorization for SEC retrieval/provider calls plus parser coverage, actual SDK/runtime, tokenizer, retention and budget acceptance. Gate E must design/version session-aware M1 Event/Engine behavior, migration and bridge recovery before any account integration. No live-data, investment-performance, production-security or deployment claim follows from these offline tests.
