"""Offline tests for Item 52 fail-closed small-budget prototype and P0/P1/P2 gates."""
from decimal import Decimal
import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys

import pytest

from tenseat import neon as n, neon_budget as b

KEY = "AQ.synthetic_small_key_1234567890"
END = "2099-01-01T00:00:00Z"
OLD_ID = "neon-synthetic-01"
SMALL_ID = "neon-synthetic-small-01"
SMALL_AUTH = dict(
    enabled=True,
    verified_price=b.VERSION,
    cash_bound=True,
    envelope=b.SMALL_ENVELOPE,
    verified_small_price=b.SMALL_VERSION,
)


def small_reply(prompt=85, thoughts=25, answer=15, model=None, tier=None):
    um = {
        "promptTokenCount": prompt,
        "thoughtsTokenCount": thoughts,
        "candidatesTokenCount": answer,
        "totalTokenCount": prompt + thoughts + answer,
    }
    if tier is not None:
        um["serviceTier"] = tier
    return {
        "modelVersion": b.MODEL if model is None else model,
        "usageMetadata": um,
        "candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": '{"status":"COMPLETE","claims":[]}'}]}}],
    }


@pytest.fixture
def existing_e581(tmp_path, monkeypatch):
    """Simulate existing e581 authority: prior=10000 + old HOLD=4730112 UNKNOWN unreconciled."""
    ledger = tmp_path / "ledger.sqlite"
    anchor = tmp_path / "anchor.sqlite"
    monkeypatch.setattr(b, "LEDGER", ledger)
    monkeypatch.setattr(b, "ANCHOR", anchor)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    b.activate_once(b.RUN, 10_000, n.digest("simulated-e581-audit"))
    b.setup(10_000)
    b.reserve(OLD_ID, n.digest("old-request"), n.digest("old-wire"))
    b.record(OLD_ID, "UNKNOWN")
    assert b.report()["used"] == 4_740_112
    assert b.report()["remaining"] == 259_888
    return tmp_path, ledger, anchor


def _allow_isolated_mock_only(monkeypatch):
    """TEST-ONLY mock bypass inside pytest. Production code has NO override flag or env."""
    monkeypatch.setattr(b, "require_small_token_bound_proof", lambda _spec: None)


# ---------------------------------------------------------------------------
# P0: Real unpatched production gates MUST fail closed with 0 reserves / 0 POST
# ---------------------------------------------------------------------------

def test_p0_unproven_bound_blocks_all_production_entry_points(existing_e581, monkeypatch):
    tmp_path, _, _ = existing_e581
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))

    spec = b.verify_small_price(b.SMALL_VERSION)
    assert spec["token_bound_status"] == "CONSERVATIVE_ENGINEERING_BOUND_NOT_VENDOR_PROOF"

    # 1. Direct reserve() API MUST fail closed before any DB mutation.
    with pytest.raises(ValueError, match="SMALL_TOKEN_BOUND_UNPROVEN"):
        b.reserve(SMALL_ID, n.digest("rh"), n.digest("wh"), envelope=b.SMALL_ENVELOPE)

    # 2. small_preflight_existing() MUST fail closed.
    with pytest.raises(ValueError, match="SMALL_TOKEN_BOUND_UNPROVEN"):
        b.small_preflight_existing(10_000, old_identity=OLD_ID, new_identity=SMALL_ID)

    # 3. dispatch() MUST fail closed before store.begin(), reserve(), and _post().
    store = n.NeonAdapter(tmp_path / "blocked.db")
    try:
        store.freeze(SMALL_ID, "00000000-0000-0000-0000-000000000001",
                     n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "BLOCKED_TOKEN_BOUND_UNPROVEN"
        # Seat must remain PENDING (never even transitioned to INTENT).
        assert store.report(SMALL_ID)["seats"]["gemini"] == {"status": "PENDING"}
    finally:
        store.close()

    # 4. Sequential 5 small-v1 calls (mirrors probe 1c) MUST ALL fail closed.
    for idx in range(1, 6):
        sid = f"neon-synthetic-small-0{idx}"
        st = n.NeonAdapter(tmp_path / f"seq{idx}.db")
        try:
            st.freeze(sid, f"00000000-0000-0000-0000-00000000001{idx}",
                      n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
            assert n.dispatch(st, sid, **SMALL_AUTH) == "BLOCKED_TOKEN_BOUND_UNPROVEN"
        finally:
            st.close()

    # 5. CLI send --envelope small-v1 MUST fail closed with 0 reserves and 0 POSTs.
    db_path = tmp_path / "cli-blocked.db"
    monkeypatch.setattr(sys, "argv", [
        "neon", "prepare", "--db", str(db_path), "--identity", SMALL_ID,
        "--nonce", "00000000-0000-0000-0000-000000000009", "--deadline", END,
        "--envelope", b.SMALL_ENVELOPE,
    ])
    n.main()
    monkeypatch.setattr(sys, "argv", [
        "neon", "send", "--db", str(db_path), "--identity", SMALL_ID,
        "--enable-neon-api", "--verified-price", b.VERSION, "--verified-cash-bound",
        "--envelope", b.SMALL_ENVELOPE, "--verified-small-price", b.SMALL_VERSION,
    ])
    assert n.main() == "BLOCKED_TOKEN_BOUND_UNPROVEN"

    assert calls == []
    rep = b.report()
    assert len(rep["attempts"]) == 1
    assert rep["used"] == 4_740_112
    assert rep["remaining"] == 259_888
    assert not rep["stopped"]


@pytest.mark.parametrize("forged_status", ["PROVEN", "VENDOR_PROVEN", "VERIFIED", "COUNT_TOKENS_OK"])
def test_p0_forged_proof_status_or_self_signed_json_cannot_unlock(existing_e581, tmp_path, monkeypatch, forged_status):
    forged = json.loads(b.SMALL_PRICE.read_text("utf-8"))
    forged["token_bound_status"] = forged_status
    forged_path = tmp_path / "forged-small.json"
    forged_path.write_text(json.dumps(forged), "utf-8")
    monkeypatch.setattr(b, "SMALL_PRICE", forged_path)
    # Even if attacker also re-pins SMALL_PIN, both verify_small_price AND require_small_token_bound_proof block!
    with pytest.raises(ValueError, match="SMALL_PRICE_UNVERIFIED"):
        b.verify_small_price(b.SMALL_VERSION)
    monkeypatch.setattr(b, "SMALL_PIN", n.digest(forged))
    with pytest.raises(ValueError, match="SMALL_PRICE_UNVERIFIED"):
        b.reserve(SMALL_ID, "rh", "wh", envelope=b.SMALL_ENVELOPE)
    # Even directly calling require_small_token_bound_proof(forged) fails unconditionally!
    with pytest.raises(ValueError, match="SMALL_TOKEN_BOUND_UNPROVEN"):
        b.require_small_token_bound_proof(forged)
    assert len(b.report()["attempts"]) == 1


# ---------------------------------------------------------------------------
# P1: MSIX namespace detection + NTFS junction & hardlink protections
# ---------------------------------------------------------------------------

def test_p1_msix_namespace_detection_synthetic():
    ok = b.require_expected_msix_namespace(
        base_prefix=r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.13_3.13.3824.0_x64__qbz5n2kfra8p0",
        base_executable=r"C:\Users\Fake\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\python.exe",
        platform="win32",
    )
    assert ok["mode"] == "MSIX_VIRTUALIZED"
    assert ok["package_family_name"] == b.EXPECTED_MSIX_PFN
    assert ok["local_appdata_split_risk"] is True

    # Native non-MSIX Python rejected.
    with pytest.raises(ValueError, match="RUNTIME_NAMESPACE_MISMATCH"):
        b.require_expected_msix_namespace(
            base_prefix=r"C:\Python313",
            base_executable=r"C:\Python313\python.exe",
            platform="win32",
        )
    # Different MSIX PFN (e.g. Python 3.14) rejected.
    with pytest.raises(ValueError, match="RUNTIME_NAMESPACE_MISMATCH"):
        b.require_expected_msix_namespace(
            base_prefix=r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.14_3.14.100.0_x64__qbz5n2kfra8p0",
            base_executable=r"C:\Users\Fake\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.14_qbz5n2kfra8p0\python.exe",
            platform="win32",
        )
    # Conflicting prefix vs executable PFNs rejected.
    with pytest.raises(ValueError, match="RUNTIME_NAMESPACE_MISMATCH"):
        b.require_expected_msix_namespace(
            base_prefix=r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.13_3.13.3824.0_x64__qbz5n2kfra8p0",
            base_executable=r"C:\Users\Fake\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.14_qbz5n2kfra8p0\python.exe",
            platform="win32",
        )


def test_p1_locked_rejects_ntfs_junction_parent_and_hardlink(tmp_path, monkeypatch):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    ledger = real_dir / "ledger.sqlite"
    anchor = real_dir / "anchor.sqlite"
    monkeypatch.setattr(b, "LEDGER", ledger)
    monkeypatch.setattr(b, "ANCHOR", anchor)
    b.activate_once(b.RUN, 10_000, n.digest("junc-test"))

    # Hardlink on ledger rejected.
    hl = real_dir / "ledger-hardlink.sqlite"
    os.link(ledger, hl)
    try:
        with pytest.raises(ValueError, match="AUTHORITY"):
            b.report()
    finally:
        hl.unlink()
    assert b.report()["used"] == 10_000

    # NTFS junction parent rejected (reproduces probe_4e).
    junc_dir = tmp_path / "junc"
    mkj = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc_dir), str(real_dir)], capture_output=True)
    if mkj.returncode == 0:
        try:
            monkeypatch.setattr(b, "LEDGER", junc_dir / "ledger.sqlite")
            monkeypatch.setattr(b, "ANCHOR", junc_dir / "anchor.sqlite")
            with pytest.raises(ValueError, match="AUTHORITY"):
                b.report()
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(junc_dir)], capture_output=True)


# ---------------------------------------------------------------------------
# P2: Safe env overrides + reconcile() enforces _valid_usage_for_spec
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("var", b.UNSAFE_TRUST_PROXY_ENV_VARS)
def test_p2_unsafe_env_overrides_rejected_with_synthetic_dict(var):
    b.assert_safe_env_overrides({})
    with pytest.raises(ValueError, match="UNSAFE_ENV_OVERRIDE"):
        b.assert_safe_env_overrides({var: "synthetic-value"})


def test_p2_reconcile_rejects_invalid_small_usage_as_breach(existing_e581):
    # Reproduces probe_3a: bypassed METERED row with prompt=8193, gross=24609 <= 32256
    # MUST reconcile to BREACH, NEVER VERIFIED.
    with b.transaction() as db:
        db.execute("INSERT INTO holds VALUES(?,?,?,?)",
                   (n.digest(SMALL_ID), "rh-3a", "wh-3a", b.SMALL_HOLD))
        db.execute("INSERT INTO results VALUES(?,?,?,?,?,?)",
                   (n.digest(SMALL_ID), "METERED", 8193, 1, 1, 8193 * 3 + 30))
    assert b.report()["stopped"] is True
    assert b.reconcile(SMALL_ID, 24_609, 0, 24_609) == "BREACH"
    assert b.report()["stopped"] is True
    # Old e581 UNKNOWN still cannot be reconciled.
    with pytest.raises(ValueError):
        b.reconcile(OLD_ID, 0, 0, 0)


# ---------------------------------------------------------------------------
# Hypothetical estimate arithmetic & isolated mock downstream tests
# (NO production override exists; monkeypatch is strictly test-only!)
# ---------------------------------------------------------------------------

def test_exact_decimal_hypothetical_estimate_derivation():
    spec = b.verify_small_price(b.SMALL_VERSION)
    assert spec["base_price_pin"] == b.PIN
    assert Decimal(spec["max_wire_bytes"]) * Decimal(spec["byte_to_token_factor"]) + Decimal(spec["special_overhead_tokens"]) == Decimal(8_192)
    assert Decimal(spec["max_input_tokens"]) == Decimal(b.SMALL_INPUT) == Decimal(8_192)
    assert Decimal(spec["max_output_tokens"]) == Decimal(b.SMALL_OUTPUT) == Decimal(512)
    assert Decimal(spec["max_total_tokens"]) == Decimal(b.SMALL_TOTAL) == Decimal(8_704)
    pre_buf = Decimal(8_192) * Decimal(3) + Decimal(512) * Decimal(15)
    assert pre_buf == Decimal(32_256) == Decimal(b.SMALL_PRE_BUFFER_MAX)
    assert (pre_buf * Decimal(2)) / Decimal(1) == Decimal(64_512) == Decimal(b.SMALL_HOLD)
    assert b.SMALL_HOLD <= b.SMALL_TARGET_CEILING == 100_000
    assert 4_740_112 + b.SMALL_HOLD == 4_804_624
    assert b.LIMIT - 4_804_624 == 195_376
    assert spec["token_bound_status"] == "CONSERVATIVE_ENGINEERING_BOUND_NOT_VENDOR_PROOF"
    # Existing full-v1 constants remain untouched.
    assert b.HOLD == 4_730_112 and b.LIMIT == 5_000_000 and b.CONTEXT == 1_048_576 and b.OUTPUT == 512


def test_isolated_mock_downstream_small_flow_and_reconcile(existing_e581, monkeypatch):
    _allow_isolated_mock_only(monkeypatch)
    tmp_path, _, _ = existing_e581
    calls = []

    def post(data, key):
        calls.append(data)
        assert key == KEY
        assert len(data) <= b.SMALL_MAX_WIRE_BYTES
        assert all(0x20 <= byte <= 0x7e for byte in data)
        body = json.loads(data)
        assert set(body) == {"contents", "generationConfig"}
        assert b.report()["used"] == 4_740_112 + b.SMALL_HOLD
        return json.dumps(small_reply(prompt=85, thoughts=25, answer=15)).encode()

    monkeypatch.setattr(n, "_post", post)
    info = b.small_preflight_existing(10_000, old_identity=OLD_ID, new_identity=SMALL_ID)
    assert info["used"] == 4_740_112 and info["remaining"] == 259_888 and info["small_hold"] == 64_512

    store = n.NeonAdapter(tmp_path / "mock-small.db")
    try:
        bundles = store.freeze(SMALL_ID, "00000000-0000-0000-0000-000000000001",
                               n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "SEALED_AWAITING_INVOICE"
        assert store.report(SMALL_ID)["seats"]["gemini"] == {"status": "SEALED_NOT_REVEALED"}
        gpt_bundle = store.bundles(SMALL_ID)["gpt"]
        revealed = store.import_record(
            SMALL_ID, "gpt",
            {"nonce": gpt_bundle["nonce"], "request_hash": n.digest(gpt_bundle),
             "output": {"status": "COMPLETE", "claims": []}},
            n.now(),
        )
        assert (revealed["decision"], revealed["coverage"], revealed["revealed_in_m1"]) == ("REVIEW", "2/10", 0)
        assert revealed["seats"]["gemini"]["status"] == "VALID"
        diag = n.read_diag(n.diag_path(store, SMALL_ID), expected_identity=SMALL_ID)
        assert diag["phase"] == "FINAL" and diag["outcome"] == "SEALED_AWAITING_INVOICE"
    finally:
        store.close()

    assert len(calls) == 1
    assert b.reconcile(SMALL_ID, 855, 55, 1710) == "VERIFIED"
    assert b.report()["used"] == 4_740_112 + 1710


def test_old_identity_and_envelope_confusion_blocked(existing_e581, monkeypatch):
    _allow_isolated_mock_only(monkeypatch)
    tmp_path, _, _ = existing_e581
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))

    s1 = n.NeonAdapter(tmp_path / "retry_old.db")
    try:
        s1.freeze(OLD_ID, "new-nonce", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(s1, OLD_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s1.close()

    s2 = n.NeonAdapter(tmp_path / "mix1.db")
    try:
        s2.freeze(SMALL_ID, "n2", n.fixture(), n.manifests(b.DEFAULT_ENVELOPE), deadline=END)
        assert n.dispatch(s2, SMALL_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s2.close()

    s3 = n.NeonAdapter(tmp_path / "mix2.db")
    try:
        s3.freeze(SMALL_ID, "n3", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(s3, SMALL_ID, enabled=True, verified_price=b.VERSION, cash_bound=True) == "BLOCKED_OR_UNKNOWN"
        assert n.dispatch(s3, SMALL_ID, **{**SMALL_AUTH, "verified_small_price": None}) == "BLOCKED_OR_UNKNOWN"
        assert n.dispatch(s3, SMALL_ID, **{**SMALL_AUTH, "envelope": "invalid"}) == "BLOCKED"
    finally:
        s3.close()
    assert not calls and len(b.report()["attempts"]) == 1


def test_small_wire_overflow_and_non_ascii_rejected(existing_e581, monkeypatch):
    _allow_isolated_mock_only(monkeypatch)
    tmp_path, _, _ = existing_e581
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))

    s = n.NeonAdapter(tmp_path / "big_wire.db")
    try:
        s.freeze(SMALL_ID, "x" * 200, n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        with pytest.raises(ValueError, match="INPUT"):
            n.wire(s.bundles(SMALL_ID)["gemini"], envelope=b.SMALL_ENVELOPE)
        assert n.dispatch(s, SMALL_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s.close()
    with pytest.raises(ValueError, match="INPUT"):
        n.wire({"text": "中文"}, envelope=b.SMALL_ENVELOPE)
    with monkeypatch.context() as m:
        m.setattr(n, "canonical", lambda _: "a\x00b")
        with pytest.raises(ValueError, match="INPUT"):
            n.wire({"text": "ok"}, envelope=b.SMALL_ENVELOPE)
    assert not calls and len(b.report()["attempts"]) == 1


@pytest.mark.parametrize("params", [
    {"prompt": 8193, "thoughts": 1, "answer": 1},
    {"prompt": 8192, "thoughts": 500, "answer": 13},
    {"prompt": 8192, "thoughts": 0, "answer": 513},
    {"prompt": 8192, "thoughts": 513, "answer": 0},
    {"prompt": 100, "thoughts": 10, "answer": 5, "model": "gemini-other"},
    {"prompt": 100, "thoughts": 10, "answer": 5, "tier": "priority"},
])
def test_isolated_mock_small_meter_breach_stops_permanently(existing_e581, monkeypatch, params):
    _allow_isolated_mock_only(monkeypatch)
    tmp_path, _, _ = existing_e581
    monkeypatch.setattr(n, "_post", lambda *_: json.dumps(small_reply(**params)).encode())
    store = n.NeonAdapter(tmp_path / "breach.db")
    try:
        store.freeze(SMALL_ID, "n-breach", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "BREACH"
    finally:
        store.close()
    assert b.report()["stopped"] is True
    assert b.report()["used"] == 4_740_112 + b.SMALL_HOLD
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("another-id", "rh", "wh", envelope=b.SMALL_ENVELOPE)


def test_small_price_and_base_price_tamper_rejected(existing_e581, tmp_path):
    bad_small = tmp_path / "bad-small.json"
    spec = json.loads(b.SMALL_PRICE.read_text("utf8"))
    spec["reserve_micro_usd"] = 1_000
    bad_small.write_text(json.dumps(spec), "utf8")
    old_sp = b.SMALL_PRICE
    try:
        b.SMALL_PRICE = bad_small
        with pytest.raises(ValueError, match="SMALL_PRICE_UNVERIFIED"):
            b.reserve("x", "r", "w", envelope=b.SMALL_ENVELOPE)
    finally:
        b.SMALL_PRICE = old_sp
    assert len(b.report()["attempts"]) == 1


def test_isolated_mock_record_guard_and_one_micro_over(tmp_path, monkeypatch):
    _allow_isolated_mock_only(monkeypatch)
    monkeypatch.setattr(b, "LEDGER", tmp_path / "l.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "a.sqlite")
    b.activate_once(b.RUN, b.LIMIT - b.SMALL_HOLD, n.digest("exact"))
    b.reserve("s1", "r1", "w1", envelope=b.SMALL_ENVELOPE)
    with pytest.raises(ValueError, match="SMALL_LIMIT"):
        b.record("s1", "METERED", (8193, 1, 1, 8193 * 3 + 30))
    assert b.report()["used"] == b.LIMIT and b.report()["remaining"] == 0
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("s2", "r2", "w2", envelope=b.SMALL_ENVELOPE)

    monkeypatch.setattr(b, "LEDGER", tmp_path / "l2.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "a2.sqlite")
    b.activate_once(b.RUN, b.LIMIT - b.SMALL_HOLD + 1, n.digest("over"))
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("s1", "r1", "w1", envelope=b.SMALL_ENVELOPE)


def _small_race_worker(ledger_path, anchor_path, idx, barrier):
    b.LEDGER = ledger_path
    b.ANCHOR = anchor_path
    b.require_small_token_bound_proof = lambda _spec: None  # TEST-ONLY isolated mock
    barrier.wait(timeout=20)
    try:
        b.reserve(f"small-race-{idx}", f"rh-{idx}", f"wh-{idx}", envelope=b.SMALL_ENVELOPE)
    except (ValueError, sqlite3.IntegrityError):
        pass


def test_isolated_mock_concurrent_small_reservations_one_wins(tmp_path, monkeypatch):
    ledger = tmp_path / "race-l.sqlite"
    anchor = tmp_path / "race-a.sqlite"
    monkeypatch.setattr(b, "LEDGER", ledger)
    monkeypatch.setattr(b, "ANCHOR", anchor)
    b.activate_once(b.RUN, b.LIMIT - 100_000, n.digest("race"))
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    workers = [ctx.Process(target=_small_race_worker, args=(ledger, anchor, i, barrier)) for i in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
        assert w.exitcode == 0
    rep = b.report()
    assert len(rep["attempts"]) == 1 and rep["attempts"][0]["amount"] == b.SMALL_HOLD


def test_isolated_mock_crash_unknown_and_diag_failure(existing_e581, monkeypatch, capsys):
    _allow_isolated_mock_only(monkeypatch)
    tmp_path, _, _ = existing_e581
    calls = []

    def boom(*_):
        calls.append(1)
        raise TimeoutError(KEY)

    monkeypatch.setattr(n, "_post", boom)
    monkeypatch.setattr(n, "_write_diag", lambda *_: (_ for _ in ()).throw(PermissionError("diag-fail")))
    store = n.NeonAdapter(tmp_path / "diagfail.db")
    try:
        store.freeze(SMALL_ID, "n-diag", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "UNKNOWN"
        assert store.last_diag["phase"] == "FINAL" and store.last_diag["outcome"] == "UNKNOWN"
    finally:
        store.close()
    assert len(calls) == 1 and KEY not in str(capsys.readouterr())


@pytest.mark.parametrize("tamper", ["missing_ledger", "missing_anchor", "rollback_ledger", "corrupt_anchor"])
def test_authority_faults_block_dispatch(existing_e581, monkeypatch, tamper):
    _allow_isolated_mock_only(monkeypatch)
    tmp_path, ledger, anchor = existing_e581
    old_ledger = ledger.read_bytes()
    b.reserve(SMALL_ID, "r-prev", "w-prev", envelope=b.SMALL_ENVELOPE)
    if tamper == "missing_ledger":
        ledger.unlink()
    elif tamper == "missing_anchor":
        anchor.unlink()
    elif tamper == "rollback_ledger":
        ledger.write_bytes(old_ledger)
    elif tamper == "corrupt_anchor":
        anchor.write_bytes(b"corrupt")
    with pytest.raises((sqlite3.Error, ValueError, FileNotFoundError)):
        b.small_preflight_existing(10_000, old_identity=OLD_ID, new_identity="neon-synthetic-small-02")
    store = n.NeonAdapter(tmp_path / "fault.db")
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))
    try:
        store.freeze("neon-synthetic-small-02", "n-f", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, "neon-synthetic-small-02", **SMALL_AUTH) == "BLOCKED"
    finally:
        store.close()
    assert not calls


@pytest.mark.parametrize("bad_id", ["", "ab", "A-BAD", "bad id", "../bad", "neon-synthetic-01", "a" * 49])
def test_small_identity_validation_rejects_bad_names(bad_id):
    with pytest.raises(ValueError, match="SMALL_IDENTITY"):
        b.validate_small_identity(bad_id)
