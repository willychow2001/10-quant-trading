"""Explicit, single-shot Gate D Neon path. Never imported by subscription."""
import argparse
import contextvars
import http.client
import json
import os
import re
import ssl
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import neon_budget as budget
from .research.common import canonical, digest, instant
from .subscription import Adapter, fixture, manifest

DIAG_SCHEMA = "neon-diag-v1"
MAX_DIAG_BYTES = 1024
USAGE_REQUIRED_KEYS = (
    "promptTokenCount",
    "thoughtsTokenCount",
    "candidatesTokenCount",
    "totalTokenCount",
)
USAGE_INT_KEYS = USAGE_REQUIRED_KEYS + (
    "cachedContentTokenCount",
    "toolUsePromptTokenCount",
)
SAFE_FINISH_REASONS = frozenset({
    "FINISH_REASON_UNSPECIFIED", "STOP", "MAX_TOKENS", "SAFETY",
    "RECITATION", "LANGUAGE", "OTHER", "BLOCKLIST",
    "PROHIBITED_CONTENT", "SPII", "MALFORMED_FUNCTION_CALL",
    "IMAGE_SAFETY", "UNEXPECTED_TOOL_CALL", "TOO_MANY_TOOL_CALLS",
})
_ACTIVE_DIAG = contextvars.ContextVar("neon_diag", default=None)
_SSL_ERROR = ssl.SSLError
_STAGE_ENUM = frozenset({
    "RESERVE", "DEADLINE", "CONNECT", "REQUEST", "POST", "STATUS",
    "BODY", "PARSE", "METER", "OUTPUT", "SEAL", "LEDGER", "COMPLETE",
})
_TRANSPORT_ENUM = frozenset({"NOT_SENT", "UNKNOWN_0_OR_1", "RESPONSE_RECEIVED"})
_OUTCOME_ENUM = frozenset({None, "BLOCKED", "UNKNOWN", "BREACH", "SEALED_AWAITING_INVOICE"})
_USAGE_STATE_ENUM = frozenset({None, "UNKNOWN", "BREACH", "METERED"})
_ERROR_ENUM = frozenset({
    "NONE", "EXPIRED", "RESERVE_BLOCKED", "TIMEOUT", "CONNECTION_ERROR",
    "TLS_ERROR", "HTTP_STATUS_INVALID", "HTTP_STATUS_ERROR", "HTTP_FRAMING",
    "JSON_PARSE", "USAGE_MISSING", "USAGE_UNSUPPORTED", "USAGE_DETAILS",
    "USAGE_INVALID", "MODEL_OR_TIER_BREACH", "CANDIDATES_INVALID",
    "FINISH_REASON", "PARTS_INVALID", "PART_INVALID", "OUTPUT_PARSE",
    "OUTPUT_INVALID", "INTERNAL_ERROR",
})
_FRAMING_ENUM = frozenset({
    None, "FRAMING", "LENGTH", "SIZE", "SHORT", "CHUNK", "CHUNKS",
    "CONTENT_ENCODING", "HEADER_DEFECT",
})
_MISSING_FIELD_ENUM = frozenset({None, "usageMetadata", *USAGE_REQUIRED_KEYS})


def _diag_file(db_path, identity):
    p = Path(db_path)
    return p.with_name(f"{p.name}.neon-diag-{digest(identity)[:16]}.json")


def diag_path(store, identity):
    row = store.db.execute("PRAGMA database_list").fetchone()
    if not row or not row[2]:
        return None
    return _diag_file(row[2], identity)


def _new_diag(identity, request_hash, wire_hash, attempt_utc):
    return {
        "schema": DIAG_SCHEMA,
        "phase": "IN_PROGRESS",
        "outcome": None,
        "identity_hash": digest(identity),
        "request_hash": request_hash,
        "wire_hash": wire_hash,
        "attempt_utc": attempt_utc,
        "recorded_utc": attempt_utc,
        "elapsed_ms": 0,
        "stage": "RESERVE",
        "error": "NONE",
        "transport": "NOT_SENT",
        "http_version": None,
        "http_status": None,
        "content_encoding_present": False,
        "framing_code": None,
        "response_bytes": None,
        "model_match": None,
        "service_tier_ok": None,
        "usage": None,
        "missing_field": None,
        "extra_usage_field_count": None,
        "candidate_count": None,
        "finish_reason": None,
        "part_count": None,
        "has_thought_part": None,
        "unknown_part_field_count": None,
        "usage_state": None,
        "_substage": None,
    }


def _opt_int(value, hi):
    return value if type(value) is int and 0 <= value <= hi else None


def _opt_bool(value):
    return value if type(value) is bool else None


def _hex64(value):
    return value if type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) else None


def _safe_diag(record):
    # Rebuild strictly from allowlisted fields. Never copy raw provider or error strings.
    usage = None
    if isinstance(record.get("usage"), dict):
        cleaned = {
            k: record["usage"][k]
            for k in USAGE_INT_KEYS
            if k in record["usage"] and type(record["usage"][k]) is int and 0 <= record["usage"][k] <= 10_000_000
        }
        usage = cleaned or None
    fr = record.get("finish_reason")
    if fr is not None and fr not in SAFE_FINISH_REASONS and fr != "UNRECOGNIZED":
        fr = "UNRECOGNIZED"
    http_status = _opt_int(record.get("http_status"), 599)
    if http_status is not None and http_status < 100:
        http_status = None
    http_version = record.get("http_version")
    if http_version not in (None, "HTTP/1.0", "HTTP/1.1"):
        http_version = None
    safe = {
        "schema": DIAG_SCHEMA,
        "phase": "FINAL" if record.get("phase") == "FINAL" else "IN_PROGRESS",
        "outcome": record.get("outcome") if record.get("outcome") in _OUTCOME_ENUM else None,
        "identity_hash": _hex64(record.get("identity_hash")),
        "request_hash": _hex64(record.get("request_hash")),
        "wire_hash": _hex64(record.get("wire_hash")),
        "attempt_utc": record.get("attempt_utc") if type(record.get("attempt_utc")) is str else None,
        "recorded_utc": record.get("recorded_utc") if type(record.get("recorded_utc")) is str else None,
        "elapsed_ms": _opt_int(record.get("elapsed_ms"), 86_400_000) or 0,
        "stage": record.get("stage") if record.get("stage") in _STAGE_ENUM else "POST",
        "error": record.get("error") if record.get("error") in _ERROR_ENUM else "INTERNAL_ERROR",
        "transport": record.get("transport") if record.get("transport") in _TRANSPORT_ENUM else "UNKNOWN_0_OR_1",
        "http_version": http_version,
        "http_status": http_status,
        "content_encoding_present": bool(record.get("content_encoding_present")),
        "framing_code": record.get("framing_code") if record.get("framing_code") in _FRAMING_ENUM else None,
        "response_bytes": _opt_int(record.get("response_bytes"), 65536),
        "model_match": _opt_bool(record.get("model_match")),
        "service_tier_ok": _opt_bool(record.get("service_tier_ok")),
        "usage": usage,
        "missing_field": record.get("missing_field") if record.get("missing_field") in _MISSING_FIELD_ENUM else None,
        "extra_usage_field_count": _opt_int(record.get("extra_usage_field_count"), 999),
        "candidate_count": _opt_int(record.get("candidate_count"), 999),
        "finish_reason": fr,
        "part_count": _opt_int(record.get("part_count"), 999),
        "has_thought_part": _opt_bool(record.get("has_thought_part")),
        "unknown_part_field_count": _opt_int(record.get("unknown_part_field_count"), 999),
        "usage_state": record.get("usage_state") if record.get("usage_state") in _USAGE_STATE_ENUM else None,
    }
    if len(canonical(safe).encode("utf-8")) <= MAX_DIAG_BYTES:
        return safe
    return {
        "schema": DIAG_SCHEMA,
        "phase": safe["phase"],
        "outcome": safe["outcome"],
        "stage": safe["stage"],
        "error": safe["error"],
        "transport": safe["transport"],
        "http_status": safe["http_status"],
        "usage_state": safe["usage_state"],
        "recorded_utc": safe["recorded_utc"],
        "truncated": True,
    }


def read_diag(path):
    if path is None:
        return None
    try:
        p = Path(path)
        if p.is_symlink() or not p.is_file():
            return None
        with p.open("rb") as stream:
            data = stream.read(MAX_DIAG_BYTES + 1)
        if len(data) > MAX_DIAG_BYTES:
            return None
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=budget.unique)
        if not isinstance(obj, dict) or obj.get("schema") != DIAG_SCHEMA:
            return None
        return obj
    except Exception:
        return None


def _write_diag(target, record):
    if target is None:
        return False
    tmp = None
    try:
        p = Path(target)
        if p.is_symlink() or p.is_dir() or not p.parent.is_dir():
            return False
        existing = read_diag(p)
        if existing is not None and existing.get("phase") == "FINAL":
            return False
        payload = canonical(_safe_diag(record)).encode("utf-8")
        if len(payload) > MAX_DIAG_BYTES:
            return False
        tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, p)
        tmp = None
        return True
    except Exception:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        return False


def _classify_error(stage, exc, diag):
    # Map strictly by stage, exception type, and internal literal codes. Never inspect str(exc).
    if diag.get("error") not in (None, "NONE"):
        return diag["error"]
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, _SSL_ERROR):
        return "TLS_ERROR"
    if isinstance(exc, (ConnectionError, OSError)):
        return "CONNECTION_ERROR"
    if stage == "RESERVE":
        return "RESERVE_BLOCKED"
    if stage == "DEADLINE":
        return "EXPIRED"
    if stage == "STATUS":
        if isinstance(exc, http.client.HTTPException):
            return "HTTP_FRAMING"
        return "HTTP_STATUS_INVALID"
    if stage == "BODY":
        if diag.get("framing_code"):
            return "HTTP_FRAMING"
        return "HTTP_FRAMING" if isinstance(exc, (ValueError, http.client.HTTPException)) else "INTERNAL_ERROR"
    if stage == "PARSE":
        if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, ValueError)):
            return "JSON_PARSE"
        return "INTERNAL_ERROR"
    if stage == "METER":
        if isinstance(exc, KeyError):
            return "USAGE_MISSING"
        code = exc.args[0] if isinstance(exc, ValueError) and exc.args and type(exc.args[0]) is str else None
        return {
            "UNSUPPORTED_USAGE": "USAGE_UNSUPPORTED",
            "DETAILS": "USAGE_DETAILS",
            "USAGE": "USAGE_INVALID",
        }.get(code, "USAGE_INVALID" if isinstance(exc, (ValueError, TypeError)) else "INTERNAL_ERROR")
    if stage == "OUTPUT":
        if diag.get("_substage") == "OUTPUT_PARSE" and isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, ValueError)):
            return "OUTPUT_PARSE"
        code = exc.args[0] if isinstance(exc, ValueError) and exc.args and type(exc.args[0]) is str else None
        if isinstance(exc, KeyError):
            return "CANDIDATES_INVALID" if diag.get("candidate_count") is None else "PARTS_INVALID"
        if code == "CANDIDATES":
            return "CANDIDATES_INVALID"
        if code == "PART":
            return "PART_INVALID"
        if code == "INCOMPLETE":
            fr = diag.get("finish_reason")
            if fr is not None and fr != "STOP":
                return "FINISH_REASON"
            return "PARTS_INVALID"
        if code == "INVALID":
            return "OUTPUT_INVALID"
        return "OUTPUT_INVALID" if isinstance(exc, (ValueError, TypeError)) else "INTERNAL_ERROR"
    if isinstance(exc, http.client.HTTPException):
        return "HTTP_FRAMING"
    return "INTERNAL_ERROR"


def manifests():
    gemini = manifest("gemini", "neon-api")
    gemini.update(model=budget.MODEL, provenance="NEON_API_LOCAL_UNATTESTED",
                  parameters={"thinkingLevel": "LOW", "maxOutputTokens": budget.OUTPUT,
                              "candidateCount": 1, "tier": "standard", "price": budget.VERSION})
    gemini["cost"].update(api_cash="SEE_SEPARATE_LEDGER")
    return {"gemini": gemini, "gpt": manifest("gpt", "recorded")}


class NeonAdapter(Adapter):
    last_diag = None

    @staticmethod
    def _validate_manifest(value, seat):
        if canonical(value) != canonical(manifests()[seat]):
            raise ValueError("CONTROL")


def now():
    return datetime.now(timezone.utc).isoformat()


def wire(bundle):
    text = ("Return only one JSON object with status and claims. Follow the prompt field. "
            + canonical(bundle))
    body = {"contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"candidateCount": 1, "maxOutputTokens": budget.OUTPUT,
                                 "thinkingConfig": {"thinkingLevel": "LOW"},
                                 "responseMimeType": "application/json"}}
    data = canonical(body).encode()
    if len(data) > 32000:
        raise ValueError("INPUT")
    return data


def _body(response):
    diag = _ACTIVE_DIAG.get()
    headers = response.headers
    lengths = headers.get_all("Content-Length", [])
    encodings = headers.get_all("Transfer-Encoding", [])
    has_ce = bool(headers.get_all("Content-Encoding"))
    if diag is not None:
        diag["content_encoding_present"] = has_ce
    if headers.defects:
        if diag is not None:
            diag["framing_code"] = "HEADER_DEFECT"
        raise ValueError("FRAMING")
    if has_ce:
        if diag is not None:
            diag["framing_code"] = "CONTENT_ENCODING"
        raise ValueError("FRAMING")
    if not encodings:
        if len(lengths) != 1 or not re.fullmatch("[0-9]{1,5}", lengths[0]):
            if diag is not None:
                diag["framing_code"] = "LENGTH"
            raise ValueError("LENGTH")
        size = int(lengths[0])
        if not 0 < size <= 65536:
            if diag is not None:
                diag["framing_code"] = "SIZE"
            raise ValueError("SIZE")
        data = response.read(size)
        if len(data) != size:
            if diag is not None:
                diag["framing_code"] = "SHORT"
                diag["response_bytes"] = _opt_int(len(data), 65536)
            raise ValueError("SHORT")
        if diag is not None:
            diag["response_bytes"] = len(data)
        return data
    if lengths or len(encodings) != 1 or encodings[0].lower() != "chunked":
        if diag is not None:
            diag["framing_code"] = "FRAMING"
        raise ValueError("FRAMING")
    # HTTPResponse accepts EOF in lieu of the final empty trailer line.
    # Require exact framing, bounded overhead, no extensions or trailers.
    fp = response.fp
    data = bytearray()
    for _ in range(1025):
        line = fp.readline(16)
        if not re.fullmatch(rb"[a-fA-F0-9]{1,8}\r\n", line):
            if diag is not None:
                diag["framing_code"] = "CHUNK"
            raise ValueError("CHUNK")
        size = int(line, 16)
        if size + len(data) > 65536:
            if diag is not None:
                diag["framing_code"] = "SIZE"
            raise ValueError("SIZE")
        chunk = fp.read(size)
        if len(chunk) != size or fp.read(2) != b"\r\n":
            if diag is not None:
                diag["framing_code"] = "SHORT"
                diag["response_bytes"] = _opt_int(len(data), 65536)
            raise ValueError("SHORT")
        if not size:
            if diag is not None:
                diag["response_bytes"] = len(data)
            return bytes(data)
        data.extend(chunk)
    if diag is not None:
        diag["framing_code"] = "CHUNKS"
    raise ValueError("CHUNKS")


class _NeonResponse(http.client.HTTPResponse):
    """Validate the one supported final status before http.client normalizes it."""

    status_checked = False

    def _read_status(self):
        # No Expect/Continue, upgrades, redirects or other response sequences.
        diag = _ACTIVE_DIAG.get()
        line = self.fp.readline(8193)
        if diag is not None and line:
            diag["transport"] = "RESPONSE_RECEIVED"
        match = re.fullmatch(rb"HTTP/1\.1 200 ([\t\x20-\x7e\x80-\xff]*)\r\n", line)
        if len(line) > 8192 or not match:
            if diag is not None:
                safe_line = (
                    re.fullmatch(rb"(HTTP/1\.[01]) ([1-5][0-9]{2}) ([\t\x20-\x7e\x80-\xff]*)\r\n", line)
                    if len(line) <= 8192 else None
                )
                if safe_line:
                    diag["http_version"] = safe_line[1].decode("ascii")
                    diag["http_status"] = int(safe_line[2])
                    diag["error"] = "HTTP_STATUS_INVALID" if safe_line[1] == b"HTTP/1.0" else "HTTP_STATUS_ERROR"
                else:
                    diag["error"] = "HTTP_STATUS_INVALID"
            raise ValueError("HTTP_STATUS")
        if diag is not None:
            diag["http_version"] = "HTTP/1.1"
            diag["http_status"] = 200
        self.status_checked = True
        return "HTTP/1.1", 200, match[1].decode("latin-1")


def _post(data, key):
    # No environment proxies, SSLKEYLOGFILE, SDK, redirects or retry loop.
    diag = _ACTIVE_DIAG.get()
    if diag is not None:
        diag["stage"] = "CONNECT"
        diag["transport"] = "NOT_SENT"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    conn = http.client.HTTPSConnection("generativelanguage.googleapis.com",
                                       timeout=30, context=context)
    conn.set_debuglevel(0)
    conn.response_class = _NeonResponse
    try:
        if callable(getattr(conn, "connect", None)) and getattr(conn, "sock", None) is None:
            conn.connect()
        if diag is not None:
            diag["stage"] = "REQUEST"
            diag["transport"] = "UNKNOWN_0_OR_1"
        conn.request("POST", "/v1beta/models/gemini-4-neon:generateContent", data,
                     {"Content-Type": "application/json", "x-goog-api-key": key})
        if diag is not None:
            diag["stage"] = "STATUS"
        response = conn.getresponse()
        if not isinstance(response, _NeonResponse) or not response.status_checked or response.status != 200:
            if diag is not None and diag.get("error") in (None, "NONE"):
                diag["error"] = "HTTP_STATUS_INVALID"
            raise ValueError("HTTP")
        if diag is not None:
            diag["stage"] = "BODY"
            diag["transport"] = "RESPONSE_RECEIVED"
        return _body(response)
    finally:
        conn.close()


def parse(raw):
    return json.loads(raw, object_pairs_hook=budget.unique)


def _check_optional(u, prompt, answer):
    cached = u.get("cachedContentTokenCount", 0)
    tools = u.get("toolUsePromptTokenCount", 0)
    if type(cached) is not int or not 0 <= cached <= prompt or type(tools) is not int or tools != 0:
        raise ValueError("USAGE")
    details = {"promptTokensDetails": prompt, "cacheTokensDetails": cached,
               "candidatesTokensDetails": answer, "toolUsePromptTokensDetails": 0}
    allowed = {"promptTokenCount", "thoughtsTokenCount", "candidatesTokenCount", "totalTokenCount",
               "cachedContentTokenCount", "toolUsePromptTokenCount", "serviceTier"}
    if set(u) - allowed - details.keys():
        raise ValueError("UNSUPPORTED_USAGE")
    for field, expected in details.items():
        if field not in u:
            continue
        rows = u[field]
        if type(rows) is not list or len(rows) > 1:
            raise ValueError("DETAILS")
        if not rows and expected == 0:
            continue
        [row] = rows
        if (set(row) != {"modality", "tokenCount"} or row["modality"] != "TEXT"
                or type(row["tokenCount"]) is not int or row["tokenCount"] != expected):
            raise ValueError("DETAILS")


def meter(response):
    diag = _ACTIVE_DIAG.get()
    if diag is not None and isinstance(response, dict):
        diag["model_match"] = response.get("modelVersion") == budget.MODEL
        um = response.get("usageMetadata")
        if not isinstance(um, dict):
            diag["missing_field"] = "usageMetadata"
        else:
            diag["service_tier_ok"] = um.get("serviceTier", "standard") in ("standard", "STANDARD")
            safe_usage = {
                k: um[k]
                for k in USAGE_INT_KEYS
                if k in um and type(um[k]) is int and 0 <= um[k] <= 10_000_000
            }
            diag["usage"] = safe_usage or None
            known_usage = set(USAGE_INT_KEYS) | {
                "serviceTier", "promptTokensDetails", "cacheTokensDetails",
                "candidatesTokensDetails", "toolUsePromptTokensDetails",
            }
            diag["extra_usage_field_count"] = min(len(set(um) - known_usage), 999)
            for req in USAGE_REQUIRED_KEYS:
                if req not in um:
                    diag["missing_field"] = req
                    break
    u = response["usageMetadata"]
    if (response.get("modelVersion") != budget.MODEL
            or u.get("serviceTier", "standard") not in ("standard", "STANDARD")
            or u.get("toolUsePromptTokenCount", 0) != 0):
        return None
    for field, limit in (("totalTokenCount", budget.CONTEXT),
                         ("promptTokenCount", budget.CONTEXT),
                         ("thoughtsTokenCount", budget.OUTPUT),
                         ("candidatesTokenCount", budget.OUTPUT)):
        if type(u.get(field)) is int and u[field] > limit:
            return None
    p, t, a, total = (u[k] for k in ("promptTokenCount", "thoughtsTokenCount",
                                     "candidatesTokenCount", "totalTokenCount"))
    if any(type(n) is not int or n < 0 for n in (p, t, a, total)):
        raise ValueError("USAGE")
    if p + t + a != total or t + a > budget.OUTPUT or not p or not a:
        return None
    _check_optional(u, p, a)
    return p, t, a, p * 3 + (t + a) * 15


def output(response, key):
    diag = _ACTIVE_DIAG.get()
    if diag is not None and isinstance(response, dict):
        cands = response.get("candidates")
        if isinstance(cands, list):
            diag["candidate_count"] = min(len(cands), 999)
            if len(cands) == 1 and isinstance(cands[0], dict):
                fr = cands[0].get("finishReason")
                if type(fr) is str:
                    diag["finish_reason"] = fr if fr in SAFE_FINISH_REASONS else "UNRECOGNIZED"
                content_obj = cands[0].get("content")
                if isinstance(content_obj, dict) and isinstance(content_obj.get("parts"), list):
                    parts_list = content_obj["parts"]
                    diag["part_count"] = min(len(parts_list), 999)
                    diag["has_thought_part"] = any(
                        isinstance(p, dict) and p.get("thought") is True for p in parts_list
                    )
                    if len(parts_list) == 1 and isinstance(parts_list[0], dict):
                        diag["unknown_part_field_count"] = min(
                            len(set(parts_list[0]) - {"text", "thought", "thoughtSignature"}), 999
                        )
    candidates = response["candidates"]
    if type(candidates) is not list or len(candidates) != 1:
        raise ValueError("CANDIDATES")
    candidate = candidates[0]
    content = candidate["content"]
    if (candidate["finishReason"] != "STOP" or type(content) is not dict
            or set(content) - {"role", "parts"} or content.get("role", "model") != "model"
            or type(content["parts"]) is not list or len(content["parts"]) != 1):
        raise ValueError("INCOMPLETE")
    part = content["parts"][0]
    # An opaque thought signature may accompany final text. Never replay it.
    if (type(part) is not dict or set(part) - {"text", "thought", "thoughtSignature"}
            or type(part.get("text")) is not str or part.get("thought", False) is not False
            or ("thoughtSignature" in part and type(part["thoughtSignature"]) is not str)):
        raise ValueError("PART")
    if diag is not None:
        diag["_substage"] = "OUTPUT_PARSE"
    value = parse(part["text"])
    if diag is not None:
        diag["_substage"] = None
    if (not isinstance(value, dict) or key in canonical(value)
            or len(canonical(value).encode()) > 8000):
        raise ValueError("INVALID")
    return value


def dispatch(store, identity, *, enabled=False, verified_price=None, cash_bound=False, diag_path=None):
    if enabled is not True or cash_bound is not True:
        return "DISABLED"
    try:
        return _dispatch(store, identity, verified_price, diag_path=diag_path)
    except Exception:
        return "BLOCKED_OR_UNKNOWN"


def _dispatch(store, identity, version, *, diag_path=None):
    budget.verify_price(version)
    bundles = store.bundles(identity)
    bundle = bundles["gemini"]
    # Reconstruct both bundles from the fixed synthetic fixture before spending.
    check = NeonAdapter()
    try:
        expected = check.freeze(identity, bundle["nonce"], fixture(), manifests(),
                                deadline=bundle["deadline"])
        if canonical(expected) != canonical(bundles) or instant(now()) > instant(bundle["deadline"]):
            raise ValueError("BINDING")
    finally:
        check.close()
    data = wire(bundle)
    key = os.environ.get("GEMINI_API_KEY", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{20,256}", key) or key.encode() in data:
        return "BLOCKED"
    if not store.begin(identity, "gemini", now()):
        return "ALREADY_STARTED_OR_EXPIRED"
    target = diag_path if diag_path is not None else globals()["diag_path"](store, identity)
    attempt_utc = now()
    t0 = time.monotonic()
    diag = _new_diag(identity, digest(bundle), digest(data), attempt_utc)
    token = _ACTIVE_DIAG.set(diag)
    reserved = False
    sealed = False
    recorded = False
    finalized = False

    def finalize(outcome, usage_state, error=None):
        nonlocal finalized
        if finalized:
            return
        diag["phase"] = "FINAL"
        diag["outcome"] = outcome
        diag["usage_state"] = usage_state
        if error is not None:
            diag["error"] = error
        diag["recorded_utc"] = now()
        diag["elapsed_ms"] = max(0, min(int((time.monotonic() - t0) * 1000), 86_400_000))
        safe = _safe_diag(diag)
        store.last_diag = safe
        _write_diag(target, safe)
        finalized = True

    try:
        diag["stage"] = "RESERVE"
        diag["transport"] = "NOT_SENT"
        budget.reserve(identity, digest(bundle), digest(data))
        reserved = True
        # Persist crash-recovery marker immediately after reserve commits.
        diag["stage"] = "DEADLINE"
        diag["transport"] = "UNKNOWN_0_OR_1"
        diag["recorded_utc"] = now()
        diag["elapsed_ms"] = max(0, min(int((time.monotonic() - t0) * 1000), 86_400_000))
        store.last_diag = _safe_diag(diag)
        _write_diag(target, diag)
        if instant(now()) > instant(bundle["deadline"]):
            diag["transport"] = "NOT_SENT"
            raise ValueError("EXPIRED")
        diag["stage"] = "POST"
        diag["transport"] = "UNKNOWN_0_OR_1"
        raw_bytes = _post(data, key)
        diag["stage"] = "PARSE"
        diag["transport"] = "RESPONSE_RECEIVED"
        response = parse(raw_bytes)
        diag["stage"] = "METER"
        usage = meter(response)
        if usage is None:
            budget.record(identity, "BREACH")
            recorded = True
            store._seal(identity, "gemini", None, now(), control="UNKNOWN")
            sealed = True
            finalize("BREACH", "BREACH", "MODEL_OR_TIER_BREACH")
            return "BREACH"
        diag["stage"] = "OUTPUT"
        value = output(response, key)
        diag["stage"] = "SEAL"
        store.seal(identity, "gemini", value, now())
        sealed = True
        diag["stage"] = "LEDGER"
        budget.record(identity, "METERED", usage)
        recorded = True
        diag["stage"] = "COMPLETE"
        finalize("SEALED_AWAITING_INVOICE", "METERED", "NONE")
        return "SEALED_AWAITING_INVOICE"
    except Exception as exc:
        err = _classify_error(diag["stage"], exc, diag)
        diag["error"] = err
        try:
            if reserved and not recorded:
                budget.record(identity, "UNKNOWN")
                recorded = True
            if not sealed:
                store._seal(identity, "gemini", None, now(), control="UNKNOWN")
                sealed = True
        finally:
            finalize("UNKNOWN" if reserved else "BLOCKED", "UNKNOWN" if reserved else None, err)
        return "UNKNOWN" if reserved else "BLOCKED"
    finally:
        _ACTIVE_DIAG.reset(token)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("setup", allow_abbrev=False)
    setup.add_argument("--confirmed-prior-micro", required=True, type=int)
    commands.add_parser("balance")
    bill = commands.add_parser("invoice", allow_abbrev=False)
    bill.add_argument("--identity", required=True)
    bill.add_argument("--verified-final-gross-credit-cash", nargs=3, type=int, required=True)
    for action in ("prepare", "send", "diag"):
        sub = commands.add_parser(action, allow_abbrev=False)
        sub.add_argument("--db", required=True)
        sub.add_argument("--identity", required=True)
        if action == "prepare":
            sub.add_argument("--nonce", required=True)
            sub.add_argument("--deadline", required=True)
        elif action == "send":
            sub.add_argument("--enable-neon-api", action="store_true", required=True)
            sub.add_argument("--verified-price", required=True)
            sub.add_argument("--verified-cash-bound", action="store_true", required=True)
    args = parser.parse_args()
    if args.action == "setup":
        budget.setup(args.confirmed_prior_micro)
        return "READY"
    if args.action == "balance":
        return budget.report()
    if args.action == "invoice":
        return budget.reconcile(args.identity, *args.verified_final_gross_credit_cash)
    if args.action == "diag":
        db_path = Path(args.db)
        if not db_path.is_file():
            return None
        return read_diag(_diag_file(db_path.resolve(), args.identity))
    if args.action == "send" and not Path(args.db).is_file():
        return "BLOCKED"
    store = NeonAdapter(args.db)
    try:
        if args.action == "prepare":
            return store.freeze(args.identity, args.nonce, fixture(), manifests(), deadline=args.deadline)
        return dispatch(store, args.identity, enabled=args.enable_neon_api,
                        verified_price=args.verified_price, cash_bound=args.verified_cash_bound)
    finally:
        store.close()


if __name__ == "__main__":
    try:
        result = main()
        print(canonical(result))
        if isinstance(result, str) and result not in ("READY", "VERIFIED", "SEALED_AWAITING_INVOICE"):
            raise SystemExit(1)
    except Exception:
        raise SystemExit("BLOCKED_OR_UNKNOWN") from None
