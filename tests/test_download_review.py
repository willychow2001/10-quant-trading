"""Adversarial regressions for independent review F1–F5 and M1–M6."""
import json
from datetime import timezone, timedelta

import pytest

from tenseat.research import download as dl
from test_download import setup, Response, URL


def test_f1_unrelated_blank_acceptance(tmp_path):
    c, _, _ = setup(tmp_path, [])
    data = dict(form=["UPLOAD", "10-K"], reportDate=["", "2025-12-31"],
                acceptanceDateTime=["", "2026-01-02T17:00:00Z"],
                accessionNumber=["", "x"], primaryDocument=["", "x.htm"])
    assert len(c.rows(data, {}, "10-K")) == 1
    data["acceptanceDateTime"][1] = ""
    with pytest.raises(ValueError):
        c.rows(data, {}, "10-K")


@pytest.mark.parametrize("period", ["", "2026-1-01", "2026-02-30"])
def test_m2_invalid_period(period):
    with pytest.raises(ValueError):
        dl.Collector.select([dict(form="10-K", reportDate=period, acceptanceDateTime="2026-01-02T17:00:00Z")], "10-K")


@pytest.mark.parametrize("suffix", ["\n", "\r\nX", "\t/b", "?", "#"])
def test_f4_url_controls(suffix):
    with pytest.raises(ValueError):
        dl.safe_url(URL + suffix)


@pytest.mark.parametrize("authority", ["@www.sec.gov", ":@www.sec.gov", "www.sec.gov:0443"])
def test_f4_empty_auth(authority):
    with pytest.raises(ValueError):
        dl.safe_url("https://" + authority + "/a")


def test_f4_missing_location(tmp_path):
    c, clock, calls = setup(tmp_path, [Response(302)] * 6)
    with pytest.raises(dl.Stop, match="INVALID_REDIRECT"):
        c.get(URL)
    assert len(calls) == 1 and clock() == 0


@pytest.mark.parametrize("metadata", ["{", "{}", "[]", '{"source":1}'])
def test_f3_bad_cache_metadata(tmp_path, metadata):
    c, _, calls = setup(tmp_path, [Response(), Response(body=b"replacement")])
    c.get(URL)
    (c.cache / (dl.sha(URL.encode()) + ".json")).write_text(metadata)
    assert c.get(URL)[0] == b"replacement" and len(calls) == 2


def test_f3_atomic_commit_order(tmp_path, monkeypatch):
    c, _, _ = setup(tmp_path, [Response()])
    from pathlib import Path
    original = Path.replace
    targets = []

    def replace(path, target):
        targets.append(target.suffix)
        assert path.suffix == ".tmp"
        return original(path, target)

    monkeypatch.setattr(Path, "replace", replace)
    c.get(URL)
    assert targets.index(".raw") < targets.index(".json", targets.index(".raw"))


def test_f2_time_whitespace_and_invalid_bytes(monkeypatch):
    import zoneinfo
    monkeypatch.setattr(zoneinfo, "ZoneInfo", lambda _: timezone(timedelta(hours=-5)))
    assert dl.time_status(b"<div>Accepted</div><div>2026-01-02 12:00:00\n </div>", "2026-01-02T17:00:00Z") == "CROSSCHECKED_ACCEPTANCE"
    for raw in (b"\xa0", b"<div>Accepted</div><div>2026-01-02</div>",
                b"<div>Accepted</div><div>2026-01-02 12:00:00+02:00</div>"):
        assert dl.time_status(raw, "2026-01-02T17:00:00Z") == "TIME_UNVERIFIED"


def test_m3_retry_at_cap_no_sleep(tmp_path):
    c, clock, _ = setup(tmp_path, [Response(503)])
    c.max_requests = 1
    with pytest.raises(dl.Stop, match="HTTP_CAP"):
        c.get(URL)
    assert clock() == 0


def test_m4_encoding_no_body(tmp_path):
    response = Response(headers={"Content-Encoding": "gzip"})
    c, _, _ = setup(tmp_path, [response])
    with pytest.raises(dl.Stop, match="UNSUPPORTED_ENCODING"):
        c.get(URL)
    assert response.body == b"hello" and c.bytes == 0


@pytest.fixture
def frozen(tmp_path, monkeypatch, request):
    import zoneinfo
    monkeypatch.setattr(zoneinfo, "ZoneInfo", lambda _: timezone(timedelta(hours=-5)))
    responses = []
    body = b"<html><h1>Item 1. Business</h1><p>" + b"Invented evidence. " * 10 + b"</p></html>"
    for _, cik, form in dl.COMPANIES:
        data = {"filings": {"recent": dict(form=[form] * 2,
            accessionNumber=[cik + "-26-000001", cik + "-25-000001"],
            reportDate=["2025-12-31", "2024-12-31"],
            acceptanceDateTime=["2026-01-02T17:00:00Z", "2025-01-02T17:00:00Z"],
            primaryDocument=[getattr(request, "param", "annual.htm")] * 2), "files": []}}
        responses.append(Response(body=json.dumps(data).encode()))
        for year in (2026, 2025):
            responses += [Response(body=body), Response(body=f'<div>Accepted</div><div>{year}-01-02 12:00:00</div>'.encode())]
    c, _, _ = setup(tmp_path, responses)
    state = c.collect()
    assert state["status"] == "PASSED"  # Only the explicitly injected test timezone.
    assert dl.replay(c.path)["files"] == 6
    return c, state


@pytest.mark.parametrize("frozen", ["annual.HTM"], indirect=True)
def test_m1_uppercase_document(frozen):
    assert frozen[1]["status"] == "PASSED"


@pytest.mark.parametrize("defect", ["empty_files", "empty_evidence", "short_evidence", "cutoff", "pit", "index_url", "index_time", "missing_metadata", "submissions_url"])
def test_f5_reject_forged_replay(frozen, defect):
    c, state = frozen
    entry = state["files"][0]
    if defect == "empty_files":
        state["files"] = []
    elif defect == "empty_evidence":
        entry["evidence"] = []
    elif defect == "short_evidence":
        entry["evidence"][0]["text"] = "short"
    elif defect == "cutoff":
        state["cutoff"] = "2000-01-01T00:00:00Z"
    elif defect == "pit":
        state["historical_PIT"] = True
    elif defect == "index_url":
        entry["index_source"] = entry["source"]
    elif defect == "submissions_url":
        entry["submissions_source"] = entry["source"]
    elif defect == "missing_metadata":
        (c.cache / (dl.sha(entry["source"]["source"].encode()) + ".json")).unlink()
    elif defect == "index_time":
        source = entry["index_source"]
        key = dl.sha(source["source"].encode())
        bad = b"<div>Accepted</div><div>2026-01-02 11:00:00</div>"
        source["hash"] = dl.sha(bad)
        (c.cache / (key + ".raw")).write_bytes(bad)
        (c.cache / (key + ".json")).write_text(json.dumps(source))
    c.path.write_text(json.dumps(state))
    with pytest.raises((ValueError, OSError)):
        dl.replay(c.path)


def test_missing_timezone_explicit(monkeypatch):
    import zoneinfo
    def missing(_):
        raise zoneinfo.ZoneInfoNotFoundError("test")
    monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
    assert dl.time_status(b"<div>Accepted</div><div>2026-01-02 12:00:00</div>", "2026-01-02T17:00:00Z") == "TIME_UNVERIFIED"


def test_f2_bad_index_encoding_does_not_abort(frozen):
    c, state = frozen
    source = state["files"][0]["index_source"]
    key = dl.sha(source["source"].encode())
    source["hash"] = dl.sha(b"\xa0")
    (c.cache / (key + ".raw")).write_bytes(b"\xa0")
    (c.cache / (key + ".json")).write_text(json.dumps(source))
    c.state["files"] = []
    result = c.collect()
    assert len(result["files"]) == 6 and result["status"] == "NOT_PASSED"
    assert result["files"][0]["time_status"] == "TIME_UNVERIFIED"


def test_m5_parser_wall_timeout_is_stop(frozen, monkeypatch):
    c, _ = frozen
    def timeout(*args, **kwargs):
        c.clock.value += 1200
        raise ValueError("PARTIAL_PARSE: parser deadline")
    monkeypatch.setattr(dl, "parse", timeout)
    result = c.collect()
    assert result["status"] == "STOPPED" and result["stop_reason"] == "WALL_CLOCK_CAP"
