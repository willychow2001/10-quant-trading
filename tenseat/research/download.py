"""Manually invoked SEC sample collector. No model, ledger, or scheduler imports."""
import argparse
import hashlib
import json
import multiprocessing as mp
import os
import re
import time
from datetime import date, datetime, timezone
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
    if not isinstance(url, str) or re.search(r"[\s\x00-\x1f\x7f@?#]", url):
        raise ValueError("Unsafe SEC URL")
    p = urlsplit(url)
    if (p.scheme != "https" or p.netloc not in {h + port for h in HOSTS for port in ("", ":443")}
            or p.username or p.password or p.fragment or p.query
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", p.path)
            or any(x in (".", "..") for x in p.path.split("/"))):
        raise ValueError("Unsafe SEC URL")
    return url


def atomic(path, raw):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(raw)
    temp.replace(path)


def cached(cache, url, limit):
    key = sha(url.encode())
    meta = json.loads((cache / (key + ".json")).read_text(encoding="utf-8"))
    if not isinstance(meta, dict) or meta["source"] != url or meta["status"] != 200:
        raise ValueError("Invalid cache metadata")
    safe_url(meta["final_url"])
    if not isinstance(meta["retrieved_at"], str):
        raise ValueError("Invalid cache retrieval time")
    instant(meta["retrieved_at"])
    path = cache / (key + ".raw")
    if path.stat().st_size > limit:
        raise ValueError("Oversized cache")
    raw = path.read_bytes()
    if sha(raw) != meta["hash"]:
        raise ValueError("Frozen source hash mismatch")
    return raw, meta


def time_status(index, accepted):
    try:
        from zoneinfo import ZoneInfo
        stamps = re.findall(r"Accepted\s*</div>\s*<div[^>]*>\s*([^<]+)", index.decode("utf-8"), re.I)
        if len(stamps) != 1 or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", stamps[0].strip()):
            return "TIME_UNVERIFIED"
        stamp = datetime.fromisoformat(stamps[0].strip()).replace(tzinfo=ZoneInfo("America/New_York"))
        if (stamp.utcoffset() == stamp.replace(fold=1).utcoffset()
                and stamp.astimezone(timezone.utc).astimezone(stamp.tzinfo).replace(tzinfo=None) == stamp.replace(tzinfo=None)
                and stamp == instant(accepted)):
            return "CROSSCHECKED_ACCEPTANCE"
    except (ValueError, KeyError, TypeError):
        pass
    return "TIME_UNVERIFIED"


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
        try:
            return cached(self.cache, url, self.max_bytes)
        except (OSError, ValueError, KeyError, TypeError):
            pass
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
                if headers.get("content-encoding", "identity").lower() != "identity":
                    raise Stop("UNSUPPORTED_ENCODING")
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
                    location = headers.get("location", "")
                    if not location.strip() or re.search(r"[\s\x00-\x1f\x7f@?#]", location):
                        raise Stop("INVALID_REDIRECT")
                    redirects += 1
                    if redirects > 5:
                        raise Stop("REDIRECT_LIMIT")
                    current = safe_url(urljoin(current, location))
                    continue
                if status in (408, 500, 502, 503, 504):
                    raise OSError("Temporary HTTP error")
                if status != 200:
                    raise Stop("HTTP_" + str(status))
                if headers.get("content-encoding", "identity").lower() != "identity":
                    raise Stop("UNSUPPORTED_ENCODING")
                meta = {"source": url, "final_url": current, "status": status,
                        "hash": sha(raw), "retrieved_at": self.now()}
                atomic(raw_path, raw)
                atomic(meta_path, canonical(meta).encode("utf-8"))
                return raw, meta
            except (OSError, EOFError, TimeoutError):
                self.remaining()
                if self.requests >= self.max_requests:
                    raise Stop("HTTP_CAP")
                if self.bytes >= self.max_bytes:
                    raise Stop("BYTE_CAP")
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
                rows = self.rows(data["filings"]["recent"], provenance, form)
                # Older submissions files are metadata only, fetched only if needed.
                for older in data["filings"].get("files", []):
                    if len(self.select(rows, form)) >= 2:
                        break
                    old_url = "https://data.sec.gov/submissions/" + older["name"]
                    old, old_meta = self.get(old_url)
                    rows += self.rows(json.loads(old), old_meta, form)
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
                    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.html?", doc, re.I):
                        raise Stop("UNSUPPORTED_DOCUMENT")
                    root = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
                    body, source = self.get(root + doc)
                    index, index_source = self.get(root + accession + "-index.html")
                    entry = dict(row, company=name, source=source, index_source=index_source,
                                 parser=PARSER_VERSION, evidence=[], time_status="TIME_UNVERIFIED")
                    entry["time_status"] = time_status(index, row["acceptanceDateTime"])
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
                        self.remaining()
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

    def rows(self, data, provenance, form=None):
        fields = ("form", "accessionNumber", "reportDate", "acceptanceDateTime", "primaryDocument")
        count = len(data["form"])
        if any(len(data[f]) != count for f in fields):
            raise Stop("INVALID_SUBMISSIONS")
        forms = {form, form + "/A"} if form else {"10-K", "10-K/A", "20-F", "20-F/A"}
        result = []
        for i in range(count):
            if data["form"][i] not in forms:
                continue
            if instant(data["acceptanceDateTime"][i]) <= instant(self.state["cutoff"]):
                result.append(dict({f: data[f][i] for f in fields}, submissions_source=provenance, row=i))
        return result

    @staticmethod
    def select(rows, form):
        periods = {}
        for row in sorted(rows, key=lambda r: instant(r["acceptanceDateTime"]), reverse=True):
            if row["form"] == form:
                period = row["reportDate"]
                if not isinstance(period, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
                    raise ValueError("Invalid reportDate")
                date.fromisoformat(period)
                periods.setdefault(row["reportDate"], row)
        return [periods[p] for p in sorted(periods, reverse=True)[:2]]


def replay(path):
    """Verify frozen cache bytes and evidence with no transport construction."""
    path = Path(path)
    state = json.loads(path.read_text(encoding="utf-8"))
    cache = path.parent / "cache"
    if state.get("historical_PIT") is not False or not isinstance(state.get("files"), list):
        raise ValueError("Invalid frozen manifest")
    cutoff = instant(state["cutoff"])
    if state["status"] == "PASSED" and len(state["files"]) != 6:
        raise ValueError("Passing collection requires six files")
    identities = set()

    def read(source):
        safe_url(source["source"])
        raw, metadata = cached(cache, source["source"], 200 * 1024**2)
        if metadata != source:
            raise ValueError("Frozen cache metadata mismatch")
        return raw

    for entry in state["files"]:
        body = read(entry["source"])
        index = read(entry["index_source"])
        company = next((c for c in COMPANIES if c[0] == entry["company"]), None)
        if company is None or entry["form"] != company[2]:
            raise ValueError("Invalid company/form")
        cik = company[1]
        accession, document = entry["accessionNumber"], entry["primaryDocument"]
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
            raise ValueError("Invalid accession")
        root = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
        if entry["source"]["source"] != root + document or entry["index_source"]["source"] != root + accession + "-index.html":
            raise ValueError("Source identity mismatch")
        submissions_url = entry["submissions_source"]["source"]
        if not re.fullmatch(r"https://data\.sec\.gov/submissions/CIK" + cik + r"(?:-submissions-\d{3})?\.json", submissions_url):
            raise ValueError("Submissions identity mismatch")
        if instant(entry["acceptanceDateTime"]) > cutoff:
            raise ValueError("Acceptance after cutoff")
        if any(instant(source["retrieved_at"]) < instant(entry["acceptanceDateTime"])
               for source in (entry["source"], entry["index_source"], entry["submissions_source"])):
            raise ValueError("Retrieval before acceptance")
        Collector.select([entry], entry["form"])
        identity = (entry["company"], entry["reportDate"])
        if identity in identities:
            raise ValueError("Duplicate company period")
        identities.add(identity)
        if entry["time_status"] == "CROSSCHECKED_ACCEPTANCE" and time_status(index, entry["acceptanceDateTime"]) != entry["time_status"]:
            raise ValueError("Cannot reverify index acceptance (including missing timezone data)")
        if state["status"] == "PASSED" and (entry["time_status"] != "CROSSCHECKED_ACCEPTANCE" or
                entry["parse_status"] != ("UNSUPPORTED" if entry["form"] == "20-F" else "PASSED")):
            raise ValueError("Passing collection gates contradicted")
        submissions = json.loads(read(entry["submissions_source"]))
        rows = submissions.get("filings", {}).get("recent", submissions)
        for key in ("form", "accessionNumber", "reportDate", "acceptanceDateTime", "primaryDocument"):
            if rows[key][entry["row"]] != entry[key]:
                raise ValueError("Frozen submissions mismatch")
        if entry["parser"] != PARSER_VERSION:
            raise ValueError("Parser version mismatch")
        if entry["form"] == "10-K" and entry["parse_status"] == "PASSED":
            if not entry["evidence"]:
                raise ValueError("Passing 10-K requires evidence")
            sections = parse(body)
            for evidence in entry["evidence"]:
                if len(evidence["text"]) < 80:
                    raise ValueError("Evidence too short")
                item = evidence["item"]
                if dict(item=item, **sections[item]) != evidence:
                    raise ValueError("Frozen evidence mismatch")
    if state["status"] == "PASSED" and any(sum(e["company"] == name for e in state["files"]) != 2 for name, _, _ in COMPANIES):
        raise ValueError("Passing collection requires two periods per company")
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
        lock.unlink(missing_ok=True)
    print(canonical({"report": str(collector.path), "status": result["status"]}))
    return 0 if result["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
