"""Offline tests for bounded, secret-free, durable Gate D Neon diagnostics."""
import http.client
import io
import json
import os
import ssl
import sys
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
    assert diag["error"] == "HTTP_STATUS_INVALID"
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


def test_safe_diag_bounds_oversized_payload():
    huge = {
        "schema": n.DIAG_SCHEMA,
        "phase": "FINAL",
        "outcome": "UNKNOWN",
        "stage": "OUTPUT",
        "error": "OUTPUT_INVALID",
        "transport": "RESPONSE_RECEIVED",
        "http_status": 200,
        "usage_state": "UNKNOWN",
        "attempt_utc": "x" * 600,
        "recorded_utc": "y" * 600,
        "finish_reason": CANARY,
        "identity_hash": CANARY,
        "extra_evil": CANARY,
    }
    safe = n._safe_diag(huge)
    encoded = n.canonical(safe).encode("utf-8")
    assert len(encoded) <= n.MAX_DIAG_BYTES
    assert CANARY.encode("utf-8") not in encoded
    assert safe.get("truncated") is True
