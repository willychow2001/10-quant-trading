"""Offline socket-blocked tests for tenseat.neon_count_tokens (Item 52 e681)."""
import http.client
import io
import json
import multiprocessing
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tenseat import neon as n, neon_budget as b, neon_count_tokens as ct

FAKE_KEY = "AQ.count_tokens_fake_key_1234567890"
AUTH_ARGS = dict(
    enabled=True,
    owner_approval=True,
    verified_plan=ct.PLAN_VERSION,
    verified_ct_hash=ct.EXPECTED_CT_HASH,
    api_key=FAKE_KEY,
)


def _ok_body(total=123, **extra):
    return json.dumps({"totalTokens": total, **extra}).encode("utf-8")


def test_fixed_v2_fingerprint_and_header_only_endpoint():
    fp = ct.fingerprint()
    assert fp["model"] == "models/gemini-4-neon"
    assert fp["endpoint_host"] == "generativelanguage.googleapis.com"
    assert fp["endpoint_path"] == "/v1beta/models/gemini-4-neon:countTokens"
    assert "?" not in fp["endpoint_path"] and "key=" not in fp["endpoint_path"].lower()
    assert fp["request_hash"] == "0721a69047045830cc356b8dbc3430ef1f760b7e7ad3777b0f48bb9139780d24"
    assert fp["wire_bytes"] == 1990
    assert fp["wire_hash"] == "87fbc2469e83461f27bc78ea851c0d93824279c3d52234b3fce834995b7f1143"
    assert fp["ct_bytes"] == 2048 <= ct.MAX_CT_REQUEST_BYTES == 2560
    assert fp["ct_hash"] == "e5e8a018caf50d289ae26b8d841073a69fbd8851037588e577f0a088043706d2"
    # CLI fingerprint is pure read-only.
    assert ct.main(["fingerprint"]) == fp


def test_default_disabled_and_opt_in_guards(tmp_path):
    state = tmp_path / "ct.json"
    calls = []

    def sender(data, key):
        calls.append(len(data))
        return _ok_body(100)

    assert ct.measure_count_tokens(state_path=state)["status"] == "DISABLED"
    assert ct.measure_count_tokens(state_path=state, mode="mock", enabled=True,
                                   owner_approval=False, verified_plan=ct.PLAN_VERSION,
                                   verified_ct_hash=ct.EXPECTED_CT_HASH,
                                   api_key=FAKE_KEY, transport=sender)["status"] == "DISABLED"
    assert ct.measure_count_tokens(state_path=state, mode="mock", enabled=False,
                                   owner_approval=True, verified_plan=ct.PLAN_VERSION,
                                   verified_ct_hash=ct.EXPECTED_CT_HASH,
                                   api_key=FAKE_KEY, transport=sender)["status"] == "DISABLED"
    assert ct.measure_count_tokens(state_path=state, mode="mock",
                                   **{**AUTH_ARGS, "verified_plan": "wrong"},
                                   transport=sender)["status"] == "BLOCKED"
    assert ct.measure_count_tokens(state_path=state, mode="mock",
                                   **{**AUTH_ARGS, "verified_ct_hash": "0" * 64},
                                   transport=sender)["status"] == "BLOCKED"
    assert ct.measure_count_tokens(state_path=state, mode="other",
                                   **AUTH_ARGS, transport=sender)["status"] == "BLOCKED"
    assert not state.exists() and calls == []


def test_happy_four_fields_and_unexpected_cached(tmp_path):
    state = tmp_path / "ct-ok.json"
    payload = _ok_body(
        420,
        cachedContentTokenCount=0,
        promptTokensDetails=[{"modality": "TEXT", "tokenCount": 420}],
        cacheTokensDetails=[],
    )
    res = ct.measure_count_tokens(
        state_path=state, mode="mock", **AUTH_ARGS,
        transport=lambda data, key: payload,
    )
    assert res["phase"] == "FINAL" and res["status"] == "MEASURED"
    assert res["measurement_valid"] is True
    assert res["measurement_only"] is True
    assert res["billing_guarantee"] is False
    assert res["authorizes_generation"] is False
    assert res["total_tokens"] == 420
    assert res["cached_content_token_count"] == 0
    assert res["unexpected_cached_tokens"] is False
    assert res["meets_or_exceeds_current_cache_floor_4096"] is False
    assert res["exceeds_prototype_input_assumption_8192"] is False
    assert res["auth_mode"] == "HEADER_X_GOOG_API_KEY_ONLY"
    assert ct.read_state(state) == res
    assert ct.main(["status", "--state", str(state)]) == res

    # cachedContentTokenCount > 0 retains valid HTTP 200 and flags unexpected_cached_tokens.
    state2 = tmp_path / "ct-cached.json"
    payload2 = _ok_body(
        500,
        cachedContentTokenCount=50,
        promptTokensDetails=[{"modality": "TEXT", "tokenCount": 500}],
        cacheTokensDetails=[{"modality": "TEXT", "tokenCount": 50}],
    )
    res2 = ct.measure_count_tokens(
        state_path=state2, mode="mock", **AUTH_ARGS,
        transport=lambda data, key: payload2,
    )
    assert res2["status"] == "MEASURED" and res2["measurement_valid"] is True
    assert res2["cached_content_token_count"] == 50
    assert res2["unexpected_cached_tokens"] is True


@pytest.mark.parametrize("total,exp_4096,exp_8192", [
    (4095, False, False),
    (4096, True, False),
    (5000, True, False),
    (8192, True, False),
    (8193, True, True),
])
def test_valid_high_counts_recorded_with_independent_flags(tmp_path, total, exp_4096, exp_8192):
    state = tmp_path / f"ct-{total}.json"
    res = ct.measure_count_tokens(
        state_path=state, mode="mock", **AUTH_ARGS,
        transport=lambda data, key: _ok_body(total),
    )
    assert res["status"] == "MEASURED" and res["measurement_valid"] is True
    assert res["total_tokens"] == total
    assert res["meets_or_exceeds_current_cache_floor_4096"] is exp_4096
    assert res["exceeds_prototype_input_assumption_8192"] is exp_8192


@pytest.mark.parametrize("raw,expected_err", [
    (b'{}', "TOTAL_TOKENS_INVALID"),
    (b'{"totalTokens":0}', "TOTAL_TOKENS_INVALID"),
    (b'{"totalTokens":-5}', "TOTAL_TOKENS_INVALID"),
    (b'{"totalTokens":true}', "TOTAL_TOKENS_INVALID"),
    (b'{"totalTokens":10.5}', "TOTAL_TOKENS_INVALID"),
    (b'{"totalTokens":10,"extra":1}', "SCHEMA_INVALID"),
    (b'{"totalTokens":10,"totalTokens":20}', "JSON_PARSE"),
    (b'{"totalTokens":10,"cachedContentTokenCount":11}', "SCHEMA_INVALID"),
    (b'{"totalTokens":10,"cachedContentTokenCount":false}', "SCHEMA_INVALID"),
    (b'{"totalTokens":10,"promptTokensDetails":[]}', "SCHEMA_INVALID"),
    (b'{"totalTokens":10,"promptTokensDetails":[{"modality":"IMAGE","tokenCount":10}]}', "SCHEMA_INVALID"),
    (b'{"totalTokens":10,"promptTokensDetails":[{"modality":"TEXT","tokenCount":9}]}', "SCHEMA_INVALID"),
    (b'{"totalTokens":10,"cacheTokensDetails":[{"modality":"TEXT","tokenCount":1}]}', "SCHEMA_INVALID"),
    (f'{{"totalTokens":10,"echo":"{FAKE_KEY}"}}'.encode(), "KEY_ECHO_DETECTED"),
    (b'not-json', "JSON_PARSE"),
])
def test_invalid_responses_fail_safely_without_key_leak(tmp_path, raw, expected_err):
    state = tmp_path / "ct-bad.json"
    res = ct.measure_count_tokens(
        state_path=state, mode="mock", **AUTH_ARGS,
        transport=lambda data, key: raw,
    )
    assert res["phase"] == "FINAL" and res["status"] == "FAILED"
    assert res["measurement_valid"] is False
    assert res["error"] == expected_err
    assert FAKE_KEY not in json.dumps(res)
    assert FAKE_KEY.encode() not in state.read_bytes()


def _make_memory_https(monkeypatch, raw_http, captured):
    class FakeHTTPS:
        def __init__(self, host, port=None, timeout=None, context=None):
            captured["host"] = host
            captured["timeout"] = timeout
            self.sock = object()

        def set_debuglevel(self, level):
            assert level == 0

        def request(self, method, path, body, headers):
            captured["method"] = method
            captured["path"] = path
            captured["body"] = body
            captured["headers"] = dict(headers)

        def getresponse(self):
            stream = io.BytesIO(raw_http)
            response = self.response_class(SimpleNamespace(makefile=lambda *_: stream))
            response.begin()
            return response

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr(ct.http.client, "HTTPSConnection", FakeHTTPS)
    monkeypatch.setattr(ct.ssl, "SSLContext", lambda *_: SimpleNamespace(load_default_certs=lambda: None))


@pytest.mark.parametrize("mode,raw_http,expect_status,expect_err", [
    ("ok_cl", b"HTTP/1.1 200 OK\r\nContent-Length: 19\r\n\r\n{\"totalTokens\":123}", "MEASURED", "NONE"),
    ("ok_chunked", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n13\r\n{\"totalTokens\":123}\r\n0\r\n\r\n", "MEASURED", "NONE"),
    ("http_429", b"HTTP/1.1 429 Too Many Requests\r\nContent-Length: 2\r\n\r\n{}", "FAILED", "HTTP_STATUS_ERROR"),
    ("http_302", b"HTTP/1.1 302 Found\r\nLocation: https://evil.example\r\nContent-Length: 0\r\n\r\n", "FAILED", "HTTP_STATUS_ERROR"),
    ("http_10", b"HTTP/1.0 200 OK\r\nContent-Length: 19\r\n\r\n{\"totalTokens\":123}", "FAILED", "HTTP_STATUS_INVALID"),
    ("gzip", b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 19\r\n\r\n{\"totalTokens\":123}", "FAILED", "HTTP_FRAMING"),
    ("too_big", b"HTTP/1.1 200 OK\r\nContent-Length: 8193\r\n\r\n" + b"x" * 8193, "FAILED", "HTTP_FRAMING"),
    ("eof", b"", "FAILED", "EOF_BEFORE_STATUS"),
])
def test_real_http_response_framing_and_header_auth(tmp_path, monkeypatch, mode, raw_http, expect_status, expect_err):
    captured = {}
    _make_memory_https(monkeypatch, raw_http, captured)
    state = tmp_path / f"http-{mode}.json"
    res = ct.measure_count_tokens(
        state_path=state, mode="mock", **AUTH_ARGS,
        transport=ct._post_count_tokens,
    )
    assert captured["host"] == "generativelanguage.googleapis.com"
    assert captured["timeout"] == 30
    assert captured["method"] == "POST"
    assert captured["path"] == "/v1beta/models/gemini-4-neon:countTokens"
    assert "?key=" not in captured["path"]
    assert captured["headers"] == {"Content-Type": "application/json", "x-goog-api-key": FAKE_KEY}
    assert captured["closed"] is True
    assert res["status"] == expect_status
    assert res["error"] == expect_err
    assert FAKE_KEY not in json.dumps(res)


def test_once_only_after_measured_failed_crash_and_corrupt(tmp_path):
    calls = []

    def ok_sender(data, key):
        calls.append(1)
        return _ok_body(150)

    s1 = tmp_path / "once1.json"
    assert ct.measure_count_tokens(state_path=s1, mode="mock", **AUTH_ARGS, transport=ok_sender)["status"] == "MEASURED"
    assert ct.measure_count_tokens(state_path=s1, mode="mock", **AUTH_ARGS, transport=ok_sender)["status"] == "ALREADY_ATTEMPTED"
    assert len(calls) == 1

    # Failed attempt still consumes once-only marker.
    s2 = tmp_path / "once2.json"
    assert ct.measure_count_tokens(state_path=s2, mode="mock", **AUTH_ARGS,
                                   transport=lambda *_: (_ for _ in ()).throw(TimeoutError(FAKE_KEY)))["status"] == "FAILED"
    assert ct.measure_count_tokens(state_path=s2, mode="mock", **AUTH_ARGS, transport=ok_sender)["status"] == "ALREADY_ATTEMPTED"
    assert len(calls) == 1

    # Crash (KeyboardInterrupt) leaves IN_PROGRESS marker blocking retry.
    s3 = tmp_path / "once3.json"
    with pytest.raises(KeyboardInterrupt):
        ct.measure_count_tokens(state_path=s3, mode="mock", **AUTH_ARGS,
                                transport=lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert ct.read_state(s3)["phase"] == "IN_PROGRESS"
    assert ct.measure_count_tokens(state_path=s3, mode="mock", **AUTH_ARGS, transport=ok_sender)["status"] == "ALREADY_ATTEMPTED"
    assert len(calls) == 1

    # Corrupt existing file also blocks.
    s4 = tmp_path / "once4.json"
    s4.write_bytes(b"corrupt")
    assert ct.measure_count_tokens(state_path=s4, mode="mock", **AUTH_ARGS, transport=ok_sender)["status"] == "ALREADY_ATTEMPTED"
    assert len(calls) == 1


def _ct_race_worker(state_path, barrier, q):
    barrier.wait(timeout=20)
    res = ct.measure_count_tokens(
        state_path=state_path, mode="mock", **AUTH_ARGS,
        transport=lambda data, key: _ok_body(222),
    )
    q.put(res["status"])


def test_concurrent_once_only_race_one_wins(tmp_path):
    state = tmp_path / "race.json"
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    q = ctx.Queue()
    workers = [ctx.Process(target=_ct_race_worker, args=(state, barrier, q)) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
        assert w.exitcode == 0
    statuses = [q.get() for _ in range(4)]
    assert statuses.count("MEASURED") == 1
    assert statuses.count("ALREADY_ATTEMPTED") == 3


def test_state_path_env_key_and_msix_safety(tmp_path, monkeypatch):
    # Cannot point at LEDGER or ANCHOR.
    monkeypatch.setattr(b, "LEDGER", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "anchor.sqlite")
    for bad_path in (b.LEDGER, b.ANCHOR):
        assert ct.measure_count_tokens(
            state_path=bad_path, mode="mock", **AUTH_ARGS,
            transport=lambda *_: _ok_body(100),
        )["status"] == "BLOCKED"

    # NTFS junction parent refused.
    real = tmp_path / "real"
    real.mkdir()
    junc = tmp_path / "junc"
    mkj = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(real)], capture_output=True)
    if mkj.returncode == 0:
        try:
            assert ct.measure_count_tokens(
                state_path=junc / "ct.json", mode="mock", **AUTH_ARGS,
                transport=lambda *_: _ok_body(100),
            )["status"] == "BLOCKED"
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)

    # Hardlinked state file ignored by read_state and blocked on retry.
    st = tmp_path / "hl.json"
    ct.measure_count_tokens(state_path=st, mode="mock", **AUTH_ARGS, transport=lambda *_: _ok_body(100))
    os.link(st, tmp_path / "hl2.json")
    assert ct.read_state(st) is None
    assert ct.measure_count_tokens(state_path=st, mode="mock", **AUTH_ARGS, transport=lambda *_: _ok_body(100))["status"] == "ALREADY_ATTEMPTED"

    # Unsafe TLS/proxy env var blocks before marker creation.
    with monkeypatch.context() as m:
        m.setenv("SSL_CERT_FILE", "synthetic.pem")
        s_env = tmp_path / "env-blocked.json"
        assert ct.measure_count_tokens(
            state_path=s_env, mode="mock", **AUTH_ARGS,
            transport=lambda *_: _ok_body(100),
        )["status"] == "BLOCKED"
        assert not s_env.exists()

    # Malformed keys rejected before marker creation.
    for bad_key in ("", "short", FAKE_KEY + "\r\n", FAKE_KEY + " "):
        s_k = tmp_path / "bad-key.json"
        assert ct.measure_count_tokens(
            state_path=s_k, mode="mock", **{**AUTH_ARGS, "api_key": bad_key},
            transport=lambda *_: _ok_body(100),
        )["status"] == "BLOCKED"
        assert not s_k.exists()

    # CLI measure clears GEMINI_API_KEY even on preflight block.
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    res = ct.main([
        "measure", "--state", str(tmp_path / "cli-block.json"),
        "--enable-count-tokens", "--owner-approved",
        "--verified-plan", "wrong-plan", "--verified-ct-hash", ct.EXPECTED_CT_HASH,
    ])
    assert res["status"] == "BLOCKED"
    assert "GEMINI_API_KEY" not in os.environ


def test_small_budget_remains_blocked_and_subscription_isolated(tmp_path, monkeypatch):
    # Verify measuring a count never unlocks small-v1 or mutates spending authority.
    monkeypatch.setattr(b, "LEDGER", tmp_path / "l.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "a.sqlite")
    b.activate_once(b.RUN, 10_000, n.digest("old-audit"))
    b.reserve("neon-synthetic-01", "r0", "w0")
    b.record("neon-synthetic-01", "UNKNOWN")
    assert ct.measure_count_tokens(
        state_path=tmp_path / "ct-iso.json", mode="mock", **AUTH_ARGS,
        transport=lambda *_: _ok_body(180),
    )["status"] == "MEASURED"
    assert b.report()["used"] == 4_740_112 and b.report()["remaining"] == 259_888
    with pytest.raises(ValueError, match="SMALL_TOKEN_BOUND_UNPROVEN"):
        b.reserve("neon-synthetic-small-01", "r1", "w1", envelope=b.SMALL_ENVELOPE)
    out = subprocess.check_output(
        [sys.executable, "-B", "-c",
         "import sys, tenseat.subscription; print('BAD' if 'tenseat.neon_count_tokens' in sys.modules else 'OK')"],
        text=True,
    ).strip()
    assert out == "OK"


def test_p1_2_path_aliases_ads_extended_sidecars_and_dotdot_junction(tmp_path, monkeypatch):
    fake_ledger = tmp_path / "ledger.sqlite"
    fake_anchor = tmp_path / "anchor.sqlite"
    fake_ledger.write_bytes(b"fake-ledger")
    fake_anchor.write_bytes(b"fake-anchor")
    monkeypatch.setattr(b, "LEDGER", fake_ledger)
    monkeypatch.setattr(b, "ANCHOR", fake_anchor)

    calls = []

    def sender(*_):
        calls.append(1)
        return _ok_body(100)

    # 1. Completed state + ADS bypass MUST be blocked (zero second call).
    once = tmp_path / "once_state.json"
    assert ct.measure_count_tokens(state_path=once, mode="mock", **AUTH_ARGS, transport=sender)["status"] == "MEASURED"
    ads_paths = [
        f"{fake_ledger}:ct_ads",
        f"{once}:bypass",
        f"\\\\?\\{fake_ledger}",
        f"\\\\.\\{fake_ledger}",
        f"{fake_ledger}-journal",
        f"{fake_ledger}-wal",
        f"{fake_ledger}-shm",
        f"{fake_ledger}.lock",
        str(tmp_path / f".{fake_ledger.name}.lock"),
        str(tmp_path / "CON.json"),
        str(tmp_path / "trail.json."),
        str(tmp_path / "trail.json "),
        str(tmp_path / "bad\x00.json"),
    ]
    for bad in ads_paths:
        assert ct.measure_count_tokens(state_path=bad, mode="mock", **AUTH_ARGS, transport=sender)["status"] == "BLOCKED", bad
        assert ct.read_state(bad) is None, bad
    assert len(calls) == 1

    # 2. '..' traversing an NTFS junction MUST be rejected BEFORE abspath folding.
    real = tmp_path / "real"
    real.mkdir()
    junc = tmp_path / "junc"
    mkj = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(real)], capture_output=True)
    if mkj.returncode == 0:
        try:
            trav = f"{junc}\\..\\real\\ct_trav.json"
            assert ct.measure_count_tokens(state_path=trav, mode="mock", **AUTH_ARGS, transport=sender)["status"] == "BLOCKED"
            assert not (real / "ct_trav.json").exists()
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)
    assert len(calls) == 1


@pytest.mark.parametrize("tamper", [
    {"authorizes_generation": True},
    {"billing_guarantee": True},
    {"measurement_only": False},
    {"measurement_valid": "CANARY_NOT_BOOL"},
    {"total_tokens": "CANARY_FAKE_COUNT"},
    {"total_tokens": 0},
    {"total_tokens": ct._TOTAL_TOKENS_MAX + 1},
    {"http_status": "CANARY_999"},
    {"http_status": 99},
    {"ct_hash": "CANARY_BAD_HASH"},
    {"fee_note": "CANARY_GUARANTEED_FREE"},
    {"plan_version": "other-plan"},
    {"model": "models/other"},
    {"endpoint_path": "/v1beta/models/other:countTokens"},
    {"auth_mode": "QUERY_KEY"},
    {"meets_or_exceeds_current_cache_floor_4096": True},  # inconsistent with total_tokens=150
    {"exceeds_prototype_input_assumption_8192": True},
    {"unexpected_cached_tokens": True},
    {"truncated": True},
])
def test_p1_3_read_state_rejects_tampered_fields_and_canaries(tmp_path, tamper):
    state = tmp_path / "tamper.json"
    ct.measure_count_tokens(state_path=state, mode="mock", **AUTH_ARGS, transport=lambda *_: _ok_body(150))
    obj = json.loads(state.read_text("utf-8"))
    obj.update(tamper)
    state.write_text(json.dumps(obj), "utf-8")
    assert ct.read_state(state) is None
    assert ct.main(["status", "--state", str(state)]) is None


def test_p2_1_huge_total_tokens_rejected_and_truncation_never_measured(tmp_path):
    # Exact Neon probe_c: 2,100-digit integer (<= 8,192 B response) MUST fail truthfully.
    huge_raw = b'{"totalTokens":' + b"9" * 2100 + b"}"
    assert len(huge_raw) <= ct.MAX_RESPONSE_BYTES
    state = tmp_path / "huge.json"
    res = ct.measure_count_tokens(state_path=state, mode="mock", **AUTH_ARGS, transport=lambda *_: huge_raw)
    assert res["status"] == "FAILED"
    assert res["measurement_valid"] is False
    assert res["error"] == "TOTAL_TOKENS_INVALID"
    assert "total_tokens" not in res
    assert ct.read_state(state)["status"] == "FAILED"

    # Exactly at bound+1 also fails.
    over_raw = json.dumps({"totalTokens": ct._TOTAL_TOKENS_MAX + 1}).encode("utf-8")
    state2 = tmp_path / "over.json"
    res2 = ct.measure_count_tokens(state_path=state2, mode="mock", **AUTH_ARGS, transport=lambda *_: over_raw)
    assert res2["status"] == "FAILED" and res2["error"] == "TOTAL_TOKENS_INVALID"

    # Forced truncation fallback MUST downgrade to FAILED / measurement_valid=False.
    built = ct.build_fixed_request()
    rec = ct._base_record(built, "2026-12-28T19:00:00+00:00")
    rec.update(phase="FINAL", status="MEASURED", measurement_valid=True, error="NONE",
               total_tokens=100, attempt_utc="2026-12-28T19:00:00+00:00")
    # Artificially exceed MAX_STATE_BYTES via valid allowed field size? Use small MAX_STATE_BYTES via monkeypatch.
    old_max = ct.MAX_STATE_BYTES
    try:
        ct.MAX_STATE_BYTES = 200
        safe = ct._safe_record(rec)
    finally:
        ct.MAX_STATE_BYTES = old_max
    assert safe["truncated"] is True
    assert safe["status"] == "FAILED"
    assert safe["measurement_valid"] is False
    assert safe["error"] == "INTERNAL_ERROR"


def test_p3_create_marker_oserror_returns_blocked(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise PermissionError("read-only dir")

    monkeypatch.setattr(ct, "_create_once_marker", boom)
    res = ct.measure_count_tokens(state_path=tmp_path / "ro.json", mode="mock", **AUTH_ARGS,
                                  transport=lambda *_: _ok_body(100))
    assert res["status"] == "BLOCKED"
    assert res["error"] == "STATE_CREATE_FAILED"
    assert res["calls"] == 0

