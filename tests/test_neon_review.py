"""Regression checks for the four independent f6a049d findings."""
import http.client
import io
import json
import multiprocessing
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from tenseat import neon as n, neon_budget as b


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "LEDGER", tmp_path / "ledger.db")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "authority.db")
    monkeypatch.setattr(n, "os", SimpleNamespace(environ={"GEMINI_API_KEY": "fake" * 10}))
    return b.LEDGER, b.ANCHOR


def activate():
    b.activate_once(b.RUN, 10000, n.digest("external audit fixture"))


def run(store, identity):
    store.freeze(identity, "nonce", n.fixture(), n.manifests(), deadline="2099-01-01T00:00:00Z")
    return n.dispatch(store, identity, enabled=True, verified_price=b.VERSION, cash_bound=True)


def test_no_implicit_activation(paths):
    with pytest.raises(sqlite3.OperationalError):
        b.setup(10000)
    assert not any(p.exists() for p in paths)
    with pytest.raises(ValueError):
        b.activate_once(b.RUN, 10000, "")
    activate()
    with pytest.raises(ValueError):
        b.setup(10001)
    b.reserve("id", "a", "b")
    b.setup(10000)
    assert b.report()["used"] == 4740112


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("mode", ["missing", "rollback", "empty"])
def test_history_loss(paths, index, mode, monkeypatch, tmp_path):
    activate()
    old = paths[index].read_bytes()
    calls = []

    def timeout(*_):
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr(n, "_post", timeout)
    store = n.NeonAdapter(tmp_path / "seats.db")
    assert run(store, "first") == "UNKNOWN"
    assert run(store, "second") == "BLOCKED"
    paths[index].rename(tmp_path / "lost.db")
    if mode != "missing":
        paths[index].write_bytes(old if mode == "rollback" else b"")
    with pytest.raises((sqlite3.Error, ValueError)):
        b.setup(10000)
    with pytest.raises(FileExistsError):
        activate()
    assert run(store, "third") == "BLOCKED"
    assert calls == [1]
    store.close()


def test_rollback_breach_only(paths):
    activate()
    b.reserve("a", "b", "c")
    checkpoint = b.LEDGER.read_bytes()
    b.record("a", "BREACH")
    assert b.report()["stopped"]
    b.LEDGER.write_bytes(checkpoint)
    with pytest.raises(ValueError, match="AUDIT_REQUIRED"):
        b.report()


@pytest.mark.parametrize("initial", [True, False])
def test_interrupted_commit(paths, initial, monkeypatch):
    if not initial:
        activate()
    original = b._locked

    @contextmanager
    def interrupted(path):
        with original(path) as db:
            yield db
            if path == b.LEDGER:
                # Anchor commit already durable, ledger transaction rolls back.
                raise KeyboardInterrupt()

    with monkeypatch.context() as patch:
        patch.setattr(b, "_locked", interrupted)
        with pytest.raises(KeyboardInterrupt):
            if initial:
                activate()
            else:
                b.reserve("a", "b", "c")
    with pytest.raises(FileExistsError):
        activate()
    with pytest.raises((ValueError, sqlite3.Error)):
        b.setup(10000)
    with pytest.raises((ValueError, sqlite3.Error)):
        b.reserve("new", "d", "e")


def compete(paths, barrier):
    b.LEDGER, b.ANCHOR = paths
    barrier.wait(timeout=20)
    try:
        activate()
    except FileExistsError:
        raise SystemExit(2)


def test_activation_race(paths):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(3)
    workers = [ctx.Process(target=compete, args=(paths, barrier)) for _ in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert sorted(worker.exitcode for worker in workers) == [0, 2, 2]
    b.setup(10000)


def raw(**extra):
    usage = dict(promptTokenCount=500, thoughtsTokenCount=25, candidatesTokenCount=50,
                 totalTokenCount=575, **extra)
    value = json.dumps(dict(status="COMPLETE", claims=[]))
    return json.dumps(dict(modelVersion=b.MODEL, usageMetadata=usage, candidates=[
        dict(finishReason="STOP", content=dict(parts=[dict(text=value)]))])).encode()


def held():
    result = b.report()
    assert result["used"] == 4740112
    assert result["attempts"][0]["usage_state"] in ("UNKNOWN", "BREACH")
    with pytest.raises(ValueError):
        b.reconcile("id", 2625, 0, 2625)
    assert b.report()["attempts"][0]["invoice_state"] is None


@pytest.mark.parametrize("extra", [
    dict(cachedContentTokenCount=501, toolUsePromptTokenCount=False),
    dict(cachedContentTokenCount=501), dict(cachedContentTokenCount=-1),
    dict(cachedContentTokenCount=0.0), dict(cachedContentTokenCount=False),
    dict(toolUsePromptTokenCount=False), dict(toolUsePromptTokenCount=0.0),
    dict(toolUsePromptTokenCount=1), dict(toolUsePromptTokenCount=-1),
    dict(otherTokenCount=1), dict(promptTokensDetails=None),
    dict(cacheTokensDetails=[dict(modality="TEXT", tokenCount=False)]),
    dict(toolUsePromptTokensDetails=[dict(modality="TEXT", tokenCount=1)]),
    dict(promptTokensDetails=[dict(modality="AUDIO", tokenCount=500)]),
    dict(candidatesTokensDetails=[dict(modality="TEXT", tokenCount=49)]),
    dict(promptTokensDetails=[dict(modality="TEXT", tokenCount=500.0)]),
])
def test_contradictions(paths, monkeypatch, extra):
    activate()
    monkeypatch.setattr(n, "_post", lambda *_: raw(**extra))
    store = n.NeonAdapter()
    assert run(store, "id") in ("UNKNOWN", "BREACH")
    held()
    store.close()


def test_valid_cache_is_full_price():
    data = raw(cachedContentTokenCount=500, toolUsePromptTokenCount=0,
               promptTokensDetails=[dict(modality="TEXT", tokenCount=500)],
               cacheTokensDetails=[dict(modality="TEXT", tokenCount=500)],
               candidatesTokensDetails=[dict(modality="TEXT", tokenCount=50)])
    assert n.meter(n.parse(data)) == (500, 25, 50, 2625)


@pytest.mark.parametrize("mode", ["exact", "short", "duplicate", "negative", "absent",
                                  "chunked", "conflict", "missing_crlf", "broken_chunk"])
def test_real_http_response(paths, monkeypatch, mode):
    activate()
    data = raw()
    length = b"Content-Length: %d\r\n" % len(data)
    chunked = b"Transfer-Encoding: chunked\r\n"
    headers = {"exact": length, "short": b"Content-Length: %d\r\n" % (len(data) + 100),
               "duplicate": length * 2, "negative": b"Content-Length: -1\r\n",
               "absent": b"", "conflict": length + chunked}.get(mode, chunked)
    if headers == chunked:
        data = b"%x\r\n" % len(data) + data + b"\r\n0\r\n\r\n"
        if mode == "missing_crlf":
            data = data[:-2]
        if mode == "broken_chunk":
            data = data[:-7] + b"xx0\r\n\r\n"

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *_):
            pass

        def set_debuglevel(self, *_):
            pass

        def close(self):
            pass

        def getresponse(self):
            stream = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n" + data)
            response = self.response_class(SimpleNamespace(makefile=lambda *_: stream))
            response.begin()
            return response

    monkeypatch.setattr(n.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(n, "ssl", SimpleNamespace(PROTOCOL_TLS_CLIENT=1,
                        SSLContext=lambda *_: SimpleNamespace(load_default_certs=lambda: None)))
    store = n.NeonAdapter()
    state = run(store, "id")
    if mode in ("exact", "chunked"):
        assert state == "SEALED_AWAITING_INVOICE"
        assert b.reconcile("id", 2625, 0, 2625) == "VERIFIED"
    else:
        assert state == "UNKNOWN"
        held()
    store.close()


def deliver(monkeypatch, data, status):
    # Exercise the real HTTPSConnection.request/getresponse and response_class
    # selection. Only TLS context creation and the underlying socket are fakes.
    messages = []
    wire = status + b"Content-Length: %d\r\n\r\n" % len(data) + data

    class Socket:
        def sendall(self, chunk):
            messages.append(chunk)

        def makefile(self, *_):
            return io.BytesIO(wire)

        def close(self):
            pass

    def connect(conn):
        conn.sock = Socket()

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", connect)
    context = SimpleNamespace(load_default_certs=lambda: None, verify_mode=2, check_hostname=True)
    monkeypatch.setattr(n, "ssl", SimpleNamespace(PROTOCOL_TLS_CLIENT=1, SSLContext=lambda *_: context))
    return messages


@pytest.mark.parametrize("status", [
    b"HTTP/1.1 +200 OK\r\n", b"HTTP/1.nonsense 200 OK\r\n",
    b"HTTP/1.1 0200 OK\r\n", b"HTTP/1.1 2_00 OK\r\n", b"HTTP/1.1\t200 OK\r\n",
    b"HTTP/1.1 200 OK\n", b"HTTP/1.1 200 \x00\r\n", b"HTTP/1.1 200\r\n",
    b"HTTP/1.1 200 " + b"x" * 8192 + b"\r\n", b"HTTP/1.0 200 OK\r\n",
    b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\n", b"HTTP/1.1 302 Found\r\n",
])
def test_status_before_normalization(paths, monkeypatch, status):
    activate()
    messages = deliver(monkeypatch, raw(), status)
    store = n.NeonAdapter()
    assert run(store, "id") == "UNKNOWN"
    assert b"".join(messages).count(b"POST /") == 1
    held()
    store.close()


@pytest.mark.parametrize("extra", [
    {"functionResponse": {"name": "unexpected", "response": {}}},
    {"codeExecutionResult": {"outcome": "OUTCOME_OK", "output": "unexpected"}},
    {"functionCall": {}}, {"executableCode": {"code": "unexpected"}},
    {"inlineData": {}}, {"fileData": {}}, {"unknown": None}, {"text": None},
    {"thought": True}, {"thought": 0}, {"thought": None}, {"thoughtSignature": []},
])
def test_mixed_part_never_settles(paths, monkeypatch, extra):
    activate()
    body = n.parse(raw())
    body["candidates"][0]["content"]["parts"][0].update(extra)
    messages = deliver(monkeypatch, json.dumps(body).encode(), b"HTTP/1.1 200 OK\r\n")
    store = n.NeonAdapter()
    assert run(store, "id") == "UNKNOWN"
    assert b"".join(messages).count(b"POST /") == 1
    held()
    gpt = store.bundles("id")["gpt"]
    result = store.import_record("id", "gpt", dict(nonce="nonce", request_hash=n.digest(gpt),
                                 output={"status": "COMPLETE", "claims": []}), n.now())
    assert result["seats"]["gemini"]["status"] == "UNKNOWN"
    store.close()


@pytest.mark.parametrize("status", [b"HTTP/1.1 200 OK\r\n", b"HTTP/1.1 200 \r\n"])
def test_signed_final_text(paths, monkeypatch, status):
    activate()
    body = n.parse(raw())
    content = body["candidates"][0]["content"]
    content["role"] = "model"
    content["parts"][0].update(thought=False, thoughtSignature="YWJj")
    messages = deliver(monkeypatch, json.dumps(body).encode(), status)
    store = n.NeonAdapter()
    assert run(store, "id") == "SEALED_AWAITING_INVOICE"
    assert b"".join(messages).count(b"POST /") == 1
    assert b.reconcile("id", 2625, 0, 2625) == "VERIFIED"
    store.close()


def test_duplicate_price(paths, tmp_path, monkeypatch):
    price = b.PRICE.read_text("utf8")
    monkeypatch.setattr(b, "PRICE", tmp_path / "ambiguous.json")
    b.PRICE.write_text(price.replace("{", '{"input_micro_usd":999,', 1), "utf8")
    with pytest.raises(ValueError, match="DUPLICATE"):
        activate()
    assert not any(p.exists() for p in paths)


@pytest.mark.parametrize("fake_key", [
    "AQ.fake_period-key_1234567890",
    "opaque.key.part-1234567890",
    "AIzaFake_legacy-key_1234567890",
    "a" * 19 + ".",
    "AQ." + "k" * 253,
    "a" * 20,
])
def test_opaque_period_key_reaches_mock_transport(paths, monkeypatch, fake_key, capsys):
    activate()
    monkeypatch.setattr(n, "os", SimpleNamespace(environ={"GEMINI_API_KEY": fake_key}))
    messages = deliver(monkeypatch, raw(), b"HTTP/1.1 200 OK\r\n")
    store = n.NeonAdapter()
    assert run(store, "id") == "SEALED_AWAITING_INVOICE"
    sent = b"".join(messages)
    assert sent.count(b"POST /v1beta/models/gemini-4-neon:generateContent ") == 1
    assert (b"x-goog-api-key: " + fake_key.encode("ascii") + b"\r\n") in sent
    body = sent.split(b"\r\n\r\n", 1)[1]
    assert fake_key.encode("ascii") not in body
    assert fake_key not in str(capsys.readouterr())
    assert b.report()["used"] == 4740112
    assert b.reconcile("id", 2625, 0, 2625) == "VERIFIED"
    store.close()


def test_period_key_echo_in_output_is_rejected(paths, monkeypatch, capsys):
    fake_key = "AQ.fake_echo-key_1234567890"
    activate()
    monkeypatch.setattr(n, "os", SimpleNamespace(environ={"GEMINI_API_KEY": fake_key}))
    body = n.parse(raw())
    body["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"echo": fake_key})
    messages = deliver(monkeypatch, json.dumps(body).encode(), b"HTTP/1.1 200 OK\r\n")
    store = n.NeonAdapter()
    assert run(store, "id") == "UNKNOWN"
    assert b"".join(messages).count(b"POST /") == 1
    assert fake_key not in str(capsys.readouterr())
    held()
    store.close()


@pytest.mark.parametrize("bad_key", [
    "",
    "a" * 19,
    "a" * 18 + ".",
    "AQ." + "k" * 254,
    "AQ.fake_key_1234567890\r\n",
    "AQ.fake_key_1234567890\n",
    "AQ.fake_key\r\nX-Evil: 1_12345",
    "AQ.fake_key\r123456789012",
    "AQ.fake_key 123456789012",
    "AQ.fake_key\t123456789012",
    "AQ.fake_key\x00123456789012",
    "AQ.fake_key\x7f123456789012",
    " AQ.fake_key_1234567890",
    "AQ.fake_key_1234567890 ",
    '"AQ.fake_key_1234567890"',
    "$(bad.key_123456789012)",
    "AQ.fake;key_123456789012",
    "AQ.fake_key_\u00e923456789012",
    "GEMINI_API_KEY=AQ.fake_1234",
    "AQ.fake_key_1234567890:foo",
    "AQ.fake_key_1234567890/bar",
    "AQ.fake_key_1234567890\\bar",
])
def test_malformed_keys_blocked_zero_post(paths, monkeypatch, bad_key):
    activate()
    monkeypatch.setattr(n, "os", SimpleNamespace(environ={"GEMINI_API_KEY": bad_key}))
    calls = []
    monkeypatch.setattr(n, "_post", lambda *_: calls.append(1))
    store = n.NeonAdapter()
    assert run(store, "id") == "BLOCKED"
    assert calls == []
    assert b.report()["used"] == 10000
    assert not b.report()["attempts"]
    store.close()
