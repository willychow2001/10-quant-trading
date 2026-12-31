"""Offline socket-blocked tests for tenseat.gate_d_sections (Item 7A -> gate-d-v2)."""
import ast
import copy
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tenseat import gate_d_sections as gds
from tenseat import models, store as m1_store, subscription as sub
from tenseat.research import download, sections
from tenseat.research.common import canonical, digest

REPO = Path(__file__).resolve().parents[1]
SEC_MANIFEST = REPO / ".sec-local" / "run-20261221T083215346603.json"
SEC_DERIV = REPO / ".sec-local" / "derivations" / "sections-v2-review.json"
TRACKED_SUMMARY = REPO / "testing" / "gate-d-item7a" / "summary.json"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _write_cache(cache_dir, url, raw, retrieved_at):
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = _sha(url.encode("utf-8"))
    (cache_dir / f"{key}.raw").write_bytes(raw)
    meta = {
        "source": url,
        "final_url": url,
        "status": 200,
        "hash": _sha(raw),
        "retrieved_at": retrieved_at,
    }
    (cache_dir / f"{key}.json").write_text(json.dumps(meta), encoding="utf-8")
    return meta


def _synthetic_10k_html(label, *, extra_text=""):
    return (
        "<html><body>"
        "<div><h2>Item 7A. Quantitative and Qualitative Disclosures About Market Risk</h2></div>"
        f"<p>Synthetic {label} interest rate risk paragraph for offline verification only.{extra_text}</p>"
        "<table><tr><td>Synthetic</td><td>Row Value 100</td></tr></table>"
        "<div><h2>Item 8. Financial Statements and Supplementary Data</h2></div>"
        "<p>Synthetic ending boundary paragraph.</p>"
        "</body></html>"
    ).encode("utf-8")


def _build_synthetic_corpus(tmp_path, *, company="Apple", cik="0000320193",
                            extra_prior="", extra_curr="", cutoff="2026-12-21T08:32:15+00:00",
                            historical_pit=False, deriv_version="10k-static-v2",
                            time_override=None, include_periods=("prior", "current"),
                            item7a_status_override=None):
    base = tmp_path / "corpus"
    cache = base / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    ny = ZoneInfo("America/New_York")
    periods = {
        "prior": ("2025-09-27", "0000320193-25-000001", "2025-11-01T16:30:00-04:00", "2025-11-01 16:30:00", extra_prior),
        "current": ("2026-09-26", "0000320193-26-000002", "2026-11-01T16:30:00-05:00", "2026-11-01 16:30:00", extra_curr),
    }
    selected = [p for p in ("prior", "current") if p in include_periods]
    sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    rows = {
        "form": [],
        "accessionNumber": [],
        "reportDate": [],
        "acceptanceDateTime": [],
        "primaryDocument": [],
    }
    for name in selected:
        rdate, acc, adt, _, _ = periods[name]
        rows["form"].append("10-K")
        rows["accessionNumber"].append(acc)
        rows["reportDate"].append(rdate)
        rows["acceptanceDateTime"].append(adt)
        rows["primaryDocument"].append("doc.htm")
    sub_raw = json.dumps({"filings": {"recent": rows}}).encode("utf-8")
    sub_meta = _write_cache(cache, sub_url, sub_raw, cutoff)

    m_files, d_files = [], []
    for idx, name in enumerate(selected):
        rdate, acc, adt, ny_str, extra = periods[name]
        # Verify timezone sanity explicitly.
        assert download.instant(adt).astimezone(ny).strftime("%Y-%m-%d %H:%M:%S") == ny_str
        root_url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"
        html_raw = _synthetic_10k_html(f"{company} {rdate}", extra_text=extra)
        idx_raw = f"<div>Accepted</div><div>{ny_str}</div>".encode("utf-8")
        src_meta = _write_cache(cache, root_url + "doc.htm", html_raw, cutoff)
        idx_meta = _write_cache(cache, root_url + f"{acc}-index.html", idx_raw, cutoff)
        t_status = time_override if time_override is not None else "CROSSCHECKED_ACCEPTANCE"
        m_files.append({
            "company": company,
            "form": "10-K",
            "reportDate": rdate,
            "accessionNumber": acc,
            "acceptanceDateTime": adt,
            "primaryDocument": "doc.htm",
            "row": idx,
            "source": src_meta,
            "index_source": idx_meta,
            "submissions_source": sub_meta,
            "time_status": t_status,
            "parser": download.PARSER_VERSION,
            "parse_status": "UNSUPPORTED",
            "evidence": [],
        })
        ext = sections.extract(html_raw)
        if item7a_status_override is not None:
            ext["coverage"]["7A"]["status"] = item7a_status_override
        d_files.append({
            "company": company,
            "reportDate": rdate,
            "form": "10-K",
            "accessionNumber": acc,
            "acceptanceDateTime": adt,
            "source": src_meta,
            "cik": str(int(cik)),
            "time_status": t_status,
            **ext,
        })

    manifest_path = base / "run-manifest.json"
    summary_path = base / "offline-summary.json"
    verif_path = base / "verification-zh.md"
    manifest_obj = {
        "status": "NOT_PASSED",
        "historical_PIT": False,
        "cutoff": cutoff,
        "files": m_files,
    }
    manifest_path.write_text(json.dumps(manifest_obj, indent=2), encoding="utf-8")
    summary_path.write_text("{}", encoding="utf-8")
    verif_path.write_text("synthetic\n", encoding="utf-8")

    inv_files = [manifest_path, summary_path, verif_path] + sorted(p for p in cache.rglob("*") if p.is_file())
    inventory = {str(p.relative_to(base)): _sha(p.read_bytes()) for p in inv_files}
    deriv_path = base / "sections-v2-synthetic.json"
    deriv_obj = {
        "version": deriv_version,
        "status": "PARTIAL",
        "historical_status": "NOT_PASSED",
        "historical_PIT": historical_pit,
        "cutoff": cutoff,
        "input_inventory": inventory,
        "files": d_files,
        "diffs": [],
        "limitations": list(sections.LIMITATIONS),
    }
    deriv_path.write_text(json.dumps(deriv_obj, indent=2), encoding="utf-8")
    return base, manifest_path, deriv_path, inventory


def test_module_has_zero_network_api_or_neon_imports():
    tree = ast.parse((REPO / "tenseat" / "gate_d_sections.py").read_text("utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module)
            for alias in node.names:
                imported.add(alias.name)
    for forbidden in ("neon", "neon_budget", "neon_count_tokens", "urllib", "http", "subprocess", "requests"):
        assert forbidden not in imported


def test_synthetic_happy_isolation_replay_and_safe_summary(tmp_path):
    _, manifest_path, deriv_path, _ = _build_synthetic_corpus(tmp_path)
    data = gds.load_and_verify_item7a(manifest_path, deriv_path, ("Apple",))
    cd = data["Apple"]
    assert cd["family"] == "issuer:cik:320193"
    assert cd["historical_status"] == "NOT_PASSED"
    assert cd["historical_PIT"] is False
    assert cd["full_filing_covered"] is False
    assert cd["table_semantics_interpreted"] is False
    assert len(cd["packet"]["spans"]) == 4  # 2 paras x 2 periods

    out_dir = tmp_path / "out"
    summary = gds.evaluate_company_offline(
        out_dir,
        cd,
        identity="syn-apple-7a",
        nonce="syn-nonce-001",
        deadline="2027-01-01T00:00:00Z",
        now="2026-12-31T00:00:00Z",
    )
    assert summary["bundle"]["packet_identical_across_seats"] is True
    assert summary["bundle"]["seat_bundle_bytes"]["gpt"] <= 32_000
    assert summary["bundle"]["seat_bundle_bytes"]["gemini"] <= 32_000
    assert summary["bundle"]["request_hashes"]["gpt"] != summary["bundle"]["request_hashes"]["gemini"]
    assert summary["pre_reveal_states"] == {"gpt": "SEALED_NOT_REVEALED", "gemini": "PENDING"}
    ev = summary["evaluation"]
    assert ev["decision"] == "REVIEW"
    assert ev["coverage"] == "2/10"
    assert ev["missing_seats"] == 8
    assert ev["revealed_in_m1"] == 0
    assert ev["duplicate_source_family"] is True
    assert ev["independent_evidence"] is False
    assert ev["replay_identical"] is True
    for seat in ("gpt", "gemini"):
        assert ev["seats"][seat]["status"] == "VALID"
        assert ev["seats"][seat]["provenance"] == "IMPORTED_UNVERIFIED"
        assert ev["seats"][seat]["api_cash"] == "DISABLED"
        assert ev["seats"][seat]["tokens"] is None

    # Safe summary contains ZERO source prose/quotes.
    summary_text = canonical(summary)
    assert "interest rate risk paragraph" not in summary_text
    assert "Row Value 100" not in summary_text
    assert "Synthetic prior-period" not in summary_text

    # Re-running against same output dir fails closed (no overwrite).
    with pytest.raises(ValueError, match="OUTPUT_ALREADY_EXISTS"):
        gds.evaluate_company_offline(
            out_dir, cd, identity="syn-apple-7a", nonce="syn-nonce-001",
            deadline="2027-01-01T00:00:00Z", now="2026-12-31T00:00:00Z",
        )


def test_synthetic_inexact_citation_conflict_replay_and_unknown_recovery(tmp_path):
    _, manifest_path, deriv_path, _ = _build_synthetic_corpus(tmp_path)
    cd = gds.load_and_verify_item7a(manifest_path, deriv_path, ("Apple",))["Apple"]
    db = tmp_path / "eval.db"
    store = sub.Adapter(str(db))
    try:
        bundles, _ = gds.prepare_company_bundles(
            store, cd, identity="syn-neg", nonce="n-neg", deadline="2027-01-01T00:00:00Z"
        )
        s0 = bundles["gpt"]["packet"]["spans"][0]
        s1 = bundles["gemini"]["packet"]["spans"][2]
        # Inexact quote -> INVALID_CITATION.
        bad_gpt = gds.make_recorded_response(bundles["gpt"], {
            "status": "COMPLETE",
            "claims": [{"text": "bad", "citations": [{"id": s0["id"], "quote": "NOT IN SOURCE TEXT"}]}],
        })
        # Missing span ID -> INVALID_CITATION (cross-span / fabricated id).
        bad_gem = gds.make_recorded_response(bundles["gemini"], {
            "status": "COMPLETE",
            "claims": [{"text": "bad", "citations": [{"id": "sec:fake:id", "quote": s1["text"][:10]}]}],
        })
        store.import_record("syn-neg", "gpt", bad_gpt, "2026-12-31T00:00:00Z")
        rep = store.import_record("syn-neg", "gemini", bad_gem, "2026-12-31T00:00:00Z")
        assert rep["seats"]["gpt"]["status"] == "INVALID_CITATION"
        assert rep["seats"]["gemini"]["status"] == "INVALID_CITATION"
        assert rep["decision"] == "REVIEW"

        # Idempotent exact replay succeeds.
        rep2 = store.import_record("syn-neg", "gpt", bad_gpt, "2026-12-31T00:00:00Z")
        assert canonical(rep2) == canonical(rep)

        # Modified content for same identity/seat conflicts.
        mod_gpt = gds.make_exact_quote_record(bundles["gpt"], 0)
        with pytest.raises(ValueError, match="SEALED_CONFLICT"):
            store.import_record("syn-neg", "gpt", mod_gpt, "2026-12-31T00:00:00Z")

        # UNKNOWN recovery on an interrupted seat (never replaced by later import).
        bundles_u, _ = gds.prepare_company_bundles(
            store, cd, identity="syn-unk", nonce="n-unk", deadline="2027-01-01T00:00:00Z"
        )
        assert store.begin("syn-unk", "gpt", "2026-12-31T00:00:00Z") is True
        store.recover("syn-unk", "2026-12-31T00:01:00Z")
        good_rec = gds.make_exact_quote_record(bundles_u["gpt"], 0)
        with pytest.raises(ValueError, match="SEALED_CONFLICT"):
            store.import_record("syn-unk", "gpt", good_rec, "2026-12-31T00:02:00Z")
        rep_u = store.report("syn-unk")
        assert rep_u["seats"]["gpt"]["status"] == "SEALED_NOT_REVEALED"
        gem_u = gds.make_exact_quote_record(bundles_u["gemini"], 2)
        rep_u2 = store.import_record("syn-unk", "gemini", gem_u, "2026-12-31T00:03:00Z")
        assert rep_u2["seats"]["gpt"]["status"] == "UNKNOWN"
        assert rep_u2["seats"]["gpt"]["control"] == "UNKNOWN"
        assert rep_u2["seats"]["gemini"]["status"] == "VALID"
    finally:
        store.close()


def test_full_byte_caps_fail_closed_no_silent_truncation(tmp_path):
    _, manifest_path, deriv_path, _ = _build_synthetic_corpus(tmp_path, extra_prior=" A" * 16_000)
    cd = gds.load_and_verify_item7a(manifest_path, deriv_path, ("Apple",))["Apple"]
    store = sub.Adapter(":memory:")
    try:
        with pytest.raises(ValueError, match="INPUT_LIMIT"):
            gds.prepare_company_bundles(
                store, cd, identity="syn-big", nonce="n-big", deadline="2027-01-01T00:00:00Z"
            )
    finally:
        store.close()

    # Exact 32,000-byte boundary check via synthetic packet padding, and >8,000 output cap.
    sub_dir = tmp_path / "small"
    sub_dir.mkdir()
    _, m2, d2, _ = _build_synthetic_corpus(sub_dir)
    cd2 = gds.load_and_verify_item7a(m2, d2, ("Apple",))["Apple"]
    store2 = sub.Adapter(":memory:")
    try:
        bundles, _ = gds.prepare_company_bundles(
            store2, cd2, identity="syn-outcap", nonce="n-oc", deadline="2027-01-01T00:00:00Z"
        )
        big_out = gds.make_recorded_response(bundles["gpt"], {
            "status": "COMPLETE",
            "claims": [{"text": "X" * 8_100, "citations": []}],
        })
        store2.import_record("syn-outcap", "gpt", big_out, "2026-12-31T00:00:00Z")
        ok_gem = gds.make_exact_quote_record(bundles["gemini"], 2)
        rep = store2.import_record("syn-outcap", "gemini", ok_gem, "2026-12-31T00:00:00Z")
        assert rep["seats"]["gpt"]["status"] == "OUTPUT_LIMIT"
        assert "rejected_hash" in rep["seats"]["gpt"]["response"]
    finally:
        store2.close()


@pytest.mark.parametrize("bad_case", [
    "one_period", "bad_version", "pit_true", "time_unverified",
    "unsupported_7a", "unknown_company", "api_transport",
    "tamper_para_text", "tamper_para_sha", "tamper_raw",
    "tamper_inventory", "traversal_inventory", "future_acceptance",
])
def test_fail_closed_validation_and_tamper_checks(tmp_path, bad_case):
    kwargs = {}
    if bad_case == "one_period":
        kwargs["include_periods"] = ("current",)
    elif bad_case == "bad_version":
        kwargs["deriv_version"] = "10k-static-v1"
    elif bad_case == "pit_true":
        kwargs["historical_pit"] = True
    elif bad_case == "time_unverified":
        kwargs["time_override"] = "TIME_UNVERIFIED"
    elif bad_case == "unsupported_7a":
        kwargs["item7a_status_override"] = "UNSUPPORTED_EMPTY_OR_TOC"

    base, manifest_path, deriv_path, _ = _build_synthetic_corpus(tmp_path, **kwargs)
    if bad_case == "unknown_company":
        with pytest.raises(ValueError, match="UNSUPPORTED_COMPANY"):
            gds.load_and_verify_item7a(manifest_path, deriv_path, ("Nokia",))
        return
    if bad_case == "api_transport":
        cd = gds.load_and_verify_item7a(manifest_path, deriv_path, ("Apple",))["Apple"]
        st = sub.Adapter(":memory:")
        try:
            with pytest.raises(ValueError, match="API_AND_RUNTIME_DISABLED"):
                gds.prepare_company_bundles(
                    st, cd, identity="x", nonce="y", deadline="2027-01-01T00:00:00Z", transport="api"
                )
        finally:
            st.close()
        return

    if bad_case in ("tamper_para_text", "tamper_para_sha", "tamper_inventory", "traversal_inventory", "future_acceptance"):
        deriv = json.loads(deriv_path.read_text("utf-8"))
        if bad_case == "tamper_para_text":
            deriv["files"][0]["coverage"]["7A"]["paragraphs"][0]["text"] += " TAMPERED"
        elif bad_case == "tamper_para_sha":
            deriv["files"][0]["coverage"]["7A"]["paragraphs"][0]["sha256"] = "0" * 64
        elif bad_case == "tamper_inventory":
            deriv["input_inventory"]["offline-summary.json"] = "0" * 64
        elif bad_case == "traversal_inventory":
            deriv["input_inventory"]["../escape.json"] = "0" * 64
        elif bad_case == "future_acceptance":
            deriv["cutoff"] = "2026-01-01T00:00:00+00:00"
        deriv_path.write_text(json.dumps(deriv), encoding="utf-8")
    elif bad_case == "tamper_raw":
        raw_files = list((base / "cache").glob("*.raw"))
        raw_files[0].write_bytes(raw_files[0].read_bytes() + b" ")

    with pytest.raises(ValueError):
        gds.load_and_verify_item7a(manifest_path, deriv_path, ("Apple",))


def test_refuses_m1_db_and_forbidden_paths(tmp_path):
    m1_db = tmp_path / "foreign.db"
    st = m1_store.Store(str(m1_db))
    st.close()
    before = m1_db.read_bytes()
    with pytest.raises(ValueError, match="REFUSE_SHARED_M1_OR_RESEARCH_DB"):
        sub.Adapter(str(m1_db))
    assert m1_db.read_bytes() == before

    for bad_name in (
        ".env",
        "paper.db",
        "m2-research.db",
        ".tenseat-neon-v1.sqlite",
        ".tenseat-neon-v1.sqlite-wal",
        ".tenseat-neon-v1.sqlite-shm",
        ".tenseat-neon-v1.sqlite-journal",
        ".tenseat-neon-v1.sqlite.lock",
        ".TENSEAT-NEON-V1.SQLITE-WAL",
        ".tenseat-neon-activation-v1.sqlite",
        ".tenseat-neon-activation-v1.sqlite-wal",
        "tenseat-neon-v1.sqlite",
        "tenseat-neon-v1.sqlite-wal",
        "tenseat-neon-activation-v1.sqlite",
        "tenseat-neon-activation-v1.sqlite-shm",
    ):
        with pytest.raises(ValueError, match="FORBIDDEN_OUTPUT_PATH"):
            gds._validate_target_path(tmp_path / bad_name)
    assert gds._validate_target_path(tmp_path / "apple.db") == tmp_path / "apple.db"
    assert gds._validate_target_path(tmp_path / "summary.json") == tmp_path / "summary.json"


def test_cli_synthetic_round_trip(tmp_path, capsys):
    _, manifest_path, deriv_path, _ = _build_synthetic_corpus(tmp_path)
    out_dir = tmp_path / "cli-out"
    sum_path = tmp_path / "cli-summary.json"
    gds.main([
        "--manifest", str(manifest_path),
        "--derivation", str(deriv_path),
        "--output-dir", str(out_dir),
        "--summary-out", str(sum_path),
        "--now", "2026-12-31T00:00:00Z",
        "--deadline", "2027-01-01T00:00:00Z",
        "--companies", "Apple",
    ])
    captured = json.loads(capsys.readouterr().out)
    assert captured == json.loads(sum_path.read_text("utf-8"))
    assert captured["api_calls"] == 0
    assert captured["api_cash"] == "DISABLED"
    assert captured["small_v1_status"] == "BLOCKED"
    assert captured["old_unknown_hold_untouched"] is True


@pytest.mark.skipif(not SEC_MANIFEST.is_file() or not SEC_DERIV.is_file(), reason="private .sec-local files absent")
def test_saved_apple_and_bloom_item7a_end_to_end(tmp_path):
    data = gds.load_and_verify_item7a(SEC_MANIFEST, SEC_DERIV, ("Apple", "Bloom Energy"))
    expected = {
        "Apple": (20, 9493, 9492),
        "Bloom Energy": (33, 15592, 15591),
    }
    summaries = {}
    for company, (exp_spans, exp_gpt, exp_gem) in expected.items():
        cd = data[company]
        assert len(cd["packet"]["spans"]) == exp_spans
        out_dir = tmp_path / cd["slug"]
        identity = f"gate-d-item7a-{cd['slug']}-synthetic"
        nonce = digest({"version": gds.VERSION, "company": company, "packet_hash": cd["packet_hash"]})[:32]
        s = gds.evaluate_company_offline(
            out_dir, cd, identity=identity, nonce=nonce,
            deadline="2027-01-01T00:00:00Z", now="2026-12-31T00:00:00Z",
        )
        assert s["bundle"]["seat_bundle_bytes"]["gpt"] == exp_gpt
        assert s["bundle"]["seat_bundle_bytes"]["gemini"] == exp_gem
        assert exp_gpt <= 32_000 and exp_gem <= 32_000
        assert s["evaluation"]["duplicate_source_family"] is True
        assert s["evaluation"]["independent_evidence"] is False
        assert s["evaluation"]["decision"] == "REVIEW"
        assert s["evaluation"]["coverage"] == "2/10"
        assert s["evaluation"]["revealed_in_m1"] == 0
        assert s["evaluation"]["replay_identical"] is True
        # Ensure ZERO raw SEC filing prose leaks into safe summary.
        rendered = canonical(s)
        for sp in cd["packet"]["spans"]:
            if len(sp["text"]) >= 40:
                assert sp["text"][:40] not in rendered
        summaries[company] = s

        # Also exercise inexact quote, modified-content conflict, and UNKNOWN on real bundle.
        neg_db = out_dir / "neg.db"
        st = sub.Adapter(str(neg_db))
        try:
            bundles, _ = gds.prepare_company_bundles(
                st, cd, identity=f"neg-{cd['slug']}", nonce="neg-n", deadline="2027-01-01T00:00:00Z"
            )
            bad = gds.make_recorded_response(bundles["gpt"], {
                "status": "COMPLETE",
                "claims": [{"text": "bad", "citations": [{"id": bundles["gpt"]["packet"]["spans"][0]["id"], "quote": "XYZ_NOT_IN_10K"}]}],
            })
            st.import_record(f"neg-{cd['slug']}", "gpt", bad, "2026-12-31T00:00:00Z")
            with pytest.raises(ValueError, match="SEALED_CONFLICT"):
                st.import_record(f"neg-{cd['slug']}", "gpt", gds.make_exact_quote_record(bundles["gpt"], 0), "2026-12-31T00:00:00Z")
            assert st.begin(f"neg-{cd['slug']}", "gemini", "2026-12-31T00:00:00Z") is True
            st.recover(f"neg-{cd['slug']}", "2026-12-31T00:01:00Z")
            rep = st.report(f"neg-{cd['slug']}")
            assert rep["seats"]["gpt"]["status"] == "INVALID_CITATION"
            assert rep["seats"]["gemini"]["status"] == "UNKNOWN"
        finally:
            st.close()

    if TRACKED_SUMMARY.is_file():
        tracked = json.loads(TRACKED_SUMMARY.read_text("utf-8"))
        assert tracked["companies"] == summaries
