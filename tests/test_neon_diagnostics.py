"""Offline tests for bounded, secret-free, durable Gate D Neon diagnostics."""
import http.client
import io
import json
import os
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tenseat import neon as n, neon_budget as b

KEY = "AQ.canary_period-key_1234567890"
CANARY = "SECRET_CANARY_9876543210"
END = "2099-01-01T00:00:00Z"
AUTH = dict(enabled=True, verified_price=b.VERSION, cash_bound=True)


def ok_body(**overrides):
    data = {
        "modelVersion": b.MODEL,
        "usageMetadata": {
            "promptTokenCount": 500,
            "thoughtsTokenCount": 25,
            "candidatesTokenCount": 50,
            "totalTokenCount": 575,
        },
        "candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": json.dumps({"status": "COMPLETE", "claims": []})}]},
        }],
    }
    data.update(overrides)
    return data


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "LEDGER", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "anchor.sqlite")
    b.activate_once(b.RUN, 10000, n.digest("offline-diag-test"))
    b.setup(10000)
    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={"GEMINI_API_KEY": KEY},
        open=os.open,
        fdopen=os.fdopen,
        fsync=os.fsync,
        replace=os.replace,
        O_WRONLY=os.O_WRONLY,
        O_CREAT=os.O_CREAT,
        O_EXCL=os.O_EXCL,
    ))
    store = n.NeonAdapter(tmp_path / "seat.db")
    store.freeze("id", "nonce", n.fixture(), n.manifests(), deadline=END)
    yield store, tmp_path
    store.close()


def mount_socket(monkeypatch, wire, *, connect_exc=None, send_exc=None, read_exc=None):
    sent = []

    class FakeSocket:
        def sendall(self, chunk):
            if send_exc is not None:
                raise send_exc
            sent.append(chunk)

        def makefile(self, *_):
            if read_exc is not None:
                raise read_exc
            return io.BytesIO(wire)

        def close(self):
            pass

    def fake_connect(conn):
        if connect_exc is not None:
            raise connect_exc
        conn.sock = FakeSocket()

    ctx = SimpleNamespace(load_default_certs=lambda: None, verify_mode=2, check_hostname=True)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", fake_connect)
    monkeypatch.setattr(n, "ssl", SimpleNamespace(PROTOCOL_TLS_CLIENT=1, SSLContext=lambda *_: ctx))
    return sent


def http_wire(body_bytes, status_line=b"HTTP/1.1 200 OK\r\n", extra_headers=b""):
    return status_line + extra_headers + (b"Content-Length: %d\r\n\r\n" % len(body_bytes)) + body_bytes


def assert_clean_diag(diag_file, *, secrets=(KEY, CANARY)):
    raw = diag_file.read_bytes()
    assert len(raw) <= n.MAX_DIAG_BYTES
    text = raw.decode("utf-8")
    for secret in secrets:
        assert secret not in text
    for ctrl in ("\r", "\n", "\x00", "\x1b"):
        assert ctrl not in text
    obj = json.loads(text)
    assert obj["schema"] == n.DIAG_SCHEMA
    assert obj["phase"] == "FINAL"
    assert obj["identity_hash"] == n.digest("id")
    assert obj["elapsed_ms"] >= 0
    return obj


def assert_held_unknown():
    rep = b.report()
    assert rep["used"] == 10000 + b.HOLD
    assert rep["attempts"][0]["usage_state"] == "UNKNOWN"
    assert rep["attempts"][0]["actual_cash"] is None
    assert not rep["stopped"]


@pytest.mark.parametrize("stage,exc,expected_transport,expected_error", [
    ("CONNECT", TimeoutError(CANARY), "NOT_SENT", "TIMEOUT"),
    ("CONNECT", ssl.SSLError(CANARY), "NOT_SENT", "TLS_ERROR"),
    ("CONNECT", OSError(CANARY), "NOT_SENT", "CONNECTION_ERROR"),
    ("REQUEST", ConnectionResetError(CANARY), "UNKNOWN_0_OR_1", "CONNECTION_ERROR"),
    ("STATUS", TimeoutError(CANARY), "UNKNOWN_0_OR_1", "TIMEOUT"),
])
def test_network_tls_timeout_uncertainty(env, monkeypatch, stage, exc, expected_transport, expected_error):
    store, _ = env
    kwargs = {
        "connect_exc": exc if stage == "CONNECT" else None,
        "send_exc": exc if stage == "REQUEST" else None,
        "read_exc": exc if stage == "STATUS" else None,
    }
    sent = mount_socket(monkeypatch, b"", **kwargs)
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == stage
    assert diag["transport"] == expected_transport
    assert diag["error"] == expected_error
    assert diag["http_status"] is None
    assert diag["outcome"] == "UNKNOWN"
    assert diag["usage_state"] == "UNKNOWN"
    if stage == "STATUS":
        assert b"".join(sent).count(b"POST /") == 1
    else:
        assert sent == []
    assert_held_unknown()


def test_eof_before_status_is_uncertain(env, monkeypatch):
    store, _ = env
    sent = mount_socket(monkeypatch, b"")
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "STATUS"
    assert diag["transport"] == "UNKNOWN_0_OR_1"
    assert diag["http_status"] is None
    assert diag["error"] == "EOF_BEFORE_STATUS"
    assert b"".join(sent).count(b"POST /") == 1
    assert_held_unknown()


def test_monkeypatched_two_arg_post_timeout(env, monkeypatch):
    store, _ = env

    def two_arg_post(data, key):
        raise TimeoutError(f"boom {key} {CANARY}")

    monkeypatch.setattr(n, "_post", two_arg_post)
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "POST"
    assert diag["transport"] == "UNKNOWN_0_OR_1"
    assert diag["error"] == "TIMEOUT"
    assert_held_unknown()


def test_deadline_expired_after_reserve_not_sent(env, monkeypatch):
    store, _ = env
    ticks = iter([
        "2026-01-01T00:00:00+00:00",
        "2026-01-01T00:00:00+00:00",
        "2026-01-01T00:00:00+00:00",
        "2026-01-01T00:00:00+00:00",
        "2099-02-01T00:00:00+00:00",
        "2099-02-01T00:00:01+00:00",
        "2099-02-01T00:00:01+00:00",
    ])
    monkeypatch.setattr(n, "now", lambda: next(ticks))
    sent = mount_socket(monkeypatch, http_wire(json.dumps(ok_body()).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "DEADLINE"
    assert diag["transport"] == "NOT_SENT"
    assert diag["error"] == "EXPIRED"
    assert sent == []
    assert_held_unknown()


@pytest.mark.parametrize("code", [400, 401, 403, 429, 500, 503])
def test_http_error_status_recorded_without_reason_phrase(env, monkeypatch, code):
    store, _ = env
    status = f"HTTP/1.1 {code} Err {CANARY} {KEY}\r\n".encode("ascii")
    sent = mount_socket(monkeypatch, http_wire(b'{"error":"secret"}', status_line=status))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "STATUS"
    assert diag["transport"] == "RESPONSE_RECEIVED"
    assert diag["http_version"] == "HTTP/1.1"
    assert diag["http_status"] == code
    assert diag["error"] == "HTTP_STATUS_ERROR"
    assert b"".join(sent).count(b"POST /") == 1
    assert_held_unknown()


@pytest.mark.parametrize("status,exp_ver,exp_code", [
    (b"HTTP/1.0 200 OK\r\n", "HTTP/1.0", 200),
    (b"HTTP/1.1 +200 OK\r\n", None, None),
    (b"HTTP/1.1 200 " + (CANARY.encode() * 400) + b"\r\n", None, None),
])
def test_invalid_http_status_line(env, monkeypatch, status, exp_ver, exp_code):
    store, _ = env
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body()).encode(), status_line=status))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "STATUS"
    assert diag["transport"] == "RESPONSE_RECEIVED"
    assert diag["http_version"] == exp_ver
    assert diag["http_status"] == exp_code
    assert diag["error"] == "HTTP_STATUS_INVALID"
    assert_held_unknown()


def test_http_framing_failures(env, monkeypatch):
    store, _ = env
    extra = f"Content-Encoding: gzip-{CANARY}\r\n".encode("ascii")
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body()).encode(), extra_headers=extra))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "BODY"
    assert diag["transport"] == "RESPONSE_RECEIVED"
    assert diag["http_status"] == 200
    assert diag["content_encoding_present"] is True
    assert diag["framing_code"] == "CONTENT_ENCODING"
    assert diag["error"] == "HTTP_FRAMING"
    assert_held_unknown()


def test_outer_parse_failure(env, monkeypatch):
    store, _ = env
    mount_socket(monkeypatch, http_wire(f"{{bad {CANARY}".encode("utf-8")))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "PARSE"
    assert diag["error"] == "JSON_PARSE"
    assert diag["transport"] == "RESPONSE_RECEIVED"
    assert_held_unknown()


def test_inner_output_parse_failure(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["content"]["parts"][0]["text"] = f"```json\n{CANARY}"
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode("utf-8")))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "OUTPUT"
    assert diag["error"] == "OUTPUT_PARSE"
    assert diag["finish_reason"] == "STOP"
    assert diag["usage"] == {"promptTokenCount": 500, "thoughtsTokenCount": 25, "candidatesTokenCount": 50, "totalTokenCount": 575}
    assert_held_unknown()


def test_max_tokens_finish_reason(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["finishReason"] = "MAX_TOKENS"
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "OUTPUT"
    assert diag["error"] == "FINISH_REASON"
    assert diag["finish_reason"] == "MAX_TOKENS"
    assert diag["usage"]["candidatesTokenCount"] == 50
    assert_held_unknown()


def test_unsafe_finish_reason_canary(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["finishReason"] = f"EVIL\r\n\x00\x1b[31m{CANARY}"
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["finish_reason"] == "UNRECOGNIZED"
    assert diag["error"] == "FINISH_REASON"
    assert_held_unknown()


def test_usage_missing_thoughts(env, monkeypatch):
    store, _ = env
    body = ok_body()
    del body["usageMetadata"]["thoughtsTokenCount"]
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "METER"
    assert diag["error"] == "USAGE_MISSING"
    assert diag["missing_field"] == "thoughtsTokenCount"
    assert diag["usage"] == {"promptTokenCount": 500, "candidatesTokenCount": 50, "totalTokenCount": 575}
    assert_held_unknown()


def test_usage_extra_canary_field(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["usageMetadata"][f"extra_{CANARY}"] = CANARY
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["error"] == "USAGE_UNSUPPORTED"
    assert diag["extra_usage_field_count"] == 1
    assert_held_unknown()


def test_usage_bool_count_excluded(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["usageMetadata"][f"extra_{CANARY}"] = CANARY
    body["usageMetadata"]["cachedContentTokenCount"] = False
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["error"] == "USAGE_INVALID"
    assert diag["extra_usage_field_count"] == 1
    assert "cachedContentTokenCount" not in diag["usage"]
    assert_held_unknown()


def test_model_and_tier_breach_without_canary(env, monkeypatch):
    store, _ = env
    body = ok_body(modelVersion=f"evil-{CANARY}")
    body["usageMetadata"]["serviceTier"] = f"tier-{CANARY}"
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "BREACH"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["outcome"] == "BREACH"
    assert diag["usage_state"] == "BREACH"
    assert diag["error"] == "MODEL_OR_TIER_BREACH"
    assert diag["model_match"] is False
    assert diag["service_tier_ok"] is False
    assert b.report()["stopped"] is True


def test_multipart_with_thought_part(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["content"]["parts"].insert(0, {"thought": True, "text": f"think {CANARY}"})
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "OUTPUT"
    assert diag["error"] == "PARTS_INVALID"
    assert diag["part_count"] == 2
    assert diag["has_thought_part"] is True
    assert_held_unknown()


def test_mixed_part_canary_field(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["content"]["parts"][0][f"evil_{CANARY}"] = CANARY
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["error"] == "PART_INVALID"
    assert diag["unknown_part_field_count"] == 1
    assert_held_unknown()


def test_echoed_key_in_output_never_logged(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"echo": KEY})
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["error"] == "OUTPUT_INVALID"
    assert_held_unknown()


def test_crash_recovery_preserves_in_progress_diag(env, monkeypatch):
    store, _ = env

    def crash(*_):
        raise KeyboardInterrupt()

    monkeypatch.setattr(n, "_post", crash)
    with pytest.raises(KeyboardInterrupt):
        n.dispatch(store, "id", **AUTH)
    p = n.diag_path(store, "id")
    diag = n.read_diag(p)
    assert diag is not None
    assert diag["phase"] == "IN_PROGRESS"
    assert diag["transport"] == "UNKNOWN_0_OR_1"
    store.recover("id", n.now())
    gpt = store.bundles("id")["gpt"]
    revealed = store.import_record("id", "gpt", {"nonce": "nonce", "request_hash": n.digest(gpt),
                                                 "output": {"status": "COMPLETE", "claims": []}}, n.now())
    assert revealed["seats"]["gemini"]["status"] == "UNKNOWN"
    assert b.report()["used"] == 10000 + b.HOLD
    assert n.read_diag(p)["phase"] == "IN_PROGRESS"


def test_diag_dir_failure_never_masks_unknown(env, monkeypatch, tmp_path):
    store, _ = env
    bad_dir = tmp_path / "diag_is_dir"
    bad_dir.mkdir()
    mount_socket(monkeypatch, http_wire(b"", status_line=b"HTTP/1.1 503 Unavailable\r\n"))
    assert n.dispatch(store, "id", diag_path=bad_dir, **AUTH) == "UNKNOWN"
    assert_held_unknown()
    assert store.last_diag["http_status"] == 503
    assert store.last_diag["error"] == "HTTP_STATUS_ERROR"


def test_diag_replace_failure_cleans_temp_and_keeps_hold(env, monkeypatch, tmp_path):
    store, _ = env

    def fail_replace(*_):
        raise OSError(f"disk full {CANARY}")

    monkeypatch.setattr(n.os, "replace", fail_replace)
    mount_socket(monkeypatch, http_wire(b"", status_line=b"HTTP/1.1 429 Too Many\r\n"))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    assert_held_unknown()
    assert store.last_diag["http_status"] == 429
    assert store.last_diag["error"] == "HTTP_STATUS_ERROR"
    assert not list(tmp_path.glob(".*.tmp"))


def test_write_once_final_and_cli_diag_and_happy_path(env, monkeypatch):
    store, tmp_path = env
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body()).encode()))
    assert n.dispatch(store, "id", **AUTH) == "SEALED_AWAITING_INVOICE"
    p = n.diag_path(store, "id")
    original = p.read_bytes()
    diag = assert_clean_diag(p)
    assert diag["outcome"] == "SEALED_AWAITING_INVOICE"
    assert diag["usage_state"] == "METERED"
    assert diag["stage"] == "COMPLETE"
    assert diag["error"] == "NONE"
    assert diag["transport"] == "RESPONSE_RECEIVED"
    assert diag["http_status"] == 200
    assert diag["finish_reason"] == "STOP"

    mutated = dict(diag, error="INTERNAL_ERROR")
    assert n._write_diag(p, mutated) is False
    assert p.read_bytes() == original

    monkeypatch.setattr(sys, "argv", ["neon", "diag", "--db", str(tmp_path / "seat.db"), "--identity", "id"])
    assert n.main() == diag
    monkeypatch.setattr(sys, "argv", ["neon", "diag", "--db", str(tmp_path / "missing.db"), "--identity", "id"])
    assert n.main() is None


def test_safe_diag_bounds_oversized_payload(monkeypatch):
    huge = {
        "schema": n.DIAG_SCHEMA,
        "phase": "FINAL",
        "outcome": "UNKNOWN",
        "stage": "OUTPUT",
        "error": "OUTPUT_INVALID",
        "transport": "RESPONSE_RECEIVED",
        "http_status": 200,
        "usage_state": "UNKNOWN",
        "attempt_utc": f"ATT_{CANARY}" + ("x" * 600),
        "recorded_utc": f"REC_{CANARY}\r\n\x00\x1b[31m" + ("y" * 600),
        "finish_reason": CANARY,
        "identity_hash": n.digest("id"),
        "extra_evil": CANARY,
    }
    safe = n._safe_diag(huge)
    encoded = n.canonical(safe).encode("utf-8")
    assert len(encoded) <= n.MAX_DIAG_BYTES
    assert CANARY.encode("utf-8") not in encoded
    assert "attempt_utc" not in safe
    assert "recorded_utc" not in safe
    assert safe["identity_hash"] == n.digest("id")
    assert safe.get("truncated") is None

    # Force truncated fallback and verify identity_hash is always retained.
    monkeypatch.setattr(n, "MAX_DIAG_BYTES", 350)
    rec = dict(
        huge,
        request_hash=n.digest("req"),
        wire_hash=n.digest("wire"),
        attempt_utc="2026-12-28T07:50:20.123456+00:00",
        recorded_utc="2026-12-28T07:50:35.123456+00:00",
    )
    trunc = n._safe_diag(rec)
    assert trunc.get("truncated") is True
    assert trunc["identity_hash"] == n.digest("id")
    assert trunc["recorded_utc"] == "2026-12-28T07:50:35.123456+00:00"
    assert len(n.canonical(trunc).encode("utf-8")) <= 350


def _diag_record(identity="id", phase="FINAL", **overrides):
    rec = {
        "schema": n.DIAG_SCHEMA,
        "phase": phase,
        "outcome": None if phase == "IN_PROGRESS" else "UNKNOWN",
        "identity_hash": n.digest(identity),
        "stage": "DEADLINE" if phase == "IN_PROGRESS" else "STATUS",
        "error": "NONE" if phase == "IN_PROGRESS" else "HTTP_STATUS_ERROR",
        "transport": "UNKNOWN_0_OR_1" if phase == "IN_PROGRESS" else "RESPONSE_RECEIVED",
        "http_version": None if phase == "IN_PROGRESS" else "HTTP/1.1",
        "http_status": None if phase == "IN_PROGRESS" else 503,
        "usage_state": None if phase == "IN_PROGRESS" else "UNKNOWN",
        "recorded_utc": "2026-12-28T07:50:20+00:00",
    }
    rec.update(overrides)
    return rec


def test_p1_1_concurrent_threads_final_and_in_progress(tmp_path):
    p = tmp_path / "seat.db.neon-diag-0123456789abcdef.json"
    start = threading.Event()
    results = {}

    def worker(name, rec):
        start.wait(timeout=5)
        results[name] = n._write_diag(p, rec)

    threads = [
        threading.Thread(target=worker, args=("f1", _diag_record(http_status=503))),
        threading.Thread(target=worker, args=("f2", _diag_record(http_status=429))),
        threading.Thread(target=worker, args=("f3", _diag_record(http_status=500))),
        threading.Thread(target=worker, args=("ip", _diag_record(phase="IN_PROGRESS"))),
    ]
    for t in threads:
        t.start()
    start.set()
    for t in threads:
        t.join(10)

    final_wins = sum(1 for k in ("f1", "f2", "f3") if results[k] is True)
    assert final_wins == 1
    disk = n.read_diag(p, expected_identity="id")
    assert disk is not None
    assert disk["phase"] == "FINAL"
    assert disk["http_status"] in (503, 429, 500)
    # Late IN_PROGRESS write must never regress committed FINAL.
    assert n._write_diag(p, _diag_record(phase="IN_PROGRESS")) is False
    assert n.read_diag(p, expected_identity="id") == disk
    assert not list(tmp_path.glob(".*.tmp"))
    assert not list(tmp_path.glob(".*.lock"))


def test_p1_1_cross_process_final_write_once(tmp_path):
    p = tmp_path / "seat.db.neon-diag-fedcba9876543210.json"
    go_file = tmp_path / "go"
    worker_code = (
        "import json, sys, time; from pathlib import Path; from tenseat import neon as n; "
        "p, go, idx = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]); "
        "rec = {'schema': n.DIAG_SCHEMA, 'phase': 'FINAL', 'outcome': 'UNKNOWN', "
        "'identity_hash': n.digest('id'), 'stage': 'STATUS', 'error': 'HTTP_STATUS_ERROR', "
        "'transport': 'RESPONSE_RECEIVED', 'http_version': 'HTTP/1.1', 'http_status': 500 + idx, "
        "'usage_state': 'UNKNOWN'}; "
        "deadline = time.monotonic() + 10; "
        "\nwhile not go.exists() and time.monotonic() < deadline: time.sleep(0.002)\n"
        "print(json.dumps(n._write_diag(p, rec)))"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-B", "-c", worker_code, str(p), str(go_file), str(i)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for i in range(4)
    ]
    time.sleep(0.25)
    go_file.write_text("go", encoding="utf-8")
    outs = []
    for proc in procs:
        out, err = proc.communicate(timeout=15)
        assert proc.returncode == 0, err
        outs.append(json.loads(out.strip()))
    assert outs.count(True) == 1
    assert outs.count(False) == 3
    disk = n.read_diag(p, expected_identity="id")
    assert disk is not None
    assert disk["phase"] == "FINAL"
    assert disk["http_status"] in (500, 501, 502, 503)
    assert not list(tmp_path.glob(".*.tmp"))
    assert not list(tmp_path.glob(".*.lock"))


def test_p1_1_transient_read_error_corrupt_and_wrong_id_never_clobbered(tmp_path, monkeypatch):
    p_final = tmp_path / "final.json"
    assert n._write_diag(p_final, _diag_record(http_status=429)) is True
    original_final = p_final.read_bytes()

    real_open = os.open

    def flaky_open(path, flags, *args):
        if Path(path) == p_final and not (flags & os.O_CREAT):
            raise PermissionError("transient sharing violation")
        return real_open(path, flags, *args)

    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={}, open=flaky_open, fdopen=os.fdopen, fsync=os.fsync,
        replace=os.replace, O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
    ))
    assert n._write_diag(p_final, _diag_record(error="INTERNAL_ERROR", http_status=None)) is False
    assert p_final.read_bytes() == original_final

    # Pre-existing corrupt or user file must never be silently overwritten.
    p_corrupt = tmp_path / "corrupt.json"
    p_corrupt.write_bytes(b"CORRUPT_OR_USER_FILE_DATA")
    assert n._write_diag(p_corrupt, _diag_record(http_status=503)) is False
    assert p_corrupt.read_bytes() == b"CORRUPT_OR_USER_FILE_DATA"

    # Existing IN_PROGRESS belonging to a different identity must not be clobbered.
    p_other = tmp_path / "other_ip.json"
    other_ip = _diag_record(identity="other-id", phase="IN_PROGRESS")
    assert n._write_diag(p_other, other_ip) is True
    other_bytes = p_other.read_bytes()
    assert n._write_diag(p_other, _diag_record(identity="id", phase="FINAL")) is False
    assert p_other.read_bytes() == other_bytes


def test_p1_1_stale_lock_recovered_and_fresh_lock_blocks(tmp_path, monkeypatch):
    # Abandoned lock file (no live OS lock holder) is recovered safely via kernel lock.
    p = tmp_path / "diag.json"
    lock = p.with_name(f".{p.name}.lock")
    lock.write_text("", encoding="utf-8")
    old = time.time() - 60
    os.utime(lock, (old, old))
    assert n._write_diag(p, _diag_record(http_status=503)) is True
    assert not lock.exists()
    assert n.read_diag(p, expected_identity="id")["http_status"] == 503

    # Actively held OS kernel lock blocks concurrent writer without deleting holder's lock.
    p2 = tmp_path / "diag2.json"
    lock2 = p2.with_name(f".{p2.name}.lock")
    holder_fd = os.open(str(lock2), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    assert n._try_lock_fd(holder_fd) == "OK"
    try:
        monkeypatch.setattr(n, "_LOCK_TIMEOUT_SEC", 0.05)
        assert n._write_diag(p2, _diag_record(http_status=503)) is False
        assert lock2.exists()
        assert not p2.exists()
    finally:
        n._unlock_fd(holder_fd)
        os.close(holder_fd)
    lock2.unlink()


def test_p3_a_crash_recovery_after_hard_kill(tmp_path):
    p = tmp_path / "seat.db.neon-diag-crash.json"
    lock = p.with_name(f".{p.name}.lock")
    ready = tmp_path / "ready"
    holder_code = (
        "import os, sys, time; from pathlib import Path; from tenseat import neon as n; "
        "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); "
        "assert n._try_lock_fd(fd) == 'OK'; "
        "Path(sys.argv[2]).write_text('held', encoding='utf-8'); "
        "time.sleep(30)"
    )
    proc = subprocess.Popen([sys.executable, "-B", "-c", holder_code, str(lock), str(ready)])
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists()
        # While child holds the lock, writer must fail closed.
        orig_timeout = n._LOCK_TIMEOUT_SEC
        n._LOCK_TIMEOUT_SEC = 0.1
        try:
            assert n._write_diag(p, _diag_record(http_status=503)) is False
            assert lock.exists()
            assert not p.exists()
        finally:
            n._LOCK_TIMEOUT_SEC = orig_timeout
    finally:
        proc.kill()
        proc.wait(timeout=5)
    # After hard crash, OS releases kernel lock immediately; recovery succeeds without age wait.
    assert lock.exists()
    assert n._write_diag(p, _diag_record(http_status=503)) is True
    assert not lock.exists()
    assert n.read_diag(p, expected_identity="id")["http_status"] == 503


def test_p3_a_concurrent_stale_lock_recovery_never_overwrites_final(tmp_path, monkeypatch):
    p = tmp_path / "seat.db.neon-diag-stale.json"
    lock = p.with_name(f".{p.name}.lock")
    lock.write_text("", encoding="utf-8")
    old = time.time() - 60
    os.utime(lock, (old, old))

    # Track unlink calls during acquisition: stale recovery must NEVER unlink before winning lock.
    unlink_calls = []
    real_unlink = os.unlink

    def spy_unlink(path):
        unlink_calls.append(Path(path))
        return real_unlink(path)

    start = threading.Event()
    outcomes = {}

    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={}, open=os.open, fdopen=os.fdopen, fsync=os.fsync, replace=os.replace,
        lstat=os.lstat, fstat=os.fstat, unlink=spy_unlink, close=os.close,
        O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
        O_RDONLY=os.O_RDONLY, O_BINARY=getattr(os, "O_BINARY", 0),
    ))

    def run_writer(name, status):
        start.wait(timeout=5)
        outcomes[name] = n._write_diag(p, _diag_record(http_status=status))

    t1 = threading.Thread(target=run_writer, args=("t1", 503))
    t2 = threading.Thread(target=run_writer, args=("t2", 429))
    t3 = threading.Thread(target=run_writer, args=("t3", 500))
    for t in (t1, t2, t3):
        t.start()
    start.set()
    for t in (t1, t2, t3):
        t.join(10)

    assert list(outcomes.values()).count(True) == 1
    assert list(outcomes.values()).count(False) == 2
    disk = n.read_diag(p, expected_identity="id")
    assert disk["phase"] == "FINAL"
    assert disk["http_status"] in (503, 429, 500)
    assert not list(tmp_path.glob(".*.tmp"))
    assert not list(tmp_path.glob(".*.lock"))

    # Also test 4 independent subprocesses racing on an aged abandoned lock file.
    p_mp = tmp_path / "seat.db.neon-diag-stale-mp.json"
    lock_mp = p_mp.with_name(f".{p_mp.name}.lock")
    lock_mp.write_text("", encoding="utf-8")
    os.utime(lock_mp, (old, old))
    go = tmp_path / "go_stale"
    worker_code = (
        "import json, sys, time; from pathlib import Path; from tenseat import neon as n; "
        "p, go, idx = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]); "
        "rec = {'schema': n.DIAG_SCHEMA, 'phase': 'FINAL', 'outcome': 'UNKNOWN', "
        "'identity_hash': n.digest('id'), 'stage': 'STATUS', 'error': 'HTTP_STATUS_ERROR', "
        "'transport': 'RESPONSE_RECEIVED', 'http_version': 'HTTP/1.1', 'http_status': 500 + idx, "
        "'usage_state': 'UNKNOWN'}; "
        "dl = time.monotonic() + 10; "
        "\nwhile not go.exists() and time.monotonic() < dl: time.sleep(0.002)\n"
        "print(json.dumps(n._write_diag(p, rec)))"
    )
    procs = [
        subprocess.Popen([sys.executable, "-B", "-c", worker_code, str(p_mp), str(go), str(i)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for i in range(4)
    ]
    time.sleep(0.25)
    go.write_text("go", encoding="utf-8")
    outs = []
    for proc in procs:
        so, se = proc.communicate(timeout=15)
        assert proc.returncode == 0, se
        outs.append(json.loads(so.strip()))
    assert outs.count(True) == 1
    assert outs.count(False) == 3
    assert n.read_diag(p_mp, expected_identity="id")["phase"] == "FINAL"
    assert not lock_mp.exists()
    assert not list(tmp_path.glob(".*.tmp"))


def test_p3_a_fail_closed_when_kernel_lock_unavailable_or_errors(tmp_path, monkeypatch):
    p = tmp_path / "diag_nocap.json"
    assert n._write_diag(p, _diag_record(http_status=503)) is True
    orig_bytes = p.read_bytes()
    p2 = tmp_path / "diag_new.json"
    lock2 = p2.with_name(f".{p2.name}.lock")
    lock2.write_text("", encoding="utf-8")

    # Simulate neither msvcrt nor fcntl available -> fail closed, never unlink or overwrite.
    monkeypatch.setattr(n, "_msvcrt", None)
    monkeypatch.setattr(n, "_fcntl", None)
    assert n._write_diag(p2, _diag_record(http_status=429)) is False
    assert lock2.exists()
    assert not p2.exists()
    assert n._write_diag(p, _diag_record(http_status=429)) is False
    assert p.read_bytes() == orig_bytes


def test_p3_a_lock_fd_error_fails_closed_and_cleans_orphan(tmp_path, monkeypatch):
    p = tmp_path / "diag_lockerr.json"
    lock = p.with_name(f".{p.name}.lock")
    monkeypatch.setattr(n, "_try_lock_fd", lambda fd: "ERROR")
    assert n._write_diag(p, _diag_record(http_status=503)) is False
    assert not lock.exists()
    assert not p.exists()


def test_p3_b_fstat_failure_leaves_no_orphan_lock(tmp_path, monkeypatch):
    p = tmp_path / "seat.db.neon-diag-fstat.json"
    lock = p.with_name(f".{p.name}.lock")
    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={}, open=os.open, fdopen=os.fdopen, fsync=os.fsync, replace=os.replace,
        lstat=os.lstat, fstat=lambda fd: (_ for _ in ()).throw(OSError("fstat fail")),
        unlink=os.unlink, close=os.close,
        O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
        O_RDONLY=os.O_RDONLY, O_BINARY=getattr(os, "O_BINARY", 0),
    ))
    assert n._write_diag(p, _diag_record(http_status=503)) is False
    assert not lock.exists()
    assert not p.exists()


def test_p3_a_hardlinked_stale_lock_protected(tmp_path, monkeypatch):
    victim = tmp_path / "victim.txt"
    victim.write_text("DO_NOT_DELETE", encoding="utf-8")
    p = tmp_path / "seat.db.neon-diag-lockhl.json"
    lock_hl = p.with_name(f".{p.name}.lock")
    os.link(victim, lock_hl)
    old = time.time() - 60
    os.utime(lock_hl, (old, old))
    monkeypatch.setattr(n, "_LOCK_TIMEOUT_SEC", 0.05)
    assert n._write_diag(p, _diag_record(http_status=503)) is False
    assert lock_hl.exists()
    assert victim.read_text(encoding="utf-8") == "DO_NOT_DELETE"


def test_p2_creator_contended_retries_and_upgrades_final_windows(tmp_path, monkeypatch):
    p = tmp_path / "seat.db.neon-diag-k1.json"
    lock_p = p.with_name(f".{p.name}.lock")
    a_created = threading.Event()
    b_locked = threading.Event()
    a_saw_contended = threading.Event()
    real_open = os.open
    real_try = n._try_lock_fd
    outcomes = {}

    def hooked_open(path, flags, *a):
        fd = real_open(path, flags, *a)
        if Path(path) == lock_p and (flags & os.O_EXCL) and threading.current_thread().name == "A_final":
            a_created.set()
            b_locked.wait(timeout=3)
        return fd

    def hooked_try_lock(fd):
        res = real_try(fd)
        if threading.current_thread().name == "B_in_progress" and res == "OK":
            b_locked.set()
            a_saw_contended.wait(timeout=3)
        elif threading.current_thread().name == "A_final" and res == "CONTENDED":
            a_saw_contended.set()
        return res

    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={}, open=hooked_open, fdopen=os.fdopen, fsync=os.fsync, replace=os.replace,
        lstat=os.lstat, fstat=os.fstat, unlink=os.unlink, close=os.close,
        O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
        O_RDONLY=os.O_RDONLY, O_BINARY=getattr(os, "O_BINARY", 0),
    ))
    monkeypatch.setattr(n, "_try_lock_fd", hooked_try_lock)

    ta = threading.Thread(
        target=lambda: outcomes.__setitem__("A", n._write_diag(p, _diag_record(phase="FINAL", http_status=503))),
        name="A_final",
    )
    tb = threading.Thread(
        target=lambda: (a_created.wait(timeout=3), outcomes.__setitem__("B", n._write_diag(p, _diag_record(phase="IN_PROGRESS")))),
        name="B_in_progress",
    )
    ta.start()
    tb.start()
    ta.join(10)
    tb.join(10)

    assert a_saw_contended.is_set() is True
    assert outcomes["B"] is True
    assert outcomes["A"] is True
    disk = n.read_diag(p, expected_identity="id")
    assert disk["phase"] == "FINAL"
    assert disk["http_status"] == 503
    assert not list(tmp_path.glob(".*.tmp"))
    assert not list(tmp_path.glob(".*.lock"))


def test_p2_posix_creator_contended_and_unlocked_cleanup_never_unlinks(tmp_path, monkeypatch):
    import errno as _errno

    p = tmp_path / "seat.db.neon-diag-k2.json"
    lock_p = p.with_name(f".{p.name}.lock")
    flock_mu = threading.Lock()
    inode_owner = {}
    inode_thread = {}
    fd_inode = {}

    class PosixFcntl:
        LOCK_EX = 2
        LOCK_NB = 4
        LOCK_UN = 8

        @staticmethod
        def flock(fd, op):
            with flock_mu:
                if op & PosixFcntl.LOCK_UN:
                    key = fd_inode.pop(fd, None)
                    if key is not None and inode_owner.get(key) == fd:
                        del inode_owner[key]
                        inode_thread.pop(key, None)
                    return
                st = os.fstat(fd)
                key = (st.st_dev, st.st_ino)
                cur = inode_owner.get(key)
                if cur is not None and cur != fd:
                    raise OSError(_errno.EAGAIN, "Resource temporarily unavailable")
                inode_owner[key] = fd
                inode_thread[key] = threading.current_thread().name
                fd_inode[fd] = key

    a_created = threading.Event()
    b_in_cs = threading.Event()
    a_saw_contended = threading.Event()
    a_unlinked_active = [False]
    real_open = os.open
    real_replace = os.replace
    real_unlink = os.unlink
    real_try = n._try_lock_fd
    outcomes = {}

    def hooked_open(path, flags, *a):
        fd = real_open(path, flags, *a)
        if Path(path) == lock_p and (flags & os.O_EXCL) and threading.current_thread().name == "A_creator":
            a_created.set()
            b_in_cs.wait(timeout=3)
        return fd

    def hooked_try_lock(fd):
        res = real_try(fd)
        if threading.current_thread().name == "A_creator" and res == "CONTENDED":
            a_saw_contended.set()
        return res

    def hooked_replace(src, dst):
        if Path(dst) == p and threading.current_thread().name == "B_holder":
            b_in_cs.set()
            a_saw_contended.wait(timeout=3)
            time.sleep(0.03)
        return real_replace(src, dst)

    def hooked_unlink(path):
        if Path(path) == lock_p and threading.current_thread().name == "A_creator":
            with flock_mu:
                st = os.lstat(path)
                key = (st.st_dev, st.st_ino)
                if key in inode_owner and inode_thread.get(key) != "A_creator":
                    a_unlinked_active[0] = True
        return real_unlink(path)

    monkeypatch.setattr(n, "_msvcrt", None)
    monkeypatch.setattr(n, "_fcntl", PosixFcntl)
    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={}, open=hooked_open, fdopen=os.fdopen, fsync=os.fsync, replace=hooked_replace,
        lstat=os.lstat, fstat=os.fstat, unlink=hooked_unlink, close=os.close,
        O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
        O_RDONLY=os.O_RDONLY, O_BINARY=getattr(os, "O_BINARY", 0),
    ))
    monkeypatch.setattr(n, "_try_lock_fd", hooked_try_lock)

    ta = threading.Thread(
        target=lambda: outcomes.__setitem__("A", n._write_diag(p, _diag_record(http_status=500))),
        name="A_creator",
    )
    tb = threading.Thread(
        target=lambda: (a_created.wait(timeout=3), outcomes.__setitem__("B", n._write_diag(p, _diag_record(http_status=503)))),
        name="B_holder",
    )
    ta.start()
    tb.start()
    ta.join(10)
    tb.join(10)

    assert a_saw_contended.is_set() is True
    assert a_unlinked_active[0] is False
    assert outcomes["B"] is True
    assert outcomes["A"] is False
    disk = n.read_diag(p, expected_identity="id")
    assert disk["phase"] == "FINAL"
    assert disk["http_status"] == 503
    assert not list(tmp_path.glob(".*.tmp"))
    # On Windows NTFS, the simulated POSIX unlink-before-close is blocked by WinError 32,
    # leaving the harmless 0-byte .lock file; verify the next real writer recovers it cleanly.
    if os.name != "nt":
        assert not list(tmp_path.glob(".*.lock"))

    # Direct simulation: POSIX _cleanup_failed_create with locked=False must never unlink.
    p_fstat = tmp_path / "seat.db.neon-diag-posix-fstat.json"
    lock_fstat = p_fstat.with_name(f".{p_fstat.name}.lock")
    unlinked = []
    monkeypatch.setattr(n, "os", SimpleNamespace(
        environ={}, open=os.open, fdopen=os.fdopen, fsync=os.fsync, replace=os.replace,
        lstat=os.lstat, fstat=lambda fd: (_ for _ in ()).throw(OSError("fstat fail")),
        unlink=lambda path: unlinked.append(path), close=os.close,
        O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
        O_RDONLY=os.O_RDONLY, O_BINARY=getattr(os, "O_BINARY", 0),
    ))
    assert n._write_diag(p_fstat, _diag_record(http_status=503)) is False
    assert unlinked == []
    assert lock_fstat.exists()


def test_p1_2_diag_failures_never_mask_authoritative_states(env, monkeypatch):
    store, _ = env
    # Case 1: SEALED_AWAITING_INVOICE not masked when finalize() clock fails
    calls = [0]

    def fail_on_7():
        calls[0] += 1
        if calls[0] == 7:
            raise RuntimeError("diag clock fail")
        return "2026-01-01T00:00:00+00:00"

    monkeypatch.setattr(n, "now", fail_on_7)
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body()).encode()))
    assert n.dispatch(store, "id", **AUTH) == "SEALED_AWAITING_INVOICE"
    assert b.report()["attempts"][0]["usage_state"] == "METERED"
    assert store.db.execute("SELECT state FROM gd_seats WHERE run='id' AND seat='gemini'").fetchone()[0] == "SEALED"
    assert n.read_diag(n.diag_path(store, "id"), expected_identity="id")["outcome"] == "SEALED_AWAITING_INVOICE"


def test_p1_2_breach_not_masked_by_finalize_error(env, monkeypatch):
    store, _ = env
    calls = [0]

    def fail_on_7():
        calls[0] += 1
        if calls[0] == 7:
            raise RuntimeError("diag clock fail")
        return "2026-01-01T00:00:00+00:00"

    monkeypatch.setattr(n, "now", fail_on_7)
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body(modelVersion="wrong-model")).encode()))
    assert n.dispatch(store, "id", **AUTH) == "BREACH"
    rep = b.report()
    assert rep["attempts"][0]["usage_state"] == "BREACH"
    assert rep["stopped"] is True
    assert n.read_diag(n.diag_path(store, "id"), expected_identity="id")["outcome"] == "BREACH"


def test_p1_2_breach_with_seat_seal_failure_diag_matches_ledger(env, monkeypatch):
    store, _ = env

    def fail_seal(*a, **kw):
        raise sqlite3.OperationalError("seat disk full")

    monkeypatch.setattr(store, "_seal", fail_seal)
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body(modelVersion="wrong-model")).encode()))
    assert n.dispatch(store, "id", **AUTH) == "BLOCKED_OR_UNKNOWN"
    rep = b.report()
    assert rep["attempts"][0]["usage_state"] == "BREACH"
    assert rep["stopped"] is True
    diag = n.read_diag(n.diag_path(store, "id"), expected_identity="id")
    assert diag["outcome"] == "BREACH"
    assert diag["usage_state"] == "BREACH"
    assert diag["error"] == "MODEL_OR_TIER_BREACH"


def test_p1_2_diag_path_failure_does_not_leave_intent(env, monkeypatch):
    store, _ = env

    def boom_diag_path(*a, **kw):
        raise RuntimeError("diag_path failed")

    monkeypatch.setattr(n, "diag_path", boom_diag_path)
    mount_socket(monkeypatch, http_wire(json.dumps(ok_body()).encode()))
    assert n.dispatch(store, "id", **AUTH) == "SEALED_AWAITING_INVOICE"
    assert store.db.execute("SELECT state FROM gd_seats WHERE run='id' AND seat='gemini'").fetchone()[0] == "SEALED"
    assert b.report()["attempts"][0]["usage_state"] == "METERED"


def test_p1_2_unknown_not_masked_when_finalize_and_safe_diag_fail(env, monkeypatch):
    store, _ = env
    orig_safe_diag = n._safe_diag

    def fail_on_final(rec):
        if rec.get("phase") == "FINAL":
            raise RuntimeError("safe_diag boom")
        return orig_safe_diag(rec)

    monkeypatch.setattr(n, "_safe_diag", fail_on_final)
    monkeypatch.setattr(n.time, "monotonic", lambda: (_ for _ in ()).throw(RuntimeError("mono fail")))
    mount_socket(monkeypatch, http_wire(b"", status_line=b"HTTP/1.1 503 Unavailable\r\n"))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    assert_held_unknown()


def test_p1_3_read_diag_and_cli_identity_schema_and_ctrl_rejection(env, monkeypatch):
    _, tmp_path = env
    db = tmp_path / "seat.db"
    target = n._diag_file(os.path.abspath(str(db)), "id")

    # Wrong identity hash (even with valid schema)
    wrong = _diag_record(identity="OTHER_ID")
    target.write_bytes(n.canonical(wrong).encode("utf-8"))
    assert n.read_diag(target, expected_identity="id") is None
    monkeypatch.setattr(sys, "argv", ["neon", "diag", "--db", str(db), "--identity", "id"])
    assert n.main() is None

    # Crafted unknown key + C1 CSI + bidi override
    crafted = _diag_record(identity="id")
    crafted["evil_field"] = f"LEAK_{CANARY}_\u009b2J_\u202eSPOOF"
    target.write_bytes(n.canonical(crafted).encode("utf-8"))
    assert n.read_diag(target) is None
    assert n.read_diag(target, expected_identity="id") is None
    assert n.main() is None

    # Bool masquerading as int for http_status
    bad_bool = _diag_record(identity="id")
    bad_bool["http_status"] = True
    target.write_bytes(n.canonical(bad_bool).encode("utf-8"))
    assert n.read_diag(target) is None


def test_p1_3_hardlink_rejected_for_read_and_write(tmp_path):
    other_final = tmp_path / "other_final.json"
    other_final.write_bytes(n.canonical(_diag_record(identity="OTHER")).encode("utf-8"))
    hl = tmp_path / "seat.db.neon-diag-hl.json"
    os.link(other_final, hl)
    assert n.read_diag(hl) is None
    assert n._write_diag(hl, _diag_record(identity="id")) is False
    assert n.read_diag(other_final) is None  # hardlink raises st_nlink to 2 on both names
    hl.unlink()
    assert n.read_diag(other_final, expected_identity="OTHER")["http_status"] == 503

    # Hardlinked IN_PROGRESS must also be rejected without modifying victim
    victim_ip = tmp_path / "victim_ip.json"
    victim_ip.write_bytes(n.canonical(_diag_record(identity="OTHER", phase="IN_PROGRESS")).encode("utf-8"))
    orig_bytes = victim_ip.read_bytes()
    hl_ip = tmp_path / "seat.db.neon-diag-hl2.json"
    os.link(victim_ip, hl_ip)
    assert n._write_diag(hl_ip, _diag_record(identity="id", phase="FINAL")) is False
    assert victim_ip.read_bytes() == orig_bytes


def test_p1_3_junction_and_db_hardlink_rejected(tmp_path, monkeypatch):
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    junc_dir = tmp_path / "junc_dir"
    cp = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junc_dir), str(real_dir)],
        capture_output=True, text=True, check=False,
    )
    if cp.returncode == 0:
        try:
            junc_db = junc_dir / "seat.db"
            junc_db.write_bytes(b"")
            junc_sidecar = n._diag_file(os.path.abspath(str(junc_db)), "id")
            real_sidecar = n._diag_file(os.path.abspath(str(real_dir / "seat.db")), "id")
            assert n._has_link_component(junc_sidecar) is True
            assert n._write_diag(junc_sidecar, _diag_record(identity="id")) is False
            assert not real_sidecar.exists()
            # Pre-populate sidecar in real_dir; CLI diag via junction must still refuse.
            assert n._write_diag(real_sidecar, _diag_record(identity="id")) is True
            assert n.read_diag(junc_sidecar, expected_identity="id") is None
            monkeypatch.setattr(sys, "argv", ["neon", "diag", "--db", str(junc_db), "--identity", "id"])
            assert n.main() is None
            # Single and double '..' traversals past a junction must both be rejected.
            sub_dir = tmp_path / "sub"
            sub_dir.mkdir(exist_ok=True)
            single_dot = str(tmp_path / "junc_dir" / ".." / "real_dir" / "seat.db")
            double_dot = str(tmp_path / "sub" / ".." / "junc_dir" / ".." / "real_dir" / "seat.db")
            assert n._has_link_component(single_dot) is True
            assert n._has_link_component(double_dot) is True
            # Verify lexical diag_path matches store PRAGMA database_list without resolving junction.
            store = n.NeonAdapter(junc_db)
            try:
                assert n.diag_path(store, "id") == junc_sidecar
            finally:
                store.close()
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(junc_dir)], capture_output=True, check=False)

    # Hardlinked db file rejected by CLI diag
    db1 = real_dir / "db1.sqlite"
    db1.write_bytes(b"x")
    db2 = real_dir / "db2.sqlite"
    os.link(db1, db2)
    sc2 = n._diag_file(os.path.abspath(str(db2)), "id")
    assert n._write_diag(sc2, _diag_record(identity="id")) is True
    monkeypatch.setattr(sys, "argv", ["neon", "diag", "--db", str(db2), "--identity", "id"])
    assert n.main() is None


def test_p2_2_full_optional_usage_does_not_truncate(env, monkeypatch):
    store, _ = env
    body = ok_body()
    body["usageMetadata"] = {
        "promptTokenCount": 100000,
        "thoughtsTokenCount": 120,
        "candidatesTokenCount": 200,
        "totalTokenCount": 100320,
        "cachedContentTokenCount": 50000,
        "toolUsePromptTokenCount": 0,
    }
    calls = [0]

    def fake_monotonic():
        calls[0] += 1
        return 100.0 if calls[0] <= 2 else 115.31

    monkeypatch.setattr(n.time, "monotonic", fake_monotonic)
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "SEALED_AWAITING_INVOICE"
    p = n.diag_path(store, "id")
    raw = p.read_bytes()
    assert len(raw) < n.MAX_DIAG_BYTES
    diag = n.read_diag(p, expected_identity="id")
    assert diag.get("truncated") is None
    assert diag["identity_hash"] == n.digest("id")
    assert diag["request_hash"]
    assert diag["wire_hash"]
    assert diag["usage"] == body["usageMetadata"]
    assert diag["finish_reason"] == "STOP"
    assert diag["model_match"] is True
    assert diag["part_count"] == 1
    assert diag["elapsed_ms"] == 15310


@pytest.mark.parametrize("mod,expected_error,check_key,check_val,expect_overflow", [
    ({"thoughtsTokenCount": 300, "candidatesTokenCount": 300, "totalTokenCount": 1100}, "USAGE_LIMIT_BREACH", "thoughtsTokenCount", 300, False),
    ({"promptTokenCount": 20_000_000, "totalTokenCount": 20_000_075}, "USAGE_LIMIT_BREACH", "promptTokenCount", 20_000_000, False),
    ({"promptTokenCount": 10**20, "totalTokenCount": 10**20 + 75}, "USAGE_LIMIT_BREACH", "candidatesTokenCount", 50, True),
    ({"totalTokenCount": 576}, "USAGE_BREACH", "totalTokenCount", 576, False),
    ({"toolUsePromptTokenCount": 1}, "USAGE_BREACH", "toolUsePromptTokenCount", 1, False),
    ({"candidatesTokenCount": 0, "totalTokenCount": 525}, "USAGE_BREACH", "candidatesTokenCount", 0, False),
])
def test_p2_3_breach_classifications_and_large_usage(env, monkeypatch, mod, expected_error, check_key, check_val, expect_overflow):
    store, _ = env
    body = ok_body()
    body["usageMetadata"].update(mod)
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "BREACH"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["outcome"] == "BREACH"
    assert diag["usage_state"] == "BREACH"
    assert diag["error"] == expected_error
    assert diag["model_match"] is True
    assert diag["service_tier_ok"] is True
    assert diag["usage"][check_key] == check_val
    assert bool(diag.get("usage_overflow")) is expect_overflow
    assert b.report()["stopped"] is True


@pytest.mark.parametrize("bad_um,expected_error,expect_missing", [
    (None, "USAGE_MISSING", "usageMetadata"),
    ([], "USAGE_INVALID", None),
])
def test_p2_3_non_dict_usage_metadata(env, monkeypatch, bad_um, expected_error, expect_missing):
    store, _ = env
    body = ok_body(usageMetadata=bad_um)
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "METER"
    assert diag["error"] == expected_error
    assert diag.get("missing_field") == expect_missing
    assert_held_unknown()


@pytest.mark.parametrize("bad_fr", [123, None, {"evil": CANARY}])
def test_p2_3_non_string_finish_reason(env, monkeypatch, bad_fr):
    store, _ = env
    body = ok_body()
    body["candidates"][0]["finishReason"] = bad_fr
    mount_socket(monkeypatch, http_wire(json.dumps(body).encode()))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "OUTPUT"
    assert diag["finish_reason"] == "UNRECOGNIZED"
    assert diag["error"] == "FINISH_REASON"
    assert_held_unknown()


def test_p3_1_429_without_trailing_space_strictly_invalid(env, monkeypatch):
    store, _ = env
    mount_socket(monkeypatch, http_wire(b"{}", status_line=b"HTTP/1.1 429\r\n"))
    assert n.dispatch(store, "id", **AUTH) == "UNKNOWN"
    diag = assert_clean_diag(n.diag_path(store, "id"))
    assert diag["stage"] == "STATUS"
    assert diag["transport"] == "RESPONSE_RECEIVED"
    assert diag["http_status"] is None
    assert diag["error"] == "HTTP_STATUS_INVALID"
    assert_held_unknown()


def test_p1_3_symlink_component_rejected(tmp_path, monkeypatch):
    import stat as _stat

    p = tmp_path / "sym.json"
    assert n._write_diag(p, _diag_record(identity="id")) is True
    real_lstat = os.lstat

    class FakeLinkStat:
        st_mode = _stat.S_IFLNK | 0o777
        st_nlink = 1
        st_reparse_tag = 0
        st_dev = 0
        st_ino = 0

    def fake_lstat(path):
        if Path(path) == p:
            return FakeLinkStat()
        return real_lstat(path)

    monkeypatch.setattr(n._OS, "lstat", fake_lstat)
    assert n.read_diag(p, expected_identity="id") is None
    assert n._write_diag(p, _diag_record(identity="id", http_status=429)) is False
