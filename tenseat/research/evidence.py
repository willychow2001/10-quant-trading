"""Local SEC fixture provenance, conservative time checks and Item comparison."""
import difflib
import json
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .common import digest, instant
from .parser import PARSER_VERSION, parse

FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}


def filing_period(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Invalid canonical period_end")
    return date.fromisoformat(value)


def source_status(metadata, accepted, boundary=None):
    """Observation times describe the archived body version, not its URL history."""
    root = ("https://www.sec.gov/Archives/edgar/data/" + str(int(metadata["cik"])) + "/"
            + metadata["accession"].replace("-", "") + "/")
    expected = {"submissions": {"https://data.sec.gov/submissions/CIK" + metadata["cik"] + ".json"},
                "index": {root + metadata["accession"] + "-index.html"},
                "sgml": {root + metadata["accession"] + ".txt", root + metadata["accession"] + "-index-headers.html"}}
    sources = metadata.get("time_sources", [])
    if not isinstance(sources, list) or not all(isinstance(source, dict) for source in sources):
        return "TIME_UNVERIFIED"
    kinds = [source.get("kind") for source in sources]
    if not {"submissions", "index"} <= set(kinds) or len(kinds) != len(set(kinds)):
        return "TIME_UNVERIFIED"
    for source in sources:
        if not {"first_seen", "fetched_at", "url"} <= source.keys():
            return "INCOMPLETE_PROVENANCE"
        first, fetched = instant(source["first_seen"]), instant(source["fetched_at"])
        if source["url"] not in expected.get(source["kind"], set()) or not accepted <= first <= fetched:
            return "TIME_UNVERIFIED"
        if boundary is not None and fetched > boundary:
            return "AFTER_CUTOFF"
    return "VALID"


def acceptance(metadata):
    """All available candidates must agree; acceptance is not dissemination."""
    candidates = []
    try:
        sources = metadata.get("time_sources", [])
        kinds = [source["kind"] for source in sources]
        if len(kinds) != len(set(kinds)) or not {"submissions", "index"} <= set(kinds):
            return None, "TIME_UNVERIFIED"
        for source in sources:
            if source.get("http_status") != 200:
                return None, "TIME_UNVERIFIED"
            if source["kind"] == "submissions":
                recent = json.loads(source["raw"])["filings"]["recent"]
                accessions = recent["accessionNumber"]
                stamps = recent["acceptanceDateTime"]
                if len(accessions) != len(stamps) or accessions.count(metadata["accession"]) != 1:
                    return None, "TIME_UNVERIFIED"
                value = stamps[accessions.index(metadata["accession"])]
                if value != metadata.get("submissions_accepted"):
                    return None, "TIME_UNVERIFIED"
            elif source["kind"] == "index":
                values = re.findall(r"Accepted\s*</div>\s*<div[^>]*>\s*([^<]+)", source["raw"], re.I)
                if values != [metadata.get("index_accepted")]:
                    return None, "TIME_UNVERIFIED"
            elif source["kind"] == "sgml":
                values = re.findall(r"<ACCEPTANCE-DATETIME>\s*(\d{14})\b", source["raw"], re.I)
                if values != [metadata.get("sgml_accepted")]:
                    return None, "TIME_UNVERIFIED"
            else:
                return None, "TIME_UNVERIFIED"
        for field in ("submissions_accepted", "index_accepted"):
            if metadata.get(field):
                candidates.append(instant(metadata[field]))
        if metadata.get("sgml_accepted"):
            if metadata.get("sgml_timezone_basis") != "America/New_York":
                return None, "TIME_UNVERIFIED"
            naive = datetime.strptime(metadata["sgml_accepted"], "%Y%m%d%H%M%S")
            zone = ZoneInfo("America/New_York")
            a, b = naive.replace(tzinfo=zone, fold=0), naive.replace(tzinfo=zone, fold=1)
            if a.utcoffset() != b.utcoffset() or a.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != naive:
                return None, "TIME_UNVERIFIED"
            candidates.append(a.astimezone(timezone.utc))
    except (ValueError, KeyError, TypeError, ZoneInfoNotFoundError):
        return None, "TIME_UNVERIFIED"
    if len(candidates) < 2 or len(set(candidates)) != 1:
        return None, "TIME_UNVERIFIED"
    return candidates[0], "CROSSCHECKED_ACCEPTANCE"


def ingest(raw, metadata):
    """Caller supplies local archived metadata; does not authenticate SEC origin."""
    required = {"cik", "accession", "document", "url", "form", "period_end", "first_seen", "fetched_at",
                "archive_mode", "http_status"}
    if not required <= metadata.keys():
        raise ValueError("Incomplete artifact metadata")
    if len(json.dumps(metadata).encode()) > 256_000:
        raise ValueError("Provenance metadata byte limit")
    if metadata["form"] not in FORMS:
        raise ValueError("UNSUPPORTED form")
    if not re.fullmatch(r"\d{10}", metadata["cik"]) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", metadata["accession"]):
        raise ValueError("Invalid SEC identity")
    filing_period(metadata["period_end"])
    expected = ("https://www.sec.gov/Archives/edgar/data/" + str(int(metadata["cik"])) + "/"
                + metadata["accession"].replace("-", "") + "/" + metadata["document"])
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.html?", metadata["document"]) or metadata["url"] != expected:
        raise ValueError("Canonical SEC document URL mismatch")
    if metadata["http_status"] != 200 or metadata["archive_mode"] not in {"forward", "reconstructed"}:
        raise ValueError("Incomplete retrieval or archive mode")
    first, fetched = instant(metadata["first_seen"]), instant(metadata["fetched_at"])
    if first > fetched:
        raise ValueError("Invalid retrieval chronology")
    accepted, confidence = acceptance(metadata)
    if accepted and (fetched < accepted or first < accepted):
        confidence = "TIME_UNVERIFIED"
    if accepted:
        try:
            if source_status(metadata, accepted) != "VALID":
                confidence = "TIME_UNVERIFIED"
        except (ValueError, TypeError, KeyError):
            confidence = "TIME_UNVERIFIED"
    raw_hash = digest(raw)
    artifact = {"metadata": dict(metadata), "raw_hash": raw_hash, "parser": PARSER_VERSION,
                "acceptance_confidence": confidence,
                "accepted_at": accepted.isoformat() if accepted else None,
                # Coarse issuer family avoids optimistic cross-accession independence.
                "family": "issuer:" + metadata["cik"], "dependencies": []}
    artifact["provenance_hashes"] = {source["kind"]: digest(source["raw"].encode("utf-8"))
                                     for source in metadata.get("time_sources", [])}
    artifact["id"] = digest(artifact)
    artifact["spans"] = {}
    for key, section in parse(raw).items():
        span = {"artifact": artifact["id"], "item": key, **section, "parser": PARSER_VERSION,
                "family": artifact["family"]}
        span["id"] = digest(span)
        artifact["spans"][key] = span
    return artifact


def eligible(artifact, cutoff):
    meta = artifact["metadata"]
    boundary = instant(cutoff)
    if artifact["acceptance_confidence"] != "CROSSCHECKED_ACCEPTANCE":
        return False, "TIME_UNVERIFIED"
    if meta["archive_mode"] != "forward":
        return False, "PIT_RECONSTRUCTED"
    try:
        accepted = instant(artifact["accepted_at"])
        first, fetched = instant(meta["first_seen"]), instant(meta["fetched_at"])
        if not accepted <= first <= fetched:
            return False, "TIME_UNVERIFIED"
        if fetched > boundary:
            return False, "AFTER_CUTOFF"
        status = source_status(meta, accepted, boundary)
        if status != "VALID":
            return False, status
    except (ValueError, TypeError, KeyError):
        return False, "TIME_UNVERIFIED"
    return True, "PIT_VERIFIED_LOCAL_ARCHIVE"


def effective(base, amendments, cutoff):
    """Full-Item overlays only, with explicit fixture scope and completeness."""
    if base["metadata"]["form"].endswith("/A"):
        raise ValueError("Base cannot be amendment")
    if not eligible(base, cutoff)[0]:
        raise ValueError(eligible(base, cutoff)[1])
    view = dict(base["spans"])
    previous = instant(base["accepted_at"])
    for amendment in amendments:
        meta = amendment["metadata"]
        if (meta["form"] != base["metadata"]["form"] + "/A" or meta["cik"] != base["metadata"]["cik"]
                or filing_period(meta["period_end"]) != filing_period(base["metadata"]["period_end"])
                or meta.get("amends_accession") != base["metadata"]["accession"]):
            raise ValueError("Amendment identity mismatch")
        if not eligible(amendment, cutoff)[0]:
            raise ValueError(eligible(amendment, cutoff)[1])
        if instant(amendment["accepted_at"]) <= previous:
            raise ValueError("Ambiguous amendment ordering")
        previous = instant(amendment["accepted_at"])
        scope = meta.get("amended_items")
        if not isinstance(scope, list) or not scope or not all(isinstance(item, str) for item in scope) or len(scope) != len(set(scope)) or set(scope) != set(amendment["spans"]) or meta.get("full_items") is not True:
            raise ValueError("PARTIAL_PARSE: unclear amendment scope")
        if any(item not in view for item in scope):
            raise ValueError("Unknown amended Item")
        view.update(amendment["spans"])
    return view


def comparison(prior, current, prior_view, current_view, cutoff):
    a, b = prior["metadata"], current["metadata"]
    if a["cik"] != b["cik"] or a["form"] != b["form"] or a["accession"] == b["accession"] or filing_period(a["period_end"]) >= filing_period(b["period_end"]):
        raise ValueError("Incomparable filing identity")
    # A quarter identifier is explicit; no fiscal-calendar inference.
    if a.get("fiscal_quarter") != b.get("fiscal_quarter") or not a.get("fiscal_quarter"):
        raise ValueError("Same-quarter alignment required")
    changes = []
    for item in sorted(set(prior_view) | set(current_view)):
        old, new = prior_view.get(item), current_view.get(item)
        changes.append({"item": item, "prior": old, "current": new,
                        "diff": list(difflib.unified_diff((old or {}).get("text", "").splitlines(),
                                                        (new or {}).get("text", "").splitlines(), lineterm=""))})
    return {"version": "sec-items-v1", "cutoff": cutoff, "changes": changes,
            "coverage": "Selected parsed Items only; no complete-filing or numeric-context claim",
            "numeric_comparison": "UNSUPPORTED: prior-as-filed / new comparative / current contexts require manual review"}


def join_fact(fact, artifacts, cutoff):
    """Companyfacts date-only filed never grants availability or context validity."""
    matches = [a for a in artifacts if a["metadata"]["accession"] == fact.get("accn")]
    if len(matches) != 1 or not eligible(matches[0], cutoff)[0]:
        raise ValueError("Unverified accession join")
    return {"fact": fact, "artifact": matches[0]["id"], "status": "CONTEXT_UNVERIFIED_NOT_SUPPORT"}
