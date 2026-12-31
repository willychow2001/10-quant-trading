"""Deterministic offline bridge: sections-v2 Item 7A -> gate-d-v2 bundles & replay.

Strictly offline: zero network, zero API, zero provider CLI, zero M1/M2/Neon DB access.
Preserves PARTIAL, NOT_PASSED, historical_PIT=False, issuer-level source family across
annual periods, raw-byte span hashes, and gate-d-v2 default byte caps (32,000 / 8,000).
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import re
import socket
import stat
from pathlib import Path

from . import subscription as sub
from .research import download, sections
from .research.common import canonical, digest, instant

VERSION = "gate-d-item7a-offline-v1"
SUPPORTED_COMPANIES = ("Apple", "Bloom Energy")
TARGET_ITEM = "7A"
INPUT_BYTE_CAP = 32_000
OUTPUT_BYTE_CAP = 8_000
MAX_DERIVATION_BYTES = 32_000_000
MAX_RAW_BYTES = 200 * 1024**2
_FORBIDDEN_FILENAMES = {
    ".env",
    "paper.db",
    "m2-research.db",
    ".tenseat-neon-v1.sqlite",
    "tenseat-neon-v1.sqlite",
    "tenseat-neon-activation-v1.sqlite",
}


@contextmanager
def _block_network():
    def blocked(*args, **kwargs):
        raise RuntimeError("Offline gate-d-item7a: network forbidden")

    orig_create = socket.create_connection
    orig_getaddr = socket.getaddrinfo
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_sendto = socket.socket.sendto
    socket.create_connection = blocked
    socket.getaddrinfo = blocked
    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.socket.sendto = blocked
    try:
        yield
    finally:
        socket.create_connection = orig_create
        socket.getaddrinfo = orig_getaddr
        socket.socket.connect = orig_connect
        socket.socket.connect_ex = orig_connect_ex
        socket.socket.sendto = orig_sendto


def _slug(company):
    return company.lower().replace(" ", "-")


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _is_sha256(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _read_json_strict(path, max_bytes):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("UNSAFE_INPUT_FILE")
    if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("UNSAFE_INPUT_FILE")
    if info.st_size > max_bytes:
        raise ValueError("INPUT_FILE_LIMIT")
    raw = path.read_bytes()
    if len(raw) > max_bytes:
        raise ValueError("INPUT_FILE_LIMIT")

    def reject_constant(token):
        raise ValueError("INVALID_JSON_CONSTANT")

    value = json.loads(raw.decode("utf-8", errors="strict"), parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("JSON_OBJECT_REQUIRED")
    return value


def _check_inventory(base_dir, inventory):
    if not isinstance(inventory, dict) or not inventory:
        raise ValueError("INPUT_INVENTORY_REQUIRED")
    base_resolved = base_dir.resolve()
    for rel, expected_sha in inventory.items():
        if not isinstance(rel, str) or not rel or not _is_sha256(expected_sha):
            raise ValueError("INVALID_INVENTORY_ENTRY")
        norm = rel.replace("\\", "/")
        if norm.startswith("/") or ":" in norm or any(part in ("", ".", "..") for part in norm.split("/")):
            raise ValueError("UNSAFE_INVENTORY_PATH")
        target = base_dir / Path(*norm.split("/"))
        resolved = target.resolve()
        try:
            resolved.relative_to(base_resolved)
        except ValueError as exc:
            raise ValueError("UNSAFE_INVENTORY_PATH") from exc
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("UNSAFE_INVENTORY_FILE")
        if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise ValueError("UNSAFE_INVENTORY_FILE")
        if _sha256_bytes(target.read_bytes()) != expected_sha:
            raise ValueError("INPUT_INVENTORY_TAMPER")


def _check_span_ref(raw, ref, *, require_keys=()):
    if not isinstance(ref, dict):
        raise ValueError("INVALID_SPAN_REF")
    for key in ("byte_start", "byte_end", "sha256", *require_keys):
        if key not in ref:
            raise ValueError("INVALID_SPAN_REF")
    start, end, expected = ref["byte_start"], ref["byte_end"], ref["sha256"]
    if type(start) is not int or type(end) is not int or not (0 <= start <= end <= len(raw)):
        raise ValueError("INVALID_BYTE_RANGE")
    if not _is_sha256(expected):
        raise ValueError("INVALID_SPAN_HASH")
    if _sha256_bytes(raw[start:end]) != expected:
        raise ValueError("RAW_SPAN_HASH_MISMATCH")


def _validate_target_path(path):
    p = Path(path)
    name = p.name.casefold()
    if name in _FORBIDDEN_FILENAMES or name.lstrip(".").startswith("tenseat-neon-"):
        raise ValueError("FORBIDDEN_OUTPUT_PATH")
    if p.exists():
        raise ValueError("OUTPUT_ALREADY_EXISTS")
    return p


def _write_json_exclusive(path, payload):
    target = _validate_target_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = canonical(payload)
    with target.open("x", encoding="utf-8") as handle:
        handle.write(rendered)
        handle.flush()
        os.fsync(handle.fileno())
    return rendered


def load_and_verify_item7a(
    manifest_path,
    derivation_path,
    companies=SUPPORTED_COMPANIES,
    *,
    reextract=True,
):
    """Verify frozen manifest/inventory/raw HTML and build Item 7A two-period packets."""
    manifest_path = Path(manifest_path)
    derivation_path = Path(derivation_path)
    manifest_dir = manifest_path.parent
    if not companies or any(c not in SUPPORTED_COMPANIES for c in companies):
        raise ValueError("UNSUPPORTED_COMPANY")

    replay_info = download.replay(manifest_path)
    manifest = _read_json_strict(manifest_path, MAX_DERIVATION_BYTES)
    derivation = _read_json_strict(derivation_path, MAX_DERIVATION_BYTES)

    if derivation.get("version") != sections.VERSION:
        raise ValueError("UNSUPPORTED_DERIVATION_VERSION")
    if derivation.get("status") != "PARTIAL":
        raise ValueError("PARTIAL_STATUS_REQUIRED")
    if derivation.get("historical_status") != "NOT_PASSED":
        raise ValueError("HISTORICAL_NOT_PASSED_REQUIRED")
    if derivation.get("historical_PIT") is not False:
        raise ValueError("HISTORICAL_PIT_MUST_BE_FALSE")
    if derivation.get("cutoff") != manifest.get("cutoff"):
        raise ValueError("CUTOFF_MISMATCH")
    cutoff = instant(derivation["cutoff"])
    if derivation.get("historical_status") != manifest.get("status"):
        raise ValueError("HISTORICAL_STATUS_MISMATCH")

    inventory = derivation.get("input_inventory")
    _check_inventory(manifest_dir, inventory)

    cache_dir = manifest_dir / "cache"
    results = {}
    for company in companies:
        m_pair = sorted(
            [f for f in manifest.get("files", []) if f.get("company") == company and f.get("form") == "10-K"],
            key=lambda f: f["reportDate"],
        )
        d_pair = sorted(
            [f for f in derivation.get("files", []) if f.get("company") == company and f.get("form") == "10-K"],
            key=lambda f: f["reportDate"],
        )
        if len(m_pair) != 2 or len(d_pair) != 2:
            raise ValueError("TWO_ANNUAL_PERIODS_REQUIRED")

        old_d, new_d = d_pair
        old_m, new_m = m_pair
        days = (instant(new_d["reportDate"] + "T00:00:00Z") - instant(old_d["reportDate"] + "T00:00:00Z")).days
        if not 300 <= days <= 430:
            raise ValueError("INVALID_PERIOD_SPACING")
        if not (instant(old_d["acceptanceDateTime"]) < instant(new_d["acceptanceDateTime"]) <= cutoff):
            raise ValueError("INVALID_ACCEPTANCE_ORDER_OR_CUTOFF")
        if old_d.get("cik") != new_d.get("cik"):
            raise ValueError("CIK_MISMATCH")

        spans = []
        periods_lineage = []
        for period_label, d_entry, m_entry in (("prior", old_d, old_m), ("current", new_d, new_m)):
            for key in ("company", "reportDate", "form", "accessionNumber", "acceptanceDateTime", "source"):
                if d_entry.get(key) != m_entry.get(key):
                    raise ValueError("MANIFEST_DERIVATION_MISMATCH")
            cik_match = re.search(r"/data/(\d+)/", d_entry["source"]["source"])
            if not cik_match or d_entry.get("cik") != cik_match.group(1):
                raise ValueError("CIK_SOURCE_MISMATCH")
            cik = d_entry["cik"]
            raw, meta = download.cached(cache_dir, d_entry["source"]["source"], MAX_RAW_BYTES)
            if meta != d_entry["source"] or d_entry.get("source_sha256") != _sha256_bytes(raw):
                raise ValueError("RAW_SOURCE_HASH_MISMATCH")
            if d_entry.get("bytes") != len(raw):
                raise ValueError("RAW_SOURCE_SIZE_MISMATCH")
            index_raw, index_meta = download.cached(cache_dir, m_entry["index_source"]["source"], MAX_RAW_BYTES)
            if index_meta != m_entry["index_source"]:
                raise ValueError("INDEX_SOURCE_MISMATCH")
            recomputed_time = download.time_status(index_raw, d_entry["acceptanceDateTime"])
            if d_entry.get("time_status") != "CROSSCHECKED_ACCEPTANCE" or recomputed_time != "CROSSCHECKED_ACCEPTANCE":
                raise ValueError("TIME_UNVERIFIED")

            cov = d_entry.get("coverage")
            if not isinstance(cov, dict) or TARGET_ITEM not in cov:
                raise ValueError("MISSING_ITEM_7A")
            sec = cov[TARGET_ITEM]
            if not isinstance(sec, dict) or sec.get("status") not in ("PARTIAL", "STATIC_TEXT_EXTRACTED"):
                raise ValueError("ITEM_7A_UNSUPPORTED")
            paragraphs = sec.get("paragraphs")
            if not isinstance(paragraphs, list) or not paragraphs:
                raise ValueError("ITEM_7A_EMPTY")

            _check_span_ref(raw, sec.get("heading"), require_keys=("item", "block", "text"))
            _check_span_ref(raw, sec.get("next_heading"), require_keys=("item", "block", "text"))
            _check_span_ref(raw, sec.get("raw_range"))
            omissions = sec.get("omissions")
            if not isinstance(omissions, list):
                raise ValueError("INVALID_OMISSIONS")
            for om in omissions:
                _check_span_ref(raw, om, require_keys=("reason", "chars"))

            if reextract:
                extracted = sections.extract(raw)
                if extracted["coverage"].get(TARGET_ITEM) != sec:
                    raise ValueError("REEXTRACTION_MISMATCH")

            para_lineage = []
            family = f"issuer:cik:{cik}"
            for idx, para in enumerate(paragraphs):
                _check_span_ref(raw, para, require_keys=("text", "kind"))
                if para["kind"] not in ("prose_block", "table_row"):
                    raise ValueError("INVALID_PARAGRAPH_KIND")
                if not isinstance(para["text"], str) or not para["text"].strip():
                    raise ValueError("EMPTY_PARAGRAPH_TEXT")
                kind_code = "t" if para["kind"] == "table_row" else "p"
                span_id = (
                    f"sec:{cik}:{d_entry['accessionNumber']}:{TARGET_ITEM}"
                    f":b{idx}:{kind_code}:{para['byte_start']}-{para['byte_end']}:{para['sha256'][:16]}"
                )
                spans.append({"id": span_id, "family": family, "text": para["text"]})
                para_lineage.append(
                    {
                        "span_id": span_id,
                        "period": period_label,
                        "kind": para["kind"],
                        "byte_start": para["byte_start"],
                        "byte_end": para["byte_end"],
                        "sha256": para["sha256"],
                        "text_bytes": len(para["text"].encode("utf-8")),
                    }
                )

            periods_lineage.append(
                {
                    "period": period_label,
                    "company": company,
                    "cik": cik,
                    "reportDate": d_entry["reportDate"],
                    "accessionNumber": d_entry["accessionNumber"],
                    "acceptanceDateTime": d_entry["acceptanceDateTime"],
                    "time_status": recomputed_time,
                    "source_sha256": d_entry["source_sha256"],
                    "source_bytes": len(raw),
                    "item_status": sec["status"],
                    "heading": sec["heading"],
                    "next_heading": sec["next_heading"],
                    "raw_range": sec["raw_range"],
                    "text_coverage": sec["text_coverage"],
                    "omission_count": len(omissions),
                    "omissions": omissions,
                    "paragraph_count": len(paragraphs),
                    "paragraphs": para_lineage,
                }
            )

        packet = {
            "status": "PARTIAL",
            "historical_status": "NOT_PASSED",
            "risks": list(sub.RISKS),
            "spans": spans,
        }
        results[company] = {
            "company": company,
            "slug": _slug(company),
            "cik": old_d["cik"],
            "family": f"issuer:cik:{old_d['cik']}",
            "item": TARGET_ITEM,
            "version": VERSION,
            "derivation_version": sections.VERSION,
            "replay": replay_info,
            "cutoff": derivation["cutoff"],
            "inventory_count": len(inventory),
            "historical_status": "NOT_PASSED",
            "historical_PIT": False,
            "full_filing_covered": False,
            "table_semantics_interpreted": False,
            "api_cash": "DISABLED",
            "limitations": list(sections.LIMITATIONS),
            "periods": periods_lineage,
            "packet": packet,
            "packet_hash": digest(packet),
        }
    return results


def prepare_company_bundles(
    store,
    company_data,
    *,
    identity,
    nonce,
    deadline,
    transport="recorded",
):
    """Freeze one two-period packet identically across two isolated gate-d-v2 seats."""
    if transport not in ("fake", "recorded"):
        raise ValueError("API_AND_RUNTIME_DISABLED")
    manifests = {seat: sub.manifest(seat, transport) for seat in sub.SEATS}
    bundles = store.freeze(
        identity,
        nonce,
        company_data["packet"],
        manifests,
        deadline=deadline,
        input_cap=INPUT_BYTE_CAP,
        output_cap=OUTPUT_BYTE_CAP,
    )
    seat_sizes = {}
    request_hashes = {}
    for seat in sub.SEATS:
        encoded_bytes = len(canonical(bundles[seat]).encode("utf-8"))
        if encoded_bytes > INPUT_BYTE_CAP:
            raise ValueError("INPUT_LIMIT")
        seat_sizes[seat] = encoded_bytes
        request_hashes[seat] = digest(bundles[seat])
    if canonical(bundles["gpt"]["packet"]) != canonical(bundles["gemini"]["packet"]):
        raise ValueError("SEAT_PACKET_MISMATCH")
    return bundles, {
        "identity": identity,
        "nonce": nonce,
        "deadline": deadline,
        "transport": transport,
        "input_byte_cap": INPUT_BYTE_CAP,
        "output_byte_cap": OUTPUT_BYTE_CAP,
        "seat_bundle_bytes": seat_sizes,
        "request_hashes": request_hashes,
        "packet_hash": digest(bundles["gpt"]["packet"]),
        "packet_identical_across_seats": True,
    }


def make_recorded_response(bundle, output):
    """Construct a synthetic recorded envelope bound to one seat bundle."""
    return {
        "request_hash": digest(bundle),
        "nonce": bundle["nonce"],
        "output": output,
    }


def make_exact_quote_record(bundle, span_index, *, claim_label="Synthetic exact-quote check"):
    """Build a synthetic recorded VALID response quoting one span verbatim."""
    spans = bundle["packet"]["spans"]
    span = spans[span_index]
    quote = span["text"][: min(60, len(span["text"]))]
    output = {
        "status": "COMPLETE",
        "claims": [{"text": claim_label, "citations": [{"id": span["id"], "quote": quote}]}],
    }
    if len(canonical(output).encode("utf-8")) > bundle["output_byte_cap"]:
        raise ValueError("OUTPUT_LIMIT")
    return make_recorded_response(bundle, output)


def _safe_summary_for_company(company_data, bundle_meta, report_data, replay_identical, pre_reveal_states):
    """Metadata-only summary: contains ZERO raw SEC filing prose or quoted text."""
    return {
        "version": VERSION,
        "company": company_data["company"],
        "slug": company_data["slug"],
        "cik": company_data["cik"],
        "family": company_data["family"],
        "item": company_data["item"],
        "derivation_version": company_data["derivation_version"],
        "inventory_count": company_data["inventory_count"],
        "cutoff": company_data["cutoff"],
        "status": "PARTIAL",
        "historical_status": company_data["historical_status"],
        "historical_PIT": False,
        "full_filing_covered": False,
        "table_semantics_interpreted": False,
        "api_cash": "DISABLED",
        "limitations": company_data["limitations"],
        "periods": [
            {
                "period": p["period"],
                "reportDate": p["reportDate"],
                "accessionNumber": p["accessionNumber"],
                "time_status": p["time_status"],
                "source_sha256": p["source_sha256"],
                "source_bytes": p["source_bytes"],
                "item_status": p["item_status"],
                "raw_range_sha256": p["raw_range"]["sha256"],
                "paragraph_count": p["paragraph_count"],
                "table_blocks": p["text_coverage"]["table_blocks"],
                "included_chars": p["text_coverage"]["included_chars"],
                "excluded_chars": p["text_coverage"]["excluded_chars"],
                "omission_count": p["omission_count"],
            }
            for p in company_data["periods"]
        ],
        "span_count": len(company_data["packet"]["spans"]),
        "bundle": bundle_meta,
        "pre_reveal_states": pre_reveal_states,
        "evaluation": {
            "synthetic_only": True,
            "decision": report_data["decision"],
            "coverage": report_data["coverage"],
            "missing_seats": report_data["missing_seats"],
            "revealed_in_m1": report_data["revealed_in_m1"],
            "duplicate_source_family": report_data["duplicate_source_family"],
            "independent_evidence": report_data["independent_evidence"],
            "replay_identical": replay_identical,
            "seats": {
                seat: {
                    "status": s["status"],
                    "provenance": s["provenance"],
                    "request_hash": s["request_hash"],
                    "missing_ids_count": len(s["missing_ids"]),
                    "families": s["families"],
                    "output_bytes": len(canonical(s["response"]).encode("utf-8")),
                    "api_cash": report_data["cost"][seat]["api_cash"],
                    "tokens": report_data["cost"][seat]["tokens"],
                }
                for seat, s in report_data["seats"].items()
            },
        },
    }


def evaluate_company_offline(
    out_dir,
    company_data,
    *,
    identity,
    nonce,
    deadline,
    now,
):
    """Run isolated synthetic recorded evaluation & reopen replay for one issuer."""
    out_dir = Path(out_dir)
    slug = company_data["slug"]
    db_path = _validate_target_path(out_dir / f"{slug}.db")
    gpt_bundle_path = _validate_target_path(out_dir / "bundles" / f"{slug}-gpt.json")
    gem_bundle_path = _validate_target_path(out_dir / "bundles" / f"{slug}-gemini.json")
    lineage_path = _validate_target_path(out_dir / f"{slug}-lineage.json")
    out_dir.mkdir(parents=True, exist_ok=True)

    store = sub.Adapter(str(db_path))
    try:
        bundles, bundle_meta = prepare_company_bundles(
            store, company_data, identity=identity, nonce=nonce, deadline=deadline, transport="recorded"
        )
        _write_json_exclusive(gpt_bundle_path, bundles["gpt"])
        _write_json_exclusive(gem_bundle_path, bundles["gemini"])
        _write_json_exclusive(
            lineage_path,
            {
                "version": VERSION,
                "company": company_data["company"],
                "cik": company_data["cik"],
                "family": company_data["family"],
                "item": TARGET_ITEM,
                "cutoff": company_data["cutoff"],
                "inventory_count": company_data["inventory_count"],
                "historical_status": "NOT_PASSED",
                "historical_PIT": False,
                "full_filing_covered": False,
                "table_semantics_interpreted": False,
                "api_cash": "DISABLED",
                "bundle": bundle_meta,
                "limitations": company_data["limitations"],
                "periods": company_data["periods"],
            },
        )

        # Cite prior period span in gpt seat and current period span in gemini seat
        # to prove same issuer across annual periods stays duplicate_source_family=True.
        prior_count = company_data["periods"][0]["paragraph_count"]
        gpt_rec = make_exact_quote_record(bundles["gpt"], 0, claim_label="Synthetic prior-period Item 7A check")
        gem_rec = make_exact_quote_record(
            bundles["gemini"], prior_count, claim_label="Synthetic current-period Item 7A check"
        )
        mid_report = store.import_record(identity, "gpt", gpt_rec, now)
        pre_reveal_states = {s: mid_report["seats"][s]["status"] for s in sub.SEATS}
        if pre_reveal_states != {"gpt": "SEALED_NOT_REVEALED", "gemini": "PENDING"}:
            raise ValueError("PRE_REVEAL_ISOLATION_FAILED")
        initial_report = store.import_record(identity, "gemini", gem_rec, now)
    finally:
        store.close()

    reopened = sub.Adapter(str(db_path))
    try:
        reopened_report = reopened.report(identity)
    finally:
        reopened.close()

    replay_identical = canonical(initial_report) == canonical(reopened_report)
    if not replay_identical:
        raise ValueError("REPLAY_MISMATCH")
    if (
        reopened_report["decision"] != "REVIEW"
        or reopened_report["coverage"] != "2/10"
        or reopened_report["missing_seats"] != 8
        or reopened_report["revealed_in_m1"] != 0
        or reopened_report["independent_evidence"] is not False
        or reopened_report["duplicate_source_family"] is not True
    ):
        raise ValueError("EVALUATION_INVARIANT_FAILED")

    return _safe_summary_for_company(company_data, bundle_meta, reopened_report, replay_identical, pre_reveal_states)


def main(argv=None):
    with _block_network():
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--manifest", required=True)
        parser.add_argument("--derivation", required=True)
        parser.add_argument("--output-dir", required=True)
        parser.add_argument("--summary-out")
        parser.add_argument("--now", required=True)
        parser.add_argument("--deadline", required=True)
        parser.add_argument("--companies", nargs="+", default=list(SUPPORTED_COMPANIES), choices=SUPPORTED_COMPANIES)
        args = parser.parse_args(argv)

        data = load_and_verify_item7a(args.manifest, args.derivation, tuple(args.companies))
        summaries = {}
        for company in args.companies:
            cd = data[company]
            identity = f"gate-d-item7a-{cd['slug']}-synthetic"
            nonce = digest({"version": VERSION, "company": company, "packet_hash": cd["packet_hash"]})[:32]
            summaries[company] = evaluate_company_offline(
                args.output_dir,
                cd,
                identity=identity,
                nonce=nonce,
                deadline=args.deadline,
                now=args.now,
            )
        overall = {
            "version": VERSION,
            "synthetic_only": True,
            "network_blocked": True,
            "api_calls": 0,
            "api_cash": "DISABLED",
            "historical_status": "NOT_PASSED",
            "historical_PIT": False,
            "small_v1_status": "BLOCKED",
            "old_unknown_hold_untouched": True,
            "companies": summaries,
        }
        if args.summary_out:
            _write_json_exclusive(args.summary_out, overall)
        print(canonical(overall))


if __name__ == "__main__":
    main()
