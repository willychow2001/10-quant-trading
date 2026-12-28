"""Offline tests for Item 52 opt-in small-budget envelope and existing-authority gates."""
from decimal import Decimal
import json
import multiprocessing
import sqlite3
import sys

import pytest

from tenseat import neon as n, neon_budget as b
from tenseat.subscription import Adapter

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


def test_exact_decimal_and_integer_budget_derivation():
    spec = b.verify_small_price(b.SMALL_VERSION)
    assert spec["base_price_pin"] == b.PIN
    assert Decimal(spec["max_wire_bytes"]) * Decimal(spec["byte_to_token_factor"]) + Decimal(spec["special_overhead_tokens"]) == Decimal(8_192)
    assert Decimal(spec["max_input_tokens"]) == Decimal(b.SMALL_INPUT) == Decimal(8_192)
    assert Decimal(spec["max_output_tokens"]) == Decimal(b.SMALL_OUTPUT) == Decimal(512)
    assert Decimal(spec["max_total_tokens"]) == Decimal(b.SMALL_TOTAL) == Decimal(8_704)
    pre_buf = Decimal(8_192) * Decimal(3) + Decimal(512) * Decimal(15)
    assert pre_buf == Decimal(32_256) == Decimal(b.SMALL_PRE_BUFFER_MAX)
    reserve = (pre_buf * Decimal(2)) / Decimal(1)
    assert reserve == Decimal(64_512) == Decimal(b.SMALL_HOLD)
    assert b.SMALL_HOLD <= b.SMALL_TARGET_CEILING == 100_000
    assert 4_740_112 + b.SMALL_HOLD == 4_804_624
    assert b.LIMIT - 4_804_624 == 195_376
    assert spec["token_bound_status"] == "CONSERVATIVE_ENGINEERING_BOUND_NOT_VENDOR_PROOF"
    # Existing full-v1 constants remain untouched.
    assert b.HOLD == 4_730_112
    assert b.LIMIT == 5_000_000
    assert b.CONTEXT == 1_048_576
    assert b.OUTPUT == 512


def test_small_envelope_preserves_old_unknown_and_completes_blind_flow(existing_e581, monkeypatch):
    tmp_path, _, _ = existing_e581
    calls = []

    def post(data, key):
        calls.append(data)
        assert key == KEY
        assert len(data) <= b.SMALL_MAX_WIRE_BYTES
        assert all(0x20 <= byte <= 0x7e for byte in data)
        body = json.loads(data)
        assert set(body) == {"contents", "generationConfig"}
        assert body["generationConfig"] == {
            "candidateCount": 1,
            "maxOutputTokens": 512,
            "thinkingConfig": {"thinkingLevel": "LOW"},
            "responseMimeType": "application/json",
        }
        assert b.report()["used"] == 4_740_112 + b.SMALL_HOLD
        return json.dumps(small_reply(prompt=85, thoughts=25, answer=15)).encode()

    monkeypatch.setattr(n, "_post", post)
    info = b.small_preflight_existing(10_000, old_identity=OLD_ID, new_identity=SMALL_ID)
    assert info["used"] == 4_740_112 and info["remaining"] == 259_888 and info["small_hold"] == 64_512

    store = n.NeonAdapter(tmp_path / "small.db")
    try:
        bundles = store.freeze(SMALL_ID, "00000000-0000-0000-0000-000000000001",
                               n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert bundles["gemini"]["manifest"]["parameters"]["envelope"] == b.SMALL_ENVELOPE
        w = n.wire(bundles["gemini"], envelope=b.SMALL_ENVELOPE)
        assert len(w) <= b.SMALL_MAX_WIRE_BYTES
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
        assert diag["usage_state"] == "METERED" and diag["usage"]["promptTokenCount"] == 85
    finally:
        store.close()

    rep = b.report()
    assert len(calls) == 1
    assert rep["used"] == 4_804_624
    assert rep["remaining"] == 195_376
    assert not rep["stopped"]
    by_env = {a["envelope"]: a for a in rep["attempts"]}
    assert by_env["full-v1"]["amount"] == 4_730_112
    assert by_env["full-v1"]["usage_state"] == "UNKNOWN"
    assert by_env["full-v1"]["invoice_state"] is None
    assert by_env["small-v1"]["amount"] == 64_512
    assert by_env["small-v1"]["usage_state"] == "METERED"
    assert by_env["small-v1"]["gross"] == 85 * 3 + (25 + 15) * 15 == 855

    # Old UNKNOWN can NEVER be reconciled.
    with pytest.raises(ValueError):
        b.reconcile(OLD_ID, 0, 0, 0)

    # Small METERED reconciles within 2x buffer only.
    assert b.reconcile(SMALL_ID, 855, 55, 1710) == "VERIFIED"
    assert b.report()["used"] == 4_740_112 + 1710


def test_old_identity_and_envelope_confusion_blocked(existing_e581, monkeypatch):
    tmp_path, _, _ = existing_e581
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))

    # Original identity forbidden even on a brand new seat DB.
    s1 = n.NeonAdapter(tmp_path / "retry_old.db")
    try:
        s1.freeze(OLD_ID, "new-nonce", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(s1, OLD_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s1.close()

    # Full-v1 bundle cannot be dispatched with small-v1 opt-in.
    s2 = n.NeonAdapter(tmp_path / "mix1.db")
    try:
        s2.freeze(SMALL_ID, "n2", n.fixture(), n.manifests(b.DEFAULT_ENVELOPE), deadline=END)
        assert n.dispatch(s2, SMALL_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s2.close()

    # Small-v1 bundle cannot be dispatched without explicit small-v1 opt-in.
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
    tmp_path, _, _ = existing_e581
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))

    # Oversized wire via huge nonce > 2,048 bytes fails closed.
    s = n.NeonAdapter(tmp_path / "big_wire.db")
    try:
        s.freeze(SMALL_ID, "x" * 200, n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        with pytest.raises(ValueError, match="INPUT"):
            n.wire(s.bundles(SMALL_ID)["gemini"], envelope=b.SMALL_ENVELOPE)
        assert n.dispatch(s, SMALL_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s.close()

    # Non-ASCII byte rejected by small wire guard (canonical uses ensure_ascii=False).
    with pytest.raises(ValueError, match="INPUT"):
        n.wire({"text": "中文"}, envelope=b.SMALL_ENVELOPE)
    # Raw control byte in serialized output rejected by small wire guard.
    with monkeypatch.context() as m:
        m.setattr(n, "canonical", lambda _: "a\x00b")
        with pytest.raises(ValueError, match="INPUT"):
            n.wire({"text": "ok"}, envelope=b.SMALL_ENVELOPE)
    # Oversized custom packet rejected by dispatch reconstruction check.
    s_bad = n.NeonAdapter(tmp_path / "custom_pkt.db")
    try:
        bad_pkt = n.fixture()
        bad_pkt["spans"][0]["text"] = "Injected extra context"
        s_bad.freeze(SMALL_ID, "n-ok", bad_pkt, n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(s_bad, SMALL_ID, **SMALL_AUTH) == "BLOCKED_OR_UNKNOWN"
    finally:
        s_bad.close()

    assert not calls and len(b.report()["attempts"]) == 1


@pytest.mark.parametrize("params", [
    {"prompt": 8193, "thoughts": 1, "answer": 1},        # input bound +1
    {"prompt": 8192, "thoughts": 500, "answer": 13},     # output+thinking cap +1
    {"prompt": 8192, "thoughts": 0, "answer": 513},      # answer cap +1
    {"prompt": 8192, "thoughts": 513, "answer": 0},      # thoughts cap +1
    {"prompt": 100, "thoughts": 10, "answer": 5, "model": "gemini-other"},
    {"prompt": 100, "thoughts": 10, "answer": 5, "tier": "priority"},
])
def test_small_token_or_tier_breach_stops_permanently(existing_e581, monkeypatch, params):
    tmp_path, _, _ = existing_e581
    monkeypatch.setattr(n, "_post", lambda *_: json.dumps(small_reply(**params)).encode())
    store = n.NeonAdapter(tmp_path / "breach.db")
    try:
        store.freeze(SMALL_ID, "n-breach", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "BREACH"
        diag = n.read_diag(n.diag_path(store, SMALL_ID), expected_identity=SMALL_ID)
        assert diag["phase"] == "FINAL" and diag["outcome"] == "BREACH"
    finally:
        store.close()

    rep = b.report()
    assert rep["stopped"] is True
    assert rep["used"] == 4_740_112 + b.SMALL_HOLD
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("another-id", "rh", "wh", envelope=b.SMALL_ENVELOPE)
    with pytest.raises(ValueError):
        b.reconcile(SMALL_ID, 1, 0, 1)


def test_small_exact_boundary_usage_and_record_guard(existing_e581, monkeypatch):
    tmp_path, _, _ = existing_e581
    # Exact max allowed: 8192 input + (500 thoughts + 12 answer) = 8704 total, gross = 32256.
    monkeypatch.setattr(n, "_post", lambda *_: json.dumps(small_reply(8192, 500, 12)).encode())
    store = n.NeonAdapter(tmp_path / "exact.db")
    try:
        store.freeze(SMALL_ID, "n-exact", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "SEALED_AWAITING_INVOICE"
    finally:
        store.close()
    assert b.report()["attempts"][-1]["gross"] == 32_256
    # Over 2x buffer (64513 > 64512) triggers permanent BREACH.
    assert b.reconcile(SMALL_ID, 32_256, 0, 64_513) == "BREACH"
    assert b.report()["stopped"] is True

    # Direct record() guard rejects oversized METERED usage on small hold.
    b.LEDGER = tmp_path / "ledger2.sqlite"
    b.ANCHOR = tmp_path / "anchor2.sqlite"
    b.activate_once(b.RUN, 10_000, n.digest("a"))
    b.reserve("s1", "r1", "w1", envelope=b.SMALL_ENVELOPE)
    with pytest.raises(ValueError, match="SMALL_LIMIT"):
        b.record("s1", "METERED", (8193, 1, 1, 8193 * 3 + 30))


def test_small_price_and_base_price_tamper_rejected(existing_e581, tmp_path, monkeypatch):
    _, _, _ = existing_e581
    # Tampered small spec.
    bad_small = tmp_path / "bad-small.json"
    spec = json.loads(b.SMALL_PRICE.read_text("utf8"))
    spec["reserve_micro_usd"] = 1_000
    bad_small.write_text(json.dumps(spec), "utf8")
    with monkeypatch.context() as m:
        m.setattr(b, "SMALL_PRICE", bad_small)
        with pytest.raises(ValueError, match="SMALL_PRICE_UNVERIFIED"):
            b.reserve("x", "r", "w", envelope=b.SMALL_ENVELOPE)
    # Tampered base neon-v1.json.
    bad_base = tmp_path / "bad-base.json"
    bad_base.write_text('{"input_micro_usd":999}', "utf8")
    with monkeypatch.context() as m:
        m.setattr(b, "PRICE", bad_base)
        with pytest.raises(ValueError, match="PRICE_UNVERIFIED"):
            b.verify_small_price(b.SMALL_VERSION)
    # Duplicate key in small spec.
    dup = tmp_path / "dup.json"
    raw = b.SMALL_PRICE.read_text("utf8").replace('"input_micro_usd": 3,', '"input_micro_usd": 99, "input_micro_usd": 3,')
    dup.write_text(raw, "utf8")
    with monkeypatch.context() as m:
        m.setattr(b, "SMALL_PRICE", dup)
        with pytest.raises(ValueError, match="DUPLICATE"):
            b.verify_small_price(b.SMALL_VERSION)
    assert len(b.report()["attempts"]) == 1


def test_cumulative_overspend_one_micro_over(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "LEDGER", tmp_path / "l.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "a.sqlite")
    b.activate_once(b.RUN, b.LIMIT - b.SMALL_HOLD, n.digest("exact"))
    b.reserve("s1", "r1", "w1", envelope=b.SMALL_ENVELOPE)
    assert b.report()["used"] == b.LIMIT and b.report()["remaining"] == 0
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("s2", "r2", "w2", envelope=b.SMALL_ENVELOPE)

    monkeypatch.setattr(b, "LEDGER", tmp_path / "l2.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "a2.sqlite")
    b.activate_once(b.RUN, b.LIMIT - b.SMALL_HOLD + 1, n.digest("over"))
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("s1", "r1", "w1", envelope=b.SMALL_ENVELOPE)
    assert b.report()["attempts"] == []


def _small_race_worker(ledger_path, anchor_path, idx, barrier):
    b.LEDGER = ledger_path
    b.ANCHOR = anchor_path
    barrier.wait(timeout=20)
    try:
        b.reserve(f"small-race-{idx}", f"rh-{idx}", f"wh-{idx}", envelope=b.SMALL_ENVELOPE)
    except (ValueError, sqlite3.IntegrityError):
        pass


def test_concurrent_small_reservations_one_wins(tmp_path, monkeypatch):
    ledger = tmp_path / "race-l.sqlite"
    anchor = tmp_path / "race-a.sqlite"
    monkeypatch.setattr(b, "LEDGER", ledger)
    monkeypatch.setattr(b, "ANCHOR", anchor)
    # Only enough remaining for EXACTLY ONE small hold (100,000 < 2 * 64,512 = 129,024).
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
    assert len(rep["attempts"]) == 1
    assert rep["attempts"][0]["amount"] == b.SMALL_HOLD
    assert rep["used"] == b.LIMIT - 100_000 + b.SMALL_HOLD


def _same_id_race_worker(ledger_path, anchor_path, barrier):
    b.LEDGER = ledger_path
    b.ANCHOR = anchor_path
    barrier.wait(timeout=20)
    try:
        b.reserve("same-small-id", "same-rh", "same-wh", envelope=b.SMALL_ENVELOPE)
    except (ValueError, sqlite3.IntegrityError):
        pass


def test_concurrent_same_identity_idempotency(tmp_path, monkeypatch):
    ledger = tmp_path / "id-l.sqlite"
    anchor = tmp_path / "id-a.sqlite"
    monkeypatch.setattr(b, "LEDGER", ledger)
    monkeypatch.setattr(b, "ANCHOR", anchor)
    b.activate_once(b.RUN, 10_000, n.digest("idrace"))
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    workers = [ctx.Process(target=_same_id_race_worker, args=(ledger, anchor, barrier)) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
        assert w.exitcode == 0
    assert len(b.report()["attempts"]) == 1


def test_crash_unknown_and_diag_failure_isolated(existing_e581, monkeypatch, capsys):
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
        assert store.last_diag["phase"] == "FINAL"
        assert store.last_diag["outcome"] == "UNKNOWN"
        assert store.last_diag["error"] == "TIMEOUT"
        assert store.report(SMALL_ID)["seats"]["gemini"]["status"] == "SEALED_NOT_REVEALED"
        # Retry blocked persistently.
        assert n.dispatch(store, SMALL_ID, **SMALL_AUTH) == "ALREADY_STARTED_OR_EXPIRED"
    finally:
        store.close()
    assert len(calls) == 1
    assert b.report()["used"] == 4_740_112 + b.SMALL_HOLD
    assert KEY not in str(capsys.readouterr())

    # Restarted new DB with same identity blocked by persistent ledger PK.
    restarted = n.NeonAdapter(tmp_path / "restarted.db")
    try:
        restarted.freeze(SMALL_ID, "n-restart", n.fixture(), n.manifests(b.SMALL_ENVELOPE), deadline=END)
        assert n.dispatch(restarted, SMALL_ID, **SMALL_AUTH) == "BLOCKED"
        assert restarted.report(SMALL_ID)["seats"]["gemini"]["status"] == "SEALED_NOT_REVEALED"
    finally:
        restarted.close()
    assert len(calls) == 1


@pytest.mark.parametrize("tamper", ["missing_ledger", "missing_anchor", "rollback_ledger", "corrupt_anchor"])
def test_authority_faults_block_small_preflight_and_dispatch(existing_e581, monkeypatch, tamper):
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


def test_small_balance_flags_tampered_metered_usage(tmp_path, monkeypatch):
    ledger = tmp_path / "t-l.sqlite"
    anchor = tmp_path / "t-a.sqlite"
    monkeypatch.setattr(b, "LEDGER", ledger)
    monkeypatch.setattr(b, "ANCHOR", anchor)
    b.activate_once(b.RUN, 10_000, n.digest("tamper"))
    b.reserve(SMALL_ID, "rh-t", "wh-t", envelope=b.SMALL_ENVELOPE)
    # Bypass record() guard directly via raw SQLite inside a valid anchored transaction.
    with b.transaction() as db:
        db.execute("INSERT INTO results VALUES(?,?,?,?,?,?)",
                   (n.digest(SMALL_ID), "METERED", 8193, 1, 1, 8193 * 3 + 30))
    rep = b.report()
    assert rep["stopped"] is True
    with pytest.raises(ValueError, match="BLOCKED"):
        b.reserve("other-small-01", "rh-2", "wh-2", envelope=b.SMALL_ENVELOPE)


def test_small_cli_prepare_send_and_diag(existing_e581, monkeypatch):
    tmp_path, _, _ = existing_e581
    db_path = tmp_path / "cli-small.db"
    monkeypatch.setattr(n, "_post", lambda *_: json.dumps(small_reply(80, 20, 10)).encode())

    monkeypatch.setattr(sys, "argv", [
        "neon", "prepare", "--db", str(db_path), "--identity", SMALL_ID,
        "--nonce", "00000000-0000-0000-0000-000000000009", "--deadline", END,
        "--envelope", b.SMALL_ENVELOPE,
    ])
    bundles = n.main()
    assert bundles["gemini"]["manifest"]["parameters"]["envelope"] == b.SMALL_ENVELOPE

    # Missing --verified-small-price fails closed with zero new reserve.
    monkeypatch.setattr(sys, "argv", [
        "neon", "send", "--db", str(db_path), "--identity", SMALL_ID,
        "--enable-neon-api", "--verified-price", b.VERSION, "--verified-cash-bound",
        "--envelope", b.SMALL_ENVELOPE,
    ])
    assert n.main() == "BLOCKED_OR_UNKNOWN"
    assert len(b.report()["attempts"]) == 1

    monkeypatch.setattr(sys, "argv", [
        "neon", "send", "--db", str(db_path), "--identity", SMALL_ID,
        "--enable-neon-api", "--verified-price", b.VERSION, "--verified-cash-bound",
        "--envelope", b.SMALL_ENVELOPE, "--verified-small-price", b.SMALL_VERSION,
    ])
    assert n.main() == "SEALED_AWAITING_INVOICE"

    monkeypatch.setattr(sys, "argv", [
        "neon", "diag", "--db", str(db_path), "--identity", SMALL_ID,
    ])
    diag = n.main()
    assert diag["phase"] == "FINAL" and diag["outcome"] == "SEALED_AWAITING_INVOICE"
    assert diag["usage_state"] == "METERED" and diag["usage"]["promptTokenCount"] == 80
    assert b.report()["used"] == 4_804_624
    assert b.report()["remaining"] == 195_376

