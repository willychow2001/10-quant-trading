"""Offline Gates A/B: adversarial evidence, persistent jobs and M1 isolation."""
import copy
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest

from tenseat.research.common import canonical, digest
from tenseat.research.evidence import acceptance, comparison, effective, eligible, ingest, join_fact
from tenseat.research.parser import MAX_BYTES, parse
from tenseat.research.runner import Research, dependency_closure
from tenseat.research.seats import FakeTransport, request, validate
from tenseat.research.store import ResearchStore

FIXTURES = Path(__file__).parents[1] / "tenseat/research/fixtures"
CUTOFF = "2026-01-06T21:30:00Z"
NOW = "2026-01-06T21:30:01Z"
DEADLINE = "2026-01-06T21:35:00Z"


def fixture(name):
    return (FIXTURES / (name + ".html")).read_bytes(), json.loads((FIXTURES / (name + ".json")).read_text())


@pytest.fixture(scope="module")
def artifacts():
    return [ingest(*fixture(name)) for name in ("prior", "current", "amendment")]


@pytest.fixture
def round_(tmp_path, artifacts):
    store = ResearchStore(str(tmp_path / "research.db"))
    keys = [store.artifact(artifact, fixture(name)[0]) for artifact, name in zip(artifacts, ("prior", "current", "amendment"))]
    research = Research(store)
    research.freeze("r", *keys[:2], CUTOFF, DEADLINE, CUTOFF, current_amendments=[keys[2]])
    yield research, store, keys
    store.close()


def test_raw_and_normalized_spans(artifacts):
    for artifact, name in zip(artifacts, ("prior", "current", "amendment")):
        source = fixture(name)[0].decode()
        assert digest(source.encode()) == artifact["raw_hash"]
        for span in artifact["spans"].values():
            assert source[span["start"]:span["end"]] == span["raw"]
            assert digest({k: v for k, v in span.items() if k != "id"}) == span["id"]
    assert artifacts[0]["spans"]["1"]["id"] != artifacts[1]["spans"]["1"]["id"]
    assert artifacts[0]["family"] == artifacts[1]["family"] == artifacts[2]["family"]


@pytest.mark.parametrize("raw,reason", [
    (b'<html><!ENTITY x SYSTEM "file:///secret"><body>Item 1. &x;</body></html>', "DTD"),
    (b'<html><!DOCTYPE x><body>Item 1. hello</body></html>', "DTD"),
    (b"<html><body><p>no heading</p></body></html>", "PARTIAL_PARSE"),
    (b"<html><body><p>Item 1. toc</p><p>Item 1. body</p></body></html>", "repeated"),
    (b"<html><body><p>Item 1. truncated", "incomplete"),
    (b"<html><body><p hidden>Item 1. hidden</p></body></html>", "hidden"),
    (b"<html>" + b"<div>" * 129 + b"</html>", "Depth"),
    (b"x" * (MAX_BYTES + 1), "Byte"),
    (b"<html>\xff</html>", "decode"),
    (b"<html>" + b"<br>" * 50_001 + b"</html>", "Node"),
], ids=["entity", "doctype", "no-item", "toc", "truncated", "hidden", "depth", "bytes", "utf8", "nodes"])
def test_parser_limits(raw, reason):
    with pytest.raises(ValueError, match=reason):
        parse(raw)


def test_parser_external_tags_never_fetched():
    raw = b'<html><body><h2>Item 1. Business</h2><script>BUY NOW</script><ix:hidden>hidden</ix:hidden><img src="https://invalid/x"><table><tr><td>USD 10</td></tr></table></body></html>'
    result = parse(raw)["1"]
    assert "BUY NOW" not in result["text"] and "hidden" not in result["text"]
    assert result["tables"] == ["USD 10"]


def test_parser_deadline():
    with pytest.raises(ValueError, match="deadline"):
        parse(fixture("prior")[0], timeout=0.000001)


def test_quarterly_part_item_alignment():
    raw = b'<html><body><h1>PART I</h1><h2>Item 1. Financial statements</h2><p>Invented current and comparative values, contexts unverified.</p><h1>PART II</h1><h2>Item 1. Legal proceedings</h2><p>Invented litigation.</p></body></html>'
    meta = fixture("current")[1]
    meta.update(form="10-Q", fiscal_quarter="Q3")
    current = ingest(raw, meta)
    meta = fixture("prior")[1]
    meta.update(form="10-Q", fiscal_quarter="Q3")
    prior = ingest(raw.replace(b"litigation", b"prior litigation"), meta)
    assert set(current["spans"]) == {"I:1", "II:1"}
    assert "PART II" not in current["spans"]["I:1"]["text"]
    assert "PART II" not in current["spans"]["I:1"]["raw"]
    assert current["spans"]["I:1"]["raw"].endswith("</p>")
    packet = comparison(prior, current, effective(prior, [], CUTOFF), effective(current, [], CUTOFF), CUTOFF)
    assert len(packet["changes"]) == 2
    meta = fixture("amendment")[1]
    meta.update(form="10-Q/A", amended_items=["II:1"])
    amendment = ingest(b'<html><body><h1>PART II</h1><h2>Item 1. Legal proceedings</h2><p>Invented revised litigation.</p></body></html>', meta)
    view = effective(current, [amendment], CUTOFF)
    assert view["I:1"] == current["spans"]["I:1"]
    assert "revised litigation" in view["II:1"]["text"]


def test_time_provenance_missing_mismatch_or_future():
    raw, meta = fixture("current")
    original = copy.deepcopy(meta)
    meta.pop("time_sources")
    assert eligible(ingest(raw, meta), CUTOFF)[1] == "TIME_UNVERIFIED"
    meta = copy.deepcopy(original)
    meta["time_sources"][0]["raw"] = meta["time_sources"][0]["raw"].replace("19:59:00", "18:59:00")
    assert eligible(ingest(raw, meta), CUTOFF)[1] == "TIME_UNVERIFIED"
    meta = copy.deepcopy(original)
    meta["time_sources"][1]["fetched_at"] = "2026-01-06T21:30:00.000001Z"
    assert eligible(ingest(raw, meta), CUTOFF)[1] == "AFTER_CUTOFF"


@pytest.mark.parametrize("field,value,reason", [
    ("archive_mode", "reconstructed", "PIT_RECONSTRUCTED"),
    ("fetched_at", "2026-01-06T21:30:00.000001Z", "AFTER_CUTOFF"),
    ("index_accepted", "2026-01-06T15:59:00Z", "TIME_UNVERIFIED"),
    ("submissions_accepted", "2026-01-06T19:59:00", "TIME_UNVERIFIED"),
])
def test_point_in_time(field, value, reason):
    raw, meta = fixture("current")
    meta[field] = value
    assert eligible(ingest(raw, meta), CUTOFF) == (False, reason)


def test_cutoff_boundary_and_offset(artifacts):
    assert eligible(artifacts[1], "2026-01-06T20:00:01Z")[0]
    assert not eligible(artifacts[1], "2026-01-06T20:00:00.999999Z")[0]
    assert eligible(artifacts[1], "2026-01-07T05:30:00+08:00")[0]


def test_z_alone_and_sgml_uncertainty():
    assert acceptance({"submissions_accepted": "2026-01-06T19:59:00Z"})[1] == "TIME_UNVERIFIED"
    assert acceptance({"sgml_accepted": "20260106145900"})[1] == "TIME_UNVERIFIED"
    assert acceptance({"submissions_accepted": "2026-01-06T14:59:00Z", "index_accepted": "2026-01-06T19:59:00Z"})[1] == "TIME_UNVERIFIED"


def test_naive_sgml_without_timezone_data_is_not_shifted(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError
    meta = fixture("current")[1]
    meta.update(sgml_accepted="20260106145900", sgml_timezone_basis="America/New_York")
    calls = []
    def missing(name):
        calls.append(name)
        raise ZoneInfoNotFoundError(name)
    monkeypatch.setattr("tenseat.research.evidence.ZoneInfo", missing)
    assert acceptance(meta)[1] == "TIME_UNVERIFIED"
    assert calls == ["America/New_York"]


class FixtureEastern(tzinfo):
    """Synthetic 2026 transition rules to test logic without host IANA data."""
    def utcoffset(self, dt):
        local = dt.replace(tzinfo=None)
        if datetime(2026, 3, 8, 2) <= local < datetime(2026, 3, 8, 3):
            return timedelta(hours=-5 if dt.fold == 0 else -4)
        if datetime(2026, 11, 1, 1) <= local < datetime(2026, 11, 1, 2):
            return timedelta(hours=-4 if dt.fold == 0 else -5)
        return timedelta(hours=-4 if datetime(2026, 3, 8, 3) <= local < datetime(2026, 11, 1, 1) else -5)

    def dst(self, dt):
        return self.utcoffset(dt) + timedelta(hours=5)


def accepted_metadata(stamp):
    meta = fixture("current")[1]
    meta.update(submissions_accepted=stamp, index_accepted=stamp)
    meta["time_sources"][0]["raw"] = json.dumps({"filings": {"recent": {
        "accessionNumber": [meta["accession"]], "acceptanceDateTime": [stamp]}}})
    meta["time_sources"][1]["raw"] = "<html><div>Accepted</div><div>" + stamp + "</div></html>"
    return meta


@pytest.mark.parametrize("sgml,stamp", [("20261101013000", "2026-11-01T05:30:00Z"),
                                        ("20260308023000", "2026-03-08T07:30:00Z")])
def test_dst_ambiguous_or_nonexistent(monkeypatch, sgml, stamp):
    # Candidates deliberately match fold=0: deleting the DST guard must fail this test.
    monkeypatch.setattr("tenseat.research.evidence.ZoneInfo", lambda _: FixtureEastern())
    meta = accepted_metadata(stamp)
    meta.update(sgml_accepted=sgml, sgml_timezone_basis="America/New_York")
    assert acceptance(meta)[1] == "TIME_UNVERIFIED"


def test_unambiguous_sgml_conversion_with_stub(monkeypatch):
    monkeypatch.setattr("tenseat.research.evidence.ZoneInfo", lambda _: FixtureEastern())
    meta = accepted_metadata("2026-01-06T19:59:00Z")
    meta.update(sgml_accepted="20260106145900", sgml_timezone_basis="America/New_York")
    assert acceptance(meta)[1] == "CROSSCHECKED_ACCEPTANCE"


def test_amendment_preserves_unamended_item(artifacts):
    prior, current, amendment = artifacts
    view = effective(current, [amendment], CUTOFF)
    assert view["1"] == current["spans"]["1"]
    assert view["1A"] == amendment["spans"]["1A"]
    packet = comparison(prior, current, effective(prior, [], CUTOFF), view, CUTOFF)
    assert "same plant" in packet["changes"][1]["current"]["text"]
    assert "UNSUPPORTED" in packet["numeric_comparison"]


@pytest.mark.parametrize("field,value", [("amended_items", []), ("full_items", False),
    ("amends_accession", "wrong"), ("period_end", "2024-09-30"), ("form", "10-Q/A")])
def test_amendment_fail_closed(artifacts, field, value):
    amendment = copy.deepcopy(artifacts[2])
    amendment["metadata"][field] = value
    with pytest.raises(ValueError):
        effective(artifacts[1], [amendment], CUTOFF)


def test_future_amendment_and_order(artifacts):
    with pytest.raises(ValueError, match="AFTER_CUTOFF"):
        effective(artifacts[1], [artifacts[2]], "2026-01-06T20:30:00Z")
    with pytest.raises(ValueError, match="ordering"):
        effective(artifacts[1], [artifacts[2], artifacts[2]], CUTOFF)


def test_quarter_and_issuer_mismatch(artifacts):
    for key, value in (("cik", "0000000002"), ("fiscal_quarter", "Q2"), ("form", "10-Q")):
        current = copy.deepcopy(artifacts[1])
        current["metadata"][key] = value
        with pytest.raises(ValueError):
            comparison(artifacts[0], current, artifacts[0]["spans"], current["spans"], CUTOFF)


def test_companyfacts_cannot_use_filed_date(artifacts):
    with pytest.raises(ValueError):
        join_fact({"filed": "2020-01-01"}, artifacts, CUTOFF)
    result = join_fact({"filed": "2020-01-01", "accn": artifacts[1]["metadata"]["accession"]}, artifacts, CUTOFF)
    assert result["status"] == "CONTEXT_UNVERIFIED_NOT_SUPPORT"


def test_manifest_forgery_rejected(tmp_path, artifacts):
    store = ResearchStore(str(tmp_path / "r.db"))
    artifact = copy.deepcopy(artifacts[0])
    artifact["family"] = "independent-fake"
    with pytest.raises(ValueError, match="mismatch"):
        store.artifact(artifact, fixture("prior")[0])
    assert store.db.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0
    store.close()


def test_dependency_closure_aliases_derived_cycles():
    graph = {"span-alias": ["issuer"], "derived": ["span-alias", "equivalent"], "equivalent": ["issuer"], "issuer": ["equivalent"]}
    assert dependency_closure(["derived"], graph) == sorted(graph)
    with pytest.raises(ValueError):
        dependency_closure(["unknown"], graph)


def test_contracts_independent_same_packet_no_peer_results(round_):
    research, store, _ = round_
    research.dispatch("r", 1, FakeTransport("BUY"), lambda: NOW)
    research.dispatch("r", 10, FakeTransport("NO_BUY"), lambda: NOW)
    reqs = [json.loads(row[0]) for row in store.db.execute("SELECT request FROM jobs ORDER BY seat")]
    assert reqs[0]["input"] == reqs[1]["input"]
    assert reqs[0]["system"] != reqs[1]["system"]
    for req in reqs:
        assert req["store"] is False and req["max_retries"] == 0 and req["tools"] == []
        assert "peer" not in req and "previous_interaction_id" not in req
        assert req["overall_timeout_seconds"] == 3
        assert "<html>" not in req["input"] and "<h2>" not in req["input"]
        packet = json.loads(req["input"])
        assert all("raw" not in span for span in packet["spans"].values())
        assert all("time_sources" not in artifact["metadata"] for artifact in packet["manifest"])
    assert reqs[1]["background"] is False
    assert reqs[1]["generation_config"] == {"thinking_level": "high", "max_output_tokens": 65536}
    report = research.finish("r", NOW)
    assert report["coverage"] == "2/10" and report["decision"] == "REVIEW" and report["revealed_in_m1"] == 0


class ItemTransport(FakeTransport):
    def __init__(self, item):
        super().__init__("BUY")
        self.item = item

    def __call__(self, req):
        response = super().__call__(req)
        spans = json.loads(req["input"])["spans"]
        claim = response["output"]["claims"][0]
        claim["citations"] = [cite for cite in claim["citations"] if spans[cite["id"]]["item"] == self.item]
        return response


def test_two_buy_same_family_rejected_even_distinct_spans(round_):
    research, _, _ = round_
    for seat, item in ((1, "1"), (10, "1A")):
        research.dispatch("r", seat, ItemTransport(item), lambda: NOW)
    report = research.report("r")
    ids = [{cite["id"] for cite in seat["result"]["response"]["output"]["claims"][0]["citations"]}
           for seat in report["seats"].values()]
    assert all(seat["status"] == "VALID" for seat in report["seats"].values())
    assert all(ids) and ids[0].isdisjoint(ids[1])
    assert "SHARED_SOURCE_FAMILY_NO_INDEPENDENT_ADDITIONS" in report["reasons"]


@pytest.mark.parametrize("period", ["20250101", "2025-W01-1"])
def test_noncanonical_period_rejected(period, artifacts):
    raw, meta = fixture("current")
    meta["period_end"] = period
    with pytest.raises(ValueError, match="period"):
        ingest(raw, meta)
    current = copy.deepcopy(artifacts[1])
    current["metadata"]["period_end"] = period
    prior = copy.deepcopy(artifacts[0])
    prior["metadata"]["period_end"] = "2025-09-30"
    with pytest.raises(ValueError):
        comparison(prior, current, prior["spans"], current["spans"], CUTOFF)


def test_canonical_reversed_periods_rejected(artifacts):
    prior, current = copy.deepcopy(artifacts[:2])
    prior["metadata"]["period_end"] = "2025-09-30"
    current["metadata"]["period_end"] = "2025-01-01"
    with pytest.raises(ValueError, match="Incomparable"):
        comparison(prior, current, prior["spans"], current["spans"], CUTOFF)


@pytest.mark.parametrize("mutation", ["before_accepted", "empty_url", "foreign_url", "naive", "missing_offset"])
def test_invalid_time_source_never_pit_verified(mutation):
    raw, meta = fixture("current")
    original = ingest(raw, meta)
    source = meta["time_sources"][0]
    if mutation == "before_accepted":
        source.update(first_seen="2020-01-01T00:00:00Z", fetched_at="2020-01-01T00:00:01Z")
    elif mutation == "empty_url":
        source["url"] = ""
    elif mutation == "foreign_url":
        source["url"] = "https://example.com/submissions.json"
    else:
        source["fetched_at" if mutation == "naive" else "first_seen"] = "2026-01-06T20:00:01"
    assert eligible(ingest(raw, meta), CUTOFF) == (False, "TIME_UNVERIFIED")
    original["metadata"] = meta
    assert eligible(original, CUTOFF) == (False, "TIME_UNVERIFIED")


def test_freeze_requires_verified_artifact_and_raw_blob(tmp_path, artifacts):
    store = ResearchStore(str(tmp_path / "r.db"))
    try:
        prior_key = store.artifact(artifacts[0], fixture("prior")[0])
        forged = copy.deepcopy(artifacts[1])
        forged["family"] = "independent-forged"
        with pytest.raises(ValueError, match="artifact"):
            store.put("artifact", forged)
        # A generic immutable object must not be accepted as a verified artifact.
        key = store.put("unverified", forged)
        with pytest.raises(ValueError):
            Research(store).freeze("bad", prior_key, key, CUTOFF, DEADLINE, CUTOFF)
        # Simulate an old bypass record: correct kind/content but no matching blob.
        store.db.execute("INSERT INTO objects VALUES(?,?,?)", (digest(artifacts[1]), "artifact", canonical(artifacts[1])))
        with pytest.raises(ValueError, match="[Bb]lob"):
            Research(store).freeze("missing", prior_key, digest(artifacts[1]), CUTOFF, DEADLINE, CUTOFF)
        store.db.execute("INSERT INTO blobs VALUES(?,?)", (artifacts[1]["raw_hash"], b"wrong raw bytes"))
        with pytest.raises(ValueError, match="[Bb]lob"):
            Research(store).freeze("corrupt", prior_key, digest(artifacts[1]), CUTOFF, DEADLINE, CUTOFF)
        assert store.db.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    finally:
        store.close()


def test_freeze_revalidates_manifest_even_with_raw_blob(tmp_path, artifacts):
    store = ResearchStore(str(tmp_path / "r.db"))
    try:
        prior = store.artifact(artifacts[0], fixture("prior")[0])
        raw = fixture("current")[0]
        store.db.execute("INSERT INTO blobs VALUES(?,?)", (digest(raw), raw))
        forged = copy.deepcopy(artifacts[1])
        forged["family"] = "independent-forged"
        store.db.execute("INSERT INTO objects VALUES(?,?,?)", (digest(forged), "artifact", canonical(forged)))
        with pytest.raises(ValueError, match="family mismatch"):
            Research(store).freeze("bad", prior, digest(forged), CUTOFF, DEADLINE, CUTOFF)
    finally:
        store.close()


@pytest.mark.parametrize("scope", ["1", {"1": True}, [1], [["1"]]])
def test_amendment_scope_must_be_list_of_strings(artifacts, scope):
    amendment = copy.deepcopy(artifacts[2])
    amendment["spans"] = {"1": amendment["spans"]["1A"]}
    amendment["metadata"]["amended_items"] = scope
    with pytest.raises(ValueError, match="scope"):
        effective(artifacts[1], [amendment], CUTOFF)


def test_closed_run_cannot_be_deleted_renamed_or_reopened(round_, tmp_path):
    research, store, _ = round_
    before = research.finish("r", NOW)
    for sql in ("DELETE FROM runs WHERE id='r'", "UPDATE runs SET closed=0 WHERE id='r'",
                "UPDATE runs SET id='replacement' WHERE id='r'"):
        with pytest.raises(sqlite3.IntegrityError):
            store.db.execute(sql)
    reopened = ResearchStore(str(tmp_path / "research.db"))
    try:
        assert Research(reopened).dispatch("r", 1, FakeTransport("BUY"), lambda: NOW) == before
    finally:
        reopened.close()


def test_valueless_style_attribute():
    assert "safe text" in parse(b'<html><body><h2>Item 1. Title</h2><p style>safe text</p></body></html>')["1"]["text"]


def test_raw_sgml_provenance_is_hashed(monkeypatch):
    monkeypatch.setattr("tenseat.research.evidence.ZoneInfo", lambda _: FixtureEastern())
    raw, meta = fixture("current")
    meta.update(sgml_accepted="20260106145900", sgml_timezone_basis="America/New_York")
    source = {**meta["time_sources"][1], "kind": "sgml", "raw": "<ACCEPTANCE-DATETIME>20260106145900\n"}
    source["url"] = source["url"].replace("-index.html", ".txt")
    meta["time_sources"].append(source)
    artifact = ingest(raw, meta)
    assert eligible(artifact, CUTOFF)[0]
    assert artifact["provenance_hashes"]["sgml"] == digest(source["raw"].encode())
    source["raw"] = "<ACCEPTANCE-DATETIME>20260106145800\n"
    assert eligible(ingest(raw, meta), CUTOFF)[1] == "TIME_UNVERIFIED"


@pytest.mark.parametrize("mutation,expected", [
    ("bad_quote", "INVALID_CITATION"), ("no_old", "INVALID_CITATION"),
    ("invented_id", "INVALID_CITATION"), ("self_verified", "INVALID"),
    ("wrong_model", "INVALID"), ("truncated", "INVALID"), ("empty_buy", "INVALID_CITATION"),
])
def test_output_validation(round_, mutation, expected):
    research, _, _ = round_
    _, body = research._run("r")
    req = request(1, body["packet"], body["config"])
    response = FakeTransport("BUY")(req)
    claim = response["output"]["claims"][0]
    if mutation == "bad_quote":
        claim["citations"][0]["quote"] = "invented absent phrase"
    elif mutation == "no_old":
        claim["citations"] = [c for c in claim["citations"] if body["packet"]["spans"][c["id"]]["side"] == "current"]
    elif mutation == "invented_id":
        claim["citations"][0]["id"] = "fabricated"
    elif mutation == "self_verified":
        response["output"]["verified"] = True
    elif mutation == "wrong_model":
        response["returned_model"] = "fallback"
    elif mutation == "truncated":
        response["finish"] = "length"
    else:
        response["output"]["claims"] = []
    assert validate(response, req, body["packet"]["spans"])[0] == expected


def test_abstain_refusal_unavailable_distinct(round_):
    research, _, _ = round_
    research.dispatch("r", 1, FakeTransport(), lambda: NOW)
    research.dispatch("r", 10, FakeTransport(mode="refuse"), lambda: NOW)
    assert [s["status"] for s in research.report("r")["seats"].values()] == ["VALID_ABSTAIN", "REFUSAL"]


def test_no_transport_and_no_eight_fake_seats(round_):
    research, _, _ = round_
    research.dispatch("r", 1, None, lambda: NOW)
    assert research.report("r")["seats"]["1"]["status"] == "PROVIDER_UNAVAILABLE"
    with pytest.raises(ValueError, match="Only seats"):
        research.dispatch("r", 2, FakeTransport(), lambda: NOW)


@pytest.mark.parametrize("mode", ["429", "hang"])
def test_unknown_no_retry_or_reservation_release(round_, mode):
    research, store, _ = round_
    research.dispatch("r", 1, FakeTransport(mode=mode), lambda: NOW)
    assert research.report("r")["seats"]["1"]["status"] == "UNKNOWN"
    research.dispatch("r", 1, FakeTransport("BUY"), lambda: NOW)
    assert store.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    assert research.report("r")["seats"]["1"]["status"] == "UNKNOWN"


@pytest.mark.parametrize("point", ["after_sending", "after_response"])
def test_crash_reopen_resume_unknown(round_, tmp_path, point):
    research, store, _ = round_
    def crash(actual):
        if actual == point:
            raise RuntimeError("injected crash")
    with pytest.raises(RuntimeError, match="injected"):
        research.dispatch("r", 1, FakeTransport("BUY"), lambda: NOW, failpoint=crash)
    assert store.db.execute("SELECT state FROM jobs WHERE seat=1").fetchone()[0] == "SENDING"
    reopened = ResearchStore(str(tmp_path / "research.db"))
    try:
        recovered = Research(reopened)
        assert recovered.resume("r", NOW)["seats"]["1"]["status"] == "UNKNOWN"
        recovered.dispatch("r", 1, FakeTransport("BUY"), lambda: NOW)
        assert reopened.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    finally:
        reopened.close()


def test_persisted_seal_nonce_idempotence_and_conflicts(round_, tmp_path):
    research, store, keys = round_
    research.dispatch("r", 1, FakeTransport("BUY"), lambda: NOW)
    before = research.report("r")
    research.dispatch("r", 1, FakeTransport("NO_BUY"), lambda: NOW)
    assert research.report("r") == before
    reopened = ResearchStore(str(tmp_path / "research.db"))
    assert Research(reopened).report("r") == before
    reopened.close()
    with pytest.raises(ValueError, match="SNAPSHOT_CONFLICT"):
        research.freeze("r", *keys[:2], CUTOFF, "2026-01-06T21:36:00Z", CUTOFF, current_amendments=[keys[2]])
    for statement in ("UPDATE objects SET kind='changed'", "UPDATE jobs SET state='READY' WHERE seat=1",
                      "DELETE FROM attempts", "UPDATE runs SET body='{}'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.IntegrityError):
            store.db.execute(statement)


def test_deadline_late_result_quarantine_and_closed_round(round_):
    research, store, _ = round_
    times = iter([NOW, DEADLINE])
    report = research.dispatch("r", 1, FakeTransport("BUY"), lambda: next(times))
    assert report["seats"]["1"]["status"] == "UNKNOWN"
    assert report["seats"]["10"]["status"] == "TIMEOUT"
    research.dispatch("r", 10, FakeTransport("BUY"), lambda: DEADLINE)
    assert research.report("r") == report
    assert any("late_quarantined" in r[0] for r in store.db.execute("SELECT body FROM audit"))


def test_clock_rollback_and_explicit_finish(round_):
    research, _, _ = round_
    research.resume("r", NOW)
    report = research.resume("r", CUTOFF)
    assert all(s["status"] == "CLOCK_ROLLBACK" for s in report["seats"].values())
    assert research.finish("r", NOW)["coverage"] == "0/10"


def test_finish_prevents_late_upgrade(round_):
    research, _, _ = round_
    before = research.finish("r", NOW)
    assert before["seats"]["1"]["status"] == "MISSING"
    assert research.dispatch("r", 1, FakeTransport("BUY"), lambda: NOW) == before


def test_size_budget_includes_schema_and_system(round_):
    research, _, _ = round_
    _, body = research._run("r")
    config = {**body["config"], "input_byte_cap": len(canonical(body["packet"]).encode())}
    with pytest.raises(ValueError, match="BUDGET_BLOCKED"):
        request(1, body["packet"], config)


def test_reject_shared_m1_store_without_mutation(tmp_path):
    from tenseat.store import Store
    path = str(tmp_path / "m1.db")
    m1 = Store(path)
    m1.close()
    before = Path(path).read_bytes()
    with pytest.raises(ValueError, match="non-research"):
        ResearchStore(path)
    assert Path(path).read_bytes() == before


def test_cli_demo_reopen_and_no_m1_imports(tmp_path):
    path = str(tmp_path / "demo.db")
    script = ("import sys,runpy,socket; "
              "sys.modules['tenseat.store']=None; sys.modules['tenseat.engine']=None; "
              "socket.create_connection=lambda *a,**k: (_ for _ in ()).throw(AssertionError('network')); "
              "sys.argv=['research','demo','--db',sys.argv[1]]; "
              "runpy.run_module('tenseat.research',run_name='__main__')")
    result = subprocess.run([sys.executable, "-c", script, path], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["coverage"] == "2/10" and report["decision"] == "REVIEW"
    result = subprocess.run([sys.executable, "-m", "tenseat.research", "report", "--db", path], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == report
    result = subprocess.run([sys.executable, "-m", "tenseat.research", "demo", "--db", path], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == report


@pytest.mark.parametrize("value", [1, True, [], {"returned_model": "gpt-6.2-sol", "finish": "complete", "output": {"choice": [], "claims": []}}])
def test_malformed_transport_response_sealed(round_, monkeypatch, value):
    research, _, _ = round_
    monkeypatch.setattr("tenseat.research.runner.invoke", lambda *args: value)
    report = research.dispatch("r", 1, FakeTransport(), lambda: NOW)
    assert report["seats"]["1"]["status"] == "INVALID"
