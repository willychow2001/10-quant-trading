"""Research freeze, durable one-attempt jobs, seals and coverage-aware reporting."""
import json
import secrets
import platform
import sqlite3
from importlib.metadata import PackageNotFoundError, version
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .common import canonical, digest, instant
from .evidence import comparison, effective
from .parser import PARSER_VERSION
from .seats import SEATS, invoke, request, validate

DEFAULT_CONFIG = {"timeout_seconds": 3, "output_cap": 65536, "input_byte_cap": 100_000,
                  "transport": "offline-injected-v1", "schema": "claims-v1", "rubric": "sec-delta-v1",
                  "prompt": "untrusted-filings-v1", "calendar": "NONE_NO_TRADING",
                  "timezone": "explicit-offsets-or-system-zoneinfo", "reservation": "FAKE_ZERO_NO_PAID_CALLS"}
TERMINAL = {"VALID", "VALID_ABSTAIN", "TIMEOUT", "UNKNOWN", "INVALID", "REFUSAL", "INVALID_CITATION",
            "BUDGET_BLOCKED", "PROVIDER_UNAVAILABLE", "MISSING", "CLOCK_ROLLBACK"}


def runtime_manifest():
    try:
        tzdata = version("tzdata")
    except PackageNotFoundError:
        tzdata = "NOT_INSTALLED"
    try:
        ZoneInfo("America/New_York")
        ny = "AVAILABLE"
    except ZoneInfoNotFoundError:
        ny = "UNAVAILABLE_FAIL_CLOSED_FOR_NAIVE_SGML"
    return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "platform": platform.system(), "tzdata": tzdata, "new_york": ny,
            "provider_sdk": "NONE_USED_RUNTIME_UNVERIFIED", "parser_memory_bytes": 256 * 1024 * 1024}


def dependency_closure(families, graph):
    """Verifier-owned graph; aliases/equivalence/derived lineage only add support."""
    pending, result = list(families), set()
    while pending:
        family = pending.pop()
        if family not in graph:
            raise ValueError("Unknown family dependency")
        if family not in result:
            result.add(family)
            pending.extend(graph[family])
    return sorted(result)


class Research:
    def __init__(self, store):
        self.store = store

    def freeze(self, run_id, prior_key, current_key, cutoff, deadline, now, prior_amendments=(), current_amendments=()):
        start, end = instant(now), instant(deadline)
        if not instant(cutoff) <= start < end:
            raise ValueError("Invalid cutoff/deadline")
        prior, current = self.store.verified_artifact(prior_key), self.store.verified_artifact(current_key)
        amendments_a = [self.store.verified_artifact(k) for k in prior_amendments]
        amendments_b = [self.store.verified_artifact(k) for k in current_amendments]
        a, b = effective(prior, amendments_a, cutoff), effective(current, amendments_b, cutoff)
        packet = comparison(prior, current, a, b, cutoff)
        manifests = [prior, current, *amendments_a, *amendments_b]
        def public_span(span):
            return {key: value for key, value in span.items() if key != "raw"} if span else None
        for change in packet["changes"]:
            change["prior"], change["current"] = public_span(change["prior"]), public_span(change["current"])
        packet["spans"] = {span["id"]: {**public_span(span), "side": side} for side, view in (("prior", a), ("current", b)) for span in view.values()}
        packet["manifest"] = [{key: value for key, value in artifact.items() if key not in {"spans", "metadata"}}
                              | {"metadata": {key: value for key, value in artifact["metadata"].items() if key != "time_sources"}}
                              for artifact in manifests]
        families = {}
        for artifact in manifests:
            families.setdefault(artifact["family"], set()).update(artifact["dependencies"])
        packet["families"] = {family: sorted(dependencies) for family, dependencies in families.items()}
        # All provider/model/config choices are frozen before either seat runs.
        body = {"packet": packet, "artifact_manifests": manifests,
                "artifact_keys": [prior_key, current_key, *prior_amendments, *current_amendments],
                "cutoff": cutoff, "deadline": deadline, "config": DEFAULT_CONFIG,
                "seats": SEATS, "parser": PARSER_VERSION, "runtime": runtime_manifest(), "coverage_denominator": 10,
                "independent_families": [], "bridge": "DEFERRED_GATE_E_NO_M1"}
        hashed = digest(body)
        with self.store.transaction():
            existing = self.store.db.execute("SELECT hash FROM runs WHERE id=?", (run_id,)).fetchone()
            if existing:
                if existing[0] != hashed:
                    raise ValueError("SNAPSHOT_CONFLICT")
                return hashed
            self.store.db.execute("INSERT INTO runs(id,hash,body,last_at) VALUES(?,?,?,?)", (run_id, hashed, canonical(body), now))
            for seat in SEATS:
                self.store.db.execute("INSERT INTO jobs(run,seat,state) VALUES(?,?,'READY')", (run_id, seat))
            self.store.audit(run_id, {"state": "FROZEN", "hash": hashed, "at": now})
        return hashed

    def _run(self, run_id):
        row = self.store.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row or digest(json.loads(row["body"])) != row["hash"]:
            raise ValueError("Run missing/hash mismatch")
        return row, json.loads(row["body"])

    def _seal(self, run_id, seat, state, result, families=()):
        job = self.store.db.execute("SELECT * FROM jobs WHERE run=? AND seat=?", (run_id, seat)).fetchone()
        if job["seal"]:
            self.store.audit(run_id, {"late_quarantined": seat, "response_hash": digest(result)})
            return
        seal = {"run": run_id, "seat": seat, "state": state, "response": result, "families": list(families),
                "nonce": secrets.token_hex(32), "run_hash": self._run(run_id)[0]["hash"],
                "request_hash": digest(json.loads(job["request"])) if job["request"] else None}
        key = self.store.put("sealed_result", seal)
        self.store.db.execute("UPDATE jobs SET state=?,seal=? WHERE run=? AND seat=? AND seal IS NULL", (state, key, run_id, seat))
        self.store.audit(run_id, {"seat": seat, "state": state, "seal": key})

    def _clock(self, run_id, now):
        row, body = self._run(run_id)
        if instant(now) < instant(row["last_at"]):
            for job in self.store.db.execute("SELECT * FROM jobs WHERE run=?", (run_id,)).fetchall():
                if job["seal"] is None:
                    self._seal(run_id, job["seat"], "CLOCK_ROLLBACK", {})
            self.store.db.execute("UPDATE runs SET closed=1 WHERE id=?", (run_id,))
            self.store.audit(run_id, {"state": "CLOCK_ROLLBACK", "at": now})
            return False
        self.store.db.execute("UPDATE runs SET last_at=? WHERE id=?", (now, run_id))
        if row["closed"]:
            return False
        if instant(now) >= instant(body["deadline"]):
            for job in self.store.db.execute("SELECT * FROM jobs WHERE run=?", (run_id,)).fetchall():
                if job["seal"] is None:
                    self._seal(run_id, job["seat"], "UNKNOWN" if job["state"] == "SENDING" else "TIMEOUT", {})
            self.store.db.execute("UPDATE runs SET closed=1 WHERE id=?", (run_id,))
            return False
        return True

    def resume(self, run_id, now):
        """Explicit recovery assumes no live dispatcher; never automatically resend."""
        with self.store.transaction():
            self._clock(run_id, now)
            for job in self.store.db.execute("SELECT * FROM jobs WHERE run=? AND state='SENDING'", (run_id,)).fetchall():
                self._seal(run_id, job["seat"], "UNKNOWN", {"reason": "crash_or_completion_unknown_no_retry"})
        return self.report(run_id)

    def dispatch(self, run_id, seat, transport, clock, failpoint=None):
        if seat not in SEATS:
            raise ValueError("Only seats 1 and 10 exist in M2")
        now = clock()
        with self.store.transaction():
            if not self._clock(run_id, now):
                return self.report(run_id)
            row, body = self._run(run_id)
            job = self.store.db.execute("SELECT * FROM jobs WHERE run=? AND seat=?", (run_id, seat)).fetchone()
            if job["state"] != "READY":
                return self.report(run_id)
            if transport is None:
                self._seal(run_id, seat, "PROVIDER_UNAVAILABLE", {})
                return self.report(run_id)
            try:
                req = request(seat, body["packet"], body["config"])
            except ValueError:
                self._seal(run_id, seat, "BUDGET_BLOCKED", {})
                return self.report(run_id)
            # Durable reservation and sending intent precede the external boundary.
            self.store.db.execute("INSERT INTO attempts VALUES(?,?,?,0)", (run_id, seat, digest(req)))
            self.store.db.execute("UPDATE jobs SET state='SENDING',request=? WHERE run=? AND seat=?", (canonical(req), run_id, seat))
        if failpoint:
            failpoint("after_sending")
        timeout = min(req["overall_timeout_seconds"], (instant(body["deadline"]) - instant(now)).total_seconds())
        response = invoke(transport, req, timeout)
        if failpoint:
            failpoint("after_response")
        with self.store.transaction():
            if not self._clock(run_id, clock()):
                self.store.audit(run_id, {"late_quarantined": seat, "response": response})
            elif response is None or (isinstance(response, dict) and "error" in response):
                self._seal(run_id, seat, "UNKNOWN", response)
            else:
                state, families = validate(response, req, body["packet"]["spans"])
                families = dependency_closure(families, body["packet"]["families"])
                self._seal(run_id, seat, state, response, families)
        return self.report(run_id)

    def finish(self, run_id, now):
        with self.store.transaction():
            self._clock(run_id, now)
            for job in self.store.db.execute("SELECT * FROM jobs WHERE run=?", (run_id,)).fetchall():
                if job["seal"] is None:
                    self._seal(run_id, job["seat"], "UNKNOWN" if job["state"] == "SENDING" else "MISSING", {})
            self.store.db.execute("UPDATE runs SET closed=1 WHERE id=?", (run_id,))
        return self.report(run_id)

    def report(self, run_id):
        # No M1 finalize, vote bridge, or account mutation is used for progress.
        row, body = self._run(run_id)
        seats = {}
        for job in self.store.db.execute("SELECT * FROM jobs WHERE run=? ORDER BY seat", (run_id,)):
            result = self.store.object(job["seal"]) if job["seal"] else None
            if result and (result["run"] != run_id or result["seat"] != job["seat"] or result["run_hash"] != row["hash"]
                           or result["state"] != job["state"] or result["request_hash"] != (digest(json.loads(job["request"])) if job["request"] else None)):
                raise ValueError("Sealed result binding mismatch")
            seats[str(job["seat"])] = {"status": job["state"], "result": result}
        reasons = ["COVERAGE_2_OF_10_MAXIMUM", "M1_INTEGRATION_DEFERRED"]
        valid = sum(s["status"] in {"VALID", "VALID_ABSTAIN"} for s in seats.values())
        buys = [s["result"] for s in seats.values() if s["status"] == "VALID" and s["result"]["response"]["output"]["choice"] == "BUY"]
        if len(buys) == 2:
            overlap = set(buys[0]["families"]) & set(buys[1]["families"])
            if overlap:
                reasons.append("SHARED_SOURCE_FAMILY_NO_INDEPENDENT_ADDITIONS")
        reasons += sorted({s["status"] for s in seats.values() if s["status"] not in {"VALID", "VALID_ABSTAIN"}})
        return {"run": run_id, "decision": "REVIEW", "coverage": f"{valid}/10", "configured_coverage": "2/10",
                "revealed_in_m1": 0, "missing_seats": list(range(2, 10)), "seats": seats, "reasons": reasons,
                "scope": body["packet"]["coverage"]}
