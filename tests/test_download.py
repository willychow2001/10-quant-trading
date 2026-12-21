"""Injected transport and fake monotonic time; no external requests."""
import json

import pytest

from tenseat.research.download import Collector, Stop, safe_url, COMPANIES, sha, replay

URL = "https://www.sec.gov/Archives/test.html"


class Clock:
    value = 0

    def __call__(self):
        return self.value

    def sleep(self, delay):
        self.value += delay


class Response:
    def __init__(self, status=200, body=b"hello", headers=None):
        self.status, self.body, self.headers = status, body, headers or {}
        self.closed = False

    def read(self, n, timeout):
        chunk, self.body = self.body[:n], self.body[n:]
        return chunk

    def close(self):
        self.closed = True


def setup(tmp_path, responses):
    clock, calls = Clock(), []

    def transport(url, agent, timeout):
        calls.append((clock(), url, timeout))
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    collector = Collector(tmp_path, "offline-test", transport, clock, clock.sleep,
                          lambda: "2026-12-21T00:00:00+00:00")
    return collector, clock, calls


@pytest.mark.parametrize("status", [403, 429])
def test_immediate_stop(tmp_path, status):
    response = Response(status)
    collector, _, calls = setup(tmp_path, [response])
    with pytest.raises(Stop, match=str(status)):
        collector.get(URL)
    assert len(calls) == 1 and response.body == b"hello" and response.closed


def test_shared_spacing_redirect_retry_cache(tmp_path):
    collector, _, calls = setup(tmp_path, [Response(302, headers={"Location": "https://data.sec.gov/test"}),
                                        Response(503), Response()])
    first = collector.get(URL)
    assert collector.get(URL) == first
    assert [c[0] for c in calls] == [0, 30, 60]
    assert collector.requests == 3 and collector.bytes == 15
    assert all(0 < c[2] <= 15 for c in calls)


def test_corrupt_cache_refetched(tmp_path):
    collector, _, calls = setup(tmp_path, [Response(), Response(body=b"new")])
    collector.get(URL)
    (collector.cache / (sha(URL.encode()) + ".raw")).write_bytes(b"bad")
    assert collector.get(URL)[0] == b"new"
    assert len(calls) == 2


@pytest.mark.parametrize("url", ["http://www.sec.gov/a", "https://sec.gov/a", "https://www.sec.gov.evil/a",
    "https://www.sec.gov:444/a", "https://user@www.sec.gov/a", "https://www.sec.gov/../a",
    "https://www.sec.gov/%2e/a", "https://www.sec.gov/a?x=1", "https://www.sec.gov/a#frag"])
def test_allowlist(url):
    with pytest.raises(ValueError):
        safe_url(url)


def test_unsafe_redirect_no_follow(tmp_path):
    collector, _, calls = setup(tmp_path, [Response(302, headers={"location": "https://evil.example/a"})])
    with pytest.raises(ValueError):
        collector.get(URL)
    assert len(calls) == 1


def test_retry_limit(tmp_path):
    collector, _, calls = setup(tmp_path, [TimeoutError(), Response(500), OSError()])
    with pytest.raises(Stop, match="RETRY_EXHAUSTED"):
        collector.get(URL)
    assert [c[0] for c in calls] == [0, 30, 90]


@pytest.mark.parametrize("cap,reason", [("max_requests", "HTTP_CAP"), ("max_bytes", "BYTE_CAP")])
def test_caps(tmp_path, cap, reason):
    collector, _, calls = setup(tmp_path, [Response(body=b"12345678")])
    setattr(collector, cap, 0)
    with pytest.raises(Stop, match=reason):
        collector.get(URL)
    assert not calls


def test_stream_cap_and_persist(tmp_path):
    response = Response(body=b"123456789")
    collector, _, _ = setup(tmp_path, [response])
    collector.max_bytes = 5
    with pytest.raises(Stop, match="BYTE_CAP"):
        collector.get(URL)
    assert collector.bytes == 5 and response.body == b"6789"
    assert json.loads(collector.path.read_text())["downloaded_bytes"] == 5


def test_wall_cap_during_spacing(tmp_path):
    collector, clock, calls = setup(tmp_path, [Response()])
    collector.duration = 20
    collector.get(URL)
    with pytest.raises(Stop, match="WALL_CLOCK_CAP"):
        collector.get("https://data.sec.gov/other")
    assert clock() == 20 and len(calls) == 1


def test_stop_state(tmp_path):
    collector, _, calls = setup(tmp_path, [Response(429)])
    result = collector.collect()
    assert result["status"] == "STOPPED" and result["stop_reason"] == "HTTP_429"
    assert json.loads(collector.path.read_text())["status"] == "STOPPED"
    assert len(calls) == 1


def test_selection_cutoff_periods_and_amendments(tmp_path):
    collector, _, _ = setup(tmp_path, [])
    data = {"form": ["10-K", "10-K/A", "10-K", "10-K"],
            "reportDate": ["2025-12-31", "2025-12-31", "2024-12-31", "2026-12-31"],
            "acceptanceDateTime": ["2026-01-01T00:00:00Z"] * 3 + ["2027-01-01T00:00:00Z"],
            "accessionNumber": ["x"] * 4, "primaryDocument": ["x.htm"] * 4}
    rows = collector.rows(data, {})
    assert len(rows) == 3
    assert [r["reportDate"] for r in collector.select(rows, "10-K")] == ["2025-12-31", "2024-12-31"]


def test_six_synthetic_documents_and_cached_replay(tmp_path):
    responses = []
    body = b"<html><body><h1>Item 1. Business</h1><p>" + b"Invented offline business evidence. " * 5 + b"</p></body></html>"
    for _, cik, form in COMPANIES:
        data = {"filings": {"recent": {"form": [form] * 2,
            "accessionNumber": [cik + "-26-000001", cik + "-25-000001"],
            "reportDate": ["2025-12-31", "2024-12-31"],
            "acceptanceDateTime": ["2026-01-02T17:00:00Z", "2025-01-02T17:00:00Z"],
            "primaryDocument": ["annual.htm"] * 2}, "files": []}}
        responses.append(Response(body=json.dumps(data).encode()))
        for year in (2026, 2025):
            responses += [Response(body=body), Response(body=(f'<div>Accepted</div><div>{year}-01-02 12:00:00</div>').encode())]
    collector, _, calls = setup(tmp_path, responses)
    result = collector.collect()
    # Windows without installed IANA timezone data truthfully cannot cross-check.
    assert result["status"] in ("PASSED", "NOT_PASSED")
    assert len(result["files"]) == 6 and len(calls) == 15
    assert [f["parse_status"] for f in result["files"]] == ["PASSED"] * 4 + ["UNSUPPORTED"] * 2
    assert all(f["source"]["hash"] == sha(body) for f in result["files"])
    second, _, second_calls = setup(tmp_path, [])
    replay = second.collect()
    assert not second_calls and replay["files"] == result["files"]
    from tenseat.research.download import replay as verify
    assert verify(collector.path)["status"] == "REPLAY_CONSISTENT"
    source = result["files"][0]["source"]
    (collector.cache / (sha(source["source"].encode()) + ".raw")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify(collector.path)


def test_redirect_limit_and_request_cap(tmp_path):
    collector, _, calls = setup(tmp_path, [Response(302, headers={"location": URL}) for _ in range(6)])
    with pytest.raises(Stop, match="REDIRECT_LIMIT"):
        collector.get(URL)
    assert len(calls) == 6
    collector.max_requests = 6
    with pytest.raises(Stop, match="HTTP_CAP"):
        collector.get(URL)
    assert len(calls) == 6


def test_body_deadline_persists_bytes(tmp_path):
    collector, clock, calls = setup(tmp_path, [])

    class Slow(Response):
        def read(self, n, timeout):
            clock.value += timeout
            return b"x"

    collector.transport = lambda *args: Slow()
    collector.duration = 1
    with pytest.raises(Stop, match="WALL_CLOCK_CAP"):
        collector.get(URL)
    assert collector.bytes == 1
    assert json.loads(collector.path.read_text())["downloaded_bytes"] == 1
