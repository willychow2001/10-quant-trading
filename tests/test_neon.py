import json
from email.message import Message
import multiprocessing
import sqlite3
from types import SimpleNamespace

import pytest

from tenseat import neon as n, neon_budget as b
from tenseat.subscription import Adapter

KEY = "synthetic_secret_1234567890"
END = "2099-01-01T00:00:00Z"
AUTH = dict(enabled=True, verified_price=b.VERSION, cash_bound=True)


def reply():
    return {"modelVersion": b.MODEL,
            "usageMetadata": {"promptTokenCount": 39, "thoughtsTokenCount": 19,
                              "candidatesTokenCount": 2, "totalTokenCount": 60},
            "candidates": [{"finishReason": "STOP", "content": {
                "parts": [{"text": '{"status":"COMPLETE","claims":[]}'}]}}]}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "LEDGER", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(b, "ANCHOR", tmp_path / "authority.sqlite")
    return b.LEDGER


def provision(prior):
    b.activate_once(b.RUN, prior, n.digest("offline-test-only"))
    b.setup(prior)


@pytest.fixture
def desk(ledger, tmp_path, monkeypatch):
    provision(10000)
    store = n.NeonAdapter(tmp_path / "seat.db")
    store.freeze("id", "nonce", n.fixture(), n.manifests(), deadline=END)
    calls = []
    monkeypatch.setattr(n, "os", SimpleNamespace(environ={"GEMINI_API_KEY": KEY}))

    def post(data, key):
        calls.append(data)
        assert key == KEY
        assert b.report()["used"] == 10000 + b.HOLD
        return json.dumps(reply()).encode()

    monkeypatch.setattr(n, "_post", post)
    yield store, calls
    store.close()


def test_disabled(desk, monkeypatch, tmp_path):
    store, calls = desk
    assert n.dispatch(store, "id") == "DISABLED"
    for k, v in (("enabled", 1), ("cash_bound", False), ("verified_price", "old")):
        n.dispatch(store, "id", **{**AUTH, k: v})
    with monkeypatch.context() as m:
        m.setattr(b, "PRICE", tmp_path / "missing")
        n.dispatch(store, "id", **AUTH)
        b.PRICE.write_text("{}")
        n.dispatch(store, "id", **AUTH)
    for key in ("", KEY + "\r\n"):
        n.os.environ["GEMINI_API_KEY"] = key
        assert n.dispatch(store, "id", **AUTH) == "BLOCKED"
    assert calls == [] and not b.report()["attempts"]


def test_bound_and_blind(desk, tmp_path):
    store, calls = desk
    assert n.dispatch(store, "id", **AUTH) == "SEALED_AWAITING_INVOICE"
    assert len(calls) == 1 and KEY.encode() not in calls[0]
    body = json.loads(calls[0])
    assert set(body) == {"contents", "generationConfig"}
    assert body["generationConfig"] == {"candidateCount": 1, "maxOutputTokens": 512,
        "thinkingConfig": {"thinkingLevel": "LOW"}, "responseMimeType": "application/json"}
    assert "SEC-delta" not in str(body)
    assert store.report("id")["seats"]["gemini"] == {"status": "SEALED_NOT_REVEALED"}
    bundle = store.bundles("id")["gpt"]
    result = store.import_record("id", "gpt", {"nonce": "nonce", "request_hash": n.digest(bundle),
        "output": {"status": "COMPLETE", "claims": []}}, n.now())
    assert (result["coverage"], result["decision"], result["revealed_in_m1"]) == ("2/10", "REVIEW", 0)
    assert result["seats"]["gemini"]["status"] == "VALID"
    [entry] = b.report()["attempts"]
    assert entry["wire_hash"] == n.digest(calls[0])
    assert entry["gross"] == 432 and entry["actual_cash"] is None
    assert b.report()["used"] == b.HOLD + 10000
    assert b.reconcile("id", 432, 32, 410) == "VERIFIED"
    assert b.report()["used"] == 10410
    with pytest.raises(sqlite3.IntegrityError):
        b.reconcile("id", 432, 432, 0)
    second = n.NeonAdapter(tmp_path / "copy.db")
    second.freeze("id", "different", n.fixture(), n.manifests(), deadline=END)
    assert n.dispatch(second, "id", **AUTH) == "BLOCKED"
    second.close()
    n.dispatch(store, "id", **AUTH)
    assert len(calls) == 1


@pytest.mark.parametrize("change", [
    {"thoughtsTokenCount": None}, {"promptTokenCount": False}, {"totalTokenCount": 41},
    {"thoughtsTokenCount": 511, "totalTokenCount": 552}, {"serviceTier": "priority"},
    {"promptTokenCount": b.CONTEXT, "totalTokenCount": b.CONTEXT+21},
    {"toolUsePromptTokenCount": 1}, {"candidatesTokenCount": -1}])
def test_bad_usage(desk, monkeypatch, change):
    store, _ = desk
    raw = reply()
    raw["usageMetadata"].update(change)
    monkeypatch.setattr(n, "_post", lambda *_: json.dumps(raw))
    assert n.dispatch(store, "id", **AUTH) in ("BREACH", "UNKNOWN")
    assert b.report()["used"] == b.HOLD + 10000
    with pytest.raises(ValueError):
        b.reconcile("id", 432, 0, 432)


@pytest.mark.parametrize("bill", [(431, 0, 432), (432, 433, 0), (432, 0, 0),
                                  (432, 0, 649), (432, None, 432)])
def test_invoice_breach(desk, bill):
    n.dispatch(desk[0], "id", **AUTH)
    assert b.reconcile("id", *bill) == "BREACH"
    assert b.report()["stopped"]


@pytest.mark.parametrize("failure", ["timeout", "crash", "echo", "bad_json", "missing", "model"])
def test_ambiguity(desk, monkeypatch, failure, tmp_path, capsys):
    store, calls = desk

    def broken(*_):
        calls.append(1)
        if failure == "timeout":
            raise TimeoutError(KEY)
        if failure == "crash":
            raise KeyboardInterrupt()
        if failure == "bad_json":
            return b'{"x":0,"x":1}'
        data = reply()
        if failure == "echo":
            data["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"echo": KEY})
        if failure == "missing":
            del data["usageMetadata"]
        if failure == "model":
            data["modelVersion"] = "other"
        return json.dumps(data)

    monkeypatch.setattr(n, "_post", broken)
    if failure == "crash":
        with pytest.raises(KeyboardInterrupt):
            n.dispatch(store, "id", **AUTH)
    else:
        assert n.dispatch(store, "id", **AUTH) in ("BREACH", "UNKNOWN")
    store.close()
    reopened = n.NeonAdapter(tmp_path / "seat.db")
    n.dispatch(reopened, "id", **AUTH)
    reopened.recover("id", n.now())
    reopened.close()
    assert len(calls) == 1 and b.report()["used"] == 10000 + b.HOLD
    assert b.report()["stopped"] == (failure == "model")
    assert KEY not in str(capsys.readouterr())
    assert all(KEY.encode() not in f.read_bytes() for f in tmp_path.iterdir() if f.is_file())


def test_boundary(ledger):
    with pytest.raises(sqlite3.OperationalError):
        b.reserve("x", "y", "z")
    assert not ledger.exists()
    with pytest.raises(ValueError):
        b.setup(9999)
    provision(b.LIMIT - b.HOLD)
    with pytest.raises(FileExistsError):
        provision(10000)
    b.reserve("x", "y", "z")
    assert b.report()["used"] == b.LIMIT
    with pytest.raises(ValueError):
        b.reserve("a", "b", "c")
    with pytest.raises(sqlite3.IntegrityError), b.transaction() as db:
        db.execute("UPDATE policy SET prior=10000")


def compete(path, i, barrier):
    b.LEDGER = path
    b.ANCHOR = path.with_name("authority.sqlite")
    barrier.wait(timeout=20)
    try:
        b.reserve(str(i), str(i), str(i))
    except ValueError:
        pass


def test_race(ledger):
    provision(10000)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(3)
    workers = [ctx.Process(target=compete, args=(ledger, i, barrier)) for i in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert worker.exitcode == 0
    assert len(b.report()["attempts"]) == 1


def test_controls(desk):
    store, calls = desk
    bad = n.manifests()
    bad["gemini"]["parameters"]["candidateCount"] = True
    with pytest.raises(ValueError):
        store.freeze("other", "n", n.fixture(), bad, deadline=END)
    with pytest.raises(ValueError):
        Adapter().freeze("other", "n", n.fixture(), n.manifests(), deadline=END)
    with pytest.raises(ValueError):
        n.wire({"text": "x"*32000})
    raw = reply()
    raw["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"text": "x"*8000})
    with pytest.raises(ValueError):
        n.output(raw, KEY)
    assert not calls


def test_one_micro_over(ledger):
    provision(b.LIMIT - b.HOLD + 1)
    with pytest.raises(ValueError):
        b.reserve("x", "y", "z")
    assert not b.report()["attempts"]


def test_restart_and_next_charge(desk):
    store, calls = desk
    assert n.dispatch(store, "id", **AUTH) == "SEALED_AWAITING_INVOICE"
    store.freeze("second", "n2", n.fixture(), n.manifests(), deadline=END)
    assert n.dispatch(store, "second", **AUTH) == "BLOCKED"
    assert len(calls) == 1
    assert b.reconcile("id", 432, 0, 432) == "VERIFIED"
    b.reserve("third", "y", "z")
    assert b.report()["used"] == 10432 + b.HOLD


@pytest.mark.parametrize("status", [302, 500, 200])
def test_transport(monkeypatch, status):
    events = []

    class Fake:
        def __init__(self, host, **kwargs):
            assert host == "generativelanguage.googleapis.com"
            self.status = status
            self.headers = Message()
            self.headers["Content-Length"] = "65537"

        def set_debuglevel(self, level):
            assert level == 0

        def request(self, method, path, data, headers):
            assert method == "POST" and path == "/v1beta/models/gemini-4-neon:generateContent"
            assert headers["x-goog-api-key"] == KEY
            events.append(path)

        def getresponse(self):
            return self

        def read(self, count):
            return b"x"*count

        def close(self):
            events.append("close")

    monkeypatch.setattr(n.http.client, "HTTPSConnection", Fake)
    monkeypatch.setattr(n.ssl, "SSLContext", lambda *_: SimpleNamespace(load_default_certs=lambda: None))
    with pytest.raises(ValueError):
        n._post(b"{}", KEY)
    assert len(events) == 2
