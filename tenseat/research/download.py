"""Manually invoked SEC sample collector. No model, ledger, or scheduler imports."""
import argparse
import hashlib
import json
import multiprocessing as mp
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError

from .common import canonical, instant
from .parser import parse, PARSER_VERSION

HOSTS = {"www.sec.gov", "data.sec.gov"}
COMPANIES = (("Apple", "0000320193", "10-K"), ("Bloom Energy", "0001664703", "10-K"),
             ("Nokia", "0000924613", "20-F"))


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def safe_url(url):
    p = urlsplit(url)
    if (p.scheme != "https" or p.hostname not in HOSTS or p.port not in (None, 443)
            or p.username or p.password or p.fragment or p.query
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", p.path)
            or any(x in (".", "..") for x in p.path.split("/"))):
        raise ValueError("Unsafe SEC URL")
    return url


class Stop(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _wire(conn, url, agent, timeout):
    """Disposable process bounds DNS, connect and reads by the parent's deadline."""
    try:
        opener = build_opener(NoRedirect(), ProxyHandler({}))
        try:
            response = opener.open(Request(url, headers={"User-Agent": agent,
                                   "Accept-Encoding": "identity"}), timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            conn.send((response.code, dict(response.headers)))
            while True:
                n = conn.recv()
                if not n:
                    break
                conn.send(response.read1(n))
    except Exception:
        try:
            conn.send(None)
        except (EOFError, BrokenPipeError):
            pass
    finally:
        conn.close()


class WireResponse:
    def __init__(self, url, agent, timeout):
        ctx = mp.get_context("spawn")
        self.conn, child = ctx.Pipe()
        self.process = ctx.Process(target=_wire, args=(child, url, agent, timeout), daemon=True)
        self.process.start()
        child.close()
        try:
            self.status, self.headers = self.receive(timeout)
        except BaseException:
            self.close()
            raise

    def receive(self, timeout):
        if timeout <= 0 or not self.conn.poll(timeout):
            raise TimeoutError("HTTP deadline")
        value = self.conn.recv()
        if value is None:
            raise OSError("HTTP transport failure")
        return value

    def read(self, n, timeout):
        self.conn.send(n)
        return self.receive(timeout)

    def close(self):
        self.conn.close()
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(timeout=1)


class Collector:
    def __init__(self, root, agent, transport=WireResponse, clock=time.monotonic,
                 sleep=time.sleep, now=utc):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.cache = self.root / "cache"
        self.cache.mkdir(exist_ok=True)
        self.transport, self.agent = transport, agent
        self.clock, self.sleep, self.now = clock, sleep, now
        self.start = clock()
        self.last = None
        self.requests = self.bytes = 0
        self.max_requests, self.max_bytes, self.duration = 100, 200 * 1024**2, 1200
        self.state = {"cutoff": now(), "status": "RUNNING", "files": [], "amendments": [],
                      "historical_PIT": False, "events": []}
        self.path = self.root / ("run-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + ".json")

    def save(self):
        self.state.update(requests=self.requests, downloaded_bytes=self.bytes,
                          elapsed=self.clock() - self.start)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(canonical(self.state), encoding="utf-8")
        temp.replace(self.path)

    def remaining(self):
        left = self.duration - (self.clock() - self.start)
        if left <= 0:
            raise Stop("WALL_CLOCK_CAP")
        return left

    def wait(self, delay):
        left = self.remaining()
        self.sleep(min(delay, left))
        self.remaining()

    def get(self, url):
        safe_url(url)
        self.remaining()
        key = sha(url.encode())
        meta_path, raw_path = self.cache / (key + ".json"), self.cache / (key + ".raw")
        if meta_path.exists() and raw_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if (meta["source"] == url and meta["status"] == 200
                    and raw_path.stat().st_size <= self.max_bytes):
                raw = raw_path.read_bytes()
                if sha(raw) == meta["hash"]:
                    return raw, meta
        current, retries, redirects = url, 0, 0
        while True:
            self.remaining()
            if self.requests >= self.max_requests:
                raise Stop("HTTP_CAP")
            if self.bytes >= self.max_bytes:
                raise Stop("BYTE_CAP")
            if self.last is not None:
                self.wait(max(0, 30 - (self.clock() - self.last)))
            self.last = self.clock()
            self.requests += 1
            self.save()
            response = None
            try:
                response = self.transport(current, self.agent, min(15, self.remaining()))
                self.remaining()
                status = response.status
                headers = {k.lower(): v for k, v in response.headers.items()}
                self.state["events"].append({"url": current, "status": status})
                if status in (403, 429):
                    raise Stop("HTTP_" + str(status))
                # Count bodies even on retries and redirects; never follow attachments.
                chunks = []
                while True:
                    budget = self.max_bytes - self.bytes
                    if budget <= 0:
                        raise Stop("BYTE_CAP")
                    chunk = response.read(min(65536, budget), min(15, self.remaining()))
                    self.bytes += len(chunk)
                    self.remaining()
                    if not chunk:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
                if status in (301, 302, 303, 307, 308):
                    redirects += 1
                    if redirects > 5:
                        raise Stop("REDIRECT_LIMIT")
                    current = safe_url(urljoin(current, headers.get("location", "")))
                    continue
                if status in (408, 500, 502, 503, 504):
                    raise OSError("Temporary HTTP error")
                if status != 200:
                    raise Stop("HTTP_" + str(status))
                if headers.get("content-encoding", "identity").lower() != "identity":
                    raise Stop("UNSUPPORTED_ENCODING")
                meta = {"source": url, "final_url": current, "status": status,
                        "hash": sha(raw), "retrieved_at": self.now()}
                raw_path.write_bytes(raw)
                meta_path.write_text(canonical(meta), encoding="utf-8")
                return raw, meta
            except (OSError, EOFError, TimeoutError):
                if retries >= 2:
                    raise Stop("RETRY_EXHAUSTED")
                retries += 1
                self.wait(30 * 2 ** (retries - 1))
            finally:
                if response is not None:
                    response.close()
                self.save()

    def collect(self):
        try:
            for name, cik, form in COMPANIES:
                url = "https://data.sec.gov/submissions/CIK" + cik + ".json"
                raw, provenance = self.get(url)
                data = json.loads(raw)
                rows = self.rows(data["filings"]["recent"], provenance)
                # Older submissions files are metadata only, fetched only if needed.
                for older in data["filings"].get("files", []):
                    if len(self.select(rows, form)) >= 2:
                        break
                    old_url = "https://data.sec.gov/submissions/" + older["name"]
                    old, old_meta = self.get(old_url)
                    rows += self.rows(json.loads(old), old_meta)
                self.state["amendments"] += [dict(r, company=name) for r in rows
                                             if r["form"] == form + "/A"]
                selected = self.select(rows, form)
                if len(selected) != 2:
                    raise Stop("MISSING_TWO_PERIODS:" + name)
                for row in selected:
                    accession = row["accessionNumber"]
                    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
                        raise Stop("INVALID_ACCESSION")
                    doc = row["primaryDocument"]
                    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.html?", doc):
                        raise Stop("UNSUPPORTED_DOCUMENT")
                    root = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
                    body, source = self.get(root + doc)
                    index, index_source = self.get(root + accession + "-index.html")
                    entry = dict(row, company=name, source=source, index_source=index_source,
                                 parser=PARSER_VERSION, evidence=[], time_status="TIME_UNVERIFIED")
                    stamps = re.findall(r"Accepted\s*</div>\s*<div[^>]*>\s*([^<]+)", index.decode("utf-8"), re.I)
                    # SEC index local Eastern time; compare using stdlib zone data.
                    try:
                        from zoneinfo import ZoneInfo
                        stamp = datetime.fromisoformat(stamps[0]).replace(tzinfo=ZoneInfo("America/New_York"))
                        if (len(stamps) == 1 and stamp.utcoffset() == stamp.replace(fold=1).utcoffset()
                                and stamp == instant(row["acceptanceDateTime"])):
                            entry["time_status"] = "CROSSCHECKED_ACCEPTANCE"
                    except (ValueError, IndexError, KeyError):
                        pass
                    entry["parse_status"] = "UNSUPPORTED" if form == "20-F" else "NOT_PASSED"
                    if form == "10-K":
                        try:
                            sections = parse(body, timeout=min(5, self.remaining()))
                            if sections != parse(body, timeout=min(5, self.remaining())):
                                raise ValueError("Offline replay mismatch")
                            self.remaining()
                            for item, section in sections.items():
                                if len(section["text"]) >= 80:
                                    entry["evidence"] = [dict(item=item, **section)]
                                    entry["parse_status"] = "PASSED"
                                    break
                        except ValueError as exc:
                            entry["parse_error"] = str(exc)[:500]
                    self.state["files"].append(entry)
                    self.save()
            self.state["status"] = "PASSED" if all(
                f["time_status"] == "CROSSCHECKED_ACCEPTANCE" and
                (f["form"] == "20-F" or f["parse_status"] == "PASSED")
                for f in self.state["files"]) and len(self.state["files"]) == 6 else "NOT_PASSED"
        except Stop as exc:
            self.state["status"] = "STOPPED"
            self.state["stop_reason"] = str(exc)
        except (Exception, KeyboardInterrupt) as exc:
            self.state["status"] = "NOT_PASSED"
            self.state["stop_reason"] = type(exc).__name__
        finally:
            self.save()
        return self.state

    def rows(self, data, provenance):
        fields = ("form", "accessionNumber", "reportDate", "acceptanceDateTime", "primaryDocument")
        count = len(data["form"])
        if any(len(data[f]) != count for f in fields):
            raise Stop("INVALID_SUBMISSIONS")
        return [dict({f: data[f][i] for f in fields}, submissions_source=provenance, row=i)
                for i in range(count) if instant(data["acceptanceDateTime"][i]) <= instant(self.state["cutoff"])]

    @staticmethod
    def select(rows, form):
        periods = {}
        for row in sorted(rows, key=lambda r: instant(r["acceptanceDateTime"]), reverse=True):
            if row["form"] == form:
                periods.setdefault(row["reportDate"], row)
        return [periods[p] for p in sorted(periods, reverse=True)[:2]]


def replay(path):
    """Verify frozen cache bytes and evidence with no transport construction."""
    path = Path(path)
    state = json.loads(path.read_text(encoding="utf-8"))
    cache = path.parent / "cache"

    def read(source):
        safe_url(source["source"])
        raw = (cache / (sha(source["source"].encode()) + ".raw")).read_bytes()
        if sha(raw) != source["hash"]:
            raise ValueError("Frozen source hash mismatch")
        return raw

    for entry in state["files"]:
        body = read(entry["source"])
        read(entry["index_source"])
        submissions = json.loads(read(entry["submissions_source"]))
        rows = submissions.get("filings", {}).get("recent", submissions)
        for key in ("form", "accessionNumber", "reportDate", "acceptanceDateTime", "primaryDocument"):
            if rows[key][entry["row"]] != entry[key]:
                raise ValueError("Frozen submissions mismatch")
        if entry["parser"] != PARSER_VERSION:
            raise ValueError("Parser version mismatch")
        if entry["form"] == "10-K" and entry["parse_status"] == "PASSED":
            sections = parse(body)
            for evidence in entry["evidence"]:
                item = evidence["item"]
                if dict(item=item, **sections[item]) != evidence:
                    raise ValueError("Frozen evidence mismatch")
    return {"status": "REPLAY_CONSISTENT", "files": len(state["files"]),
            "collection_status": state["status"], "historical_PIT": False}


def main():
    parser = argparse.ArgumentParser(description="Manual one-shot SEC collection; sends real HTTP only with --execute")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path, default=Path(".sec-local"))
    parser.add_argument("--replay", type=Path, help="Offline verification of one frozen run manifest")
    args = parser.parse_args()
    if args.replay:
        if args.execute:
            parser.error("Choose replay or execute")
        print(canonical(replay(args.replay)))
        return 0
    if not args.execute:
        parser.error("Explicit --execute required")
    email = os.environ.get("SEC_CONTACT_EMAIL", "")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        parser.error("Set SEC_CONTACT_EMAIL in local environment")
    # One machine/user lock also covers invocations choosing different outputs.
    lock = Path.home() / ".tenseat-sec-download.lock"
    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("SEC collector lock exists; check running process before manually clearing stale lock")
    try:
        handle.write(str(os.getpid()))
        handle.close()
        collector = Collector(args.output, "TenSeatResearch " + email)
        result = collector.collect()
    finally:
        handle.close()
        lock.unlink()
    print(canonical({"report": str(collector.path), "status": result["status"]}))
    return 0 if result["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
