"""Isolated, single-shot Gate D countTokens measurement contract (Item 52 e681).

Completely decoupled from spending authority (LEDGER/ANCHOR/seat.db) and from
generateContent. A measured token count is NOT a vendor-guaranteed billable
input ceiling, does NOT authorize generation, does NOT unlock small-v1, and
does NOT release or reconcile historical UNKNOWN holds.
"""
import argparse
import http.client
import json
import os
import re
import ssl
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import neon, neon_budget as budget
from .research.common import canonical, digest

SCHEMA = "neon-count-tokens-v1"
PLAN_VERSION = "plan-item52-single-counttokens-v2"
MODEL = budget.MODEL
MODEL_RESOURCE = f"models/{MODEL}"
ENDPOINT_HOST = "generativelanguage.googleapis.com"
ENDPOINT_PATH = f"/v1beta/{MODEL_RESOURCE}:countTokens"
SOCKET_TIMEOUT_SEC = 30
MAX_CT_REQUEST_BYTES = 2_560
MAX_RESPONSE_BYTES = 8_192
MAX_STATE_BYTES = 2_048

# Approved fixed non-secret synthetic fixture (plan v2).
FIXED_IDENTITY = "neon-synthetic-small-01"
FIXED_NONCE = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
FIXED_DEADLINE = "2026-12-28T19:00:00.123456+00:00"
EXPECTED_REQUEST_HASH = "0721a69047045830cc356b8dbc3430ef1f760b7e7ad3777b0f48bb9139780d24"
EXPECTED_WIRE_BYTES = 1_990
EXPECTED_WIRE_HASH = "87fbc2469e83461f27bc78ea851c0d93824279c3d52234b3fce834995b7f1143"
EXPECTED_CT_BYTES = 2_048
EXPECTED_CT_HASH = "e5e8a018caf50d289ae26b8d841073a69fbd8851037588e577f0a088043706d2"

CACHE_FLOOR_4096 = 4_096
PROTOTYPE_INPUT_ASSUMPTION_8192 = 8_192
_TOTAL_TOKENS_MAX = 1_000_000_000_000
_WIN_RESERVED_DEVICES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_AUTH_SIDECAR_SUFFIXES = ("", "-journal", "-wal", "-shm", ".lock")

_KEY_RE = re.compile(r"[A-Za-z0-9._-]{20,256}")
ALLOWED_RESPONSE_KEYS = frozenset({
    "totalTokens",
    "cachedContentTokenCount",
    "promptTokensDetails",
    "cacheTokensDetails",
})
_STATUS_ENUM = frozenset({"IN_PROGRESS", "MEASURED", "FAILED"})
_TRANSPORT_ENUM = frozenset({"NOT_SENT", "UNKNOWN_0_OR_1", "RESPONSE_RECEIVED"})
_ERROR_ENUM = frozenset({
    "NONE", "TIMEOUT", "TLS_ERROR", "CONNECTION_ERROR", "EOF_BEFORE_STATUS",
    "HTTP_STATUS_INVALID", "HTTP_STATUS_ERROR", "HTTP_FRAMING", "JSON_PARSE",
    "SCHEMA_INVALID", "TOTAL_TOKENS_INVALID", "KEY_ECHO_DETECTED", "INTERNAL_ERROR",
})
_ALLOWED_STATE_KEYS = frozenset({
    "schema", "plan_version", "phase", "status", "measurement_valid",
    "measurement_only", "billing_guarantee", "authorizes_generation",
    "cache_floor_note", "fee_note", "token_bound_note",
    "model", "endpoint_path", "request_hash", "wire_bytes", "wire_hash",
    "ct_bytes", "ct_hash", "attempt_utc", "recorded_utc", "elapsed_ms",
    "transport", "error", "http_version", "http_status", "framing_code",
    "response_bytes", "total_tokens", "cached_content_token_count",
    "unexpected_cached_tokens", "meets_or_exceeds_current_cache_floor_4096",
    "exceeds_prototype_input_assumption_8192", "auth_mode", "truncated",
})
_CACHE_FLOOR_NOTE = "CURRENT_DOCUMENTED_BEHAVIOR_NOT_PERMANENT_GUARANTEE"
_FEE_NOTE = "PLATFORM_SPECIFIC_AI_STUDIO_LEGACY_GETTOKENS_ONLY"
_TOKEN_BOUND_NOTE = "MEASURED_COUNT_IS_NOT_BILLABLE_INPUT_CEILING"
_SSL_ERROR = ssl.SSLError


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _validate_api_key(key):
    if type(key) is not str or not _KEY_RE.fullmatch(key):
        raise ValueError("BAD_KEY")
    return key


def build_fixed_request():
    """Build and verify the exact approved v2 synthetic countTokens payload offline."""
    if uuid.UUID(FIXED_NONCE).version != 4 or len(FIXED_DEADLINE) != 32:
        raise ValueError("FIXTURE_INVALID")
    if "?" in ENDPOINT_PATH or "key=" in ENDPOINT_PATH.lower():
        raise ValueError("AUTH_POLICY")
    store = neon.NeonAdapter(":memory:")
    try:
        bundles = store.freeze(
            FIXED_IDENTITY,
            FIXED_NONCE,
            neon.fixture(),
            neon.manifests(budget.SMALL_ENVELOPE),
            deadline=FIXED_DEADLINE,
        )
    finally:
        store.close()
    bundle = bundles["gemini"]
    req_hash = digest(bundle)
    wire_bytes = neon.wire(bundle, envelope=budget.SMALL_ENVELOPE)
    wire_hash = digest(wire_bytes)
    if (req_hash != EXPECTED_REQUEST_HASH
            or len(wire_bytes) != EXPECTED_WIRE_BYTES
            or wire_hash != EXPECTED_WIRE_HASH):
        raise ValueError("FIXTURE_MISMATCH")
    body = json.loads(wire_bytes, object_pairs_hook=budget.unique)
    ct_obj = {"generateContentRequest": {"model": MODEL_RESOURCE, **body}}
    ct_bytes = canonical(ct_obj).encode("utf-8")
    ct_hash = digest(ct_bytes)
    if (len(ct_bytes) > MAX_CT_REQUEST_BYTES
            or len(ct_bytes) != EXPECTED_CT_BYTES
            or ct_hash != EXPECTED_CT_HASH
            or any(not (0x20 <= b <= 0x7e) for b in ct_bytes)):
        raise ValueError("CT_PAYLOAD_MISMATCH")
    return {
        "model": MODEL_RESOURCE,
        "endpoint_host": ENDPOINT_HOST,
        "endpoint_path": ENDPOINT_PATH,
        "request_hash": req_hash,
        "wire_bytes": len(wire_bytes),
        "wire_hash": wire_hash,
        "ct_bytes": len(ct_bytes),
        "ct_hash": ct_hash,
        "data": ct_bytes,
    }


def fingerprint():
    """Return non-secret fixed payload fingerprint (zero network/key/state access)."""
    built = build_fixed_request()
    return {k: v for k, v in built.items() if k != "data"}


def _read_bounded_body(response):
    """Reuse neon._body strict framing with tighter countTokens body cap (8,192 B)."""
    diag = neon._ACTIVE_DIAG.get()
    headers = response.headers
    lengths = headers.get_all("Content-Length", [])
    encodings = headers.get_all("Transfer-Encoding", [])
    if not encodings and len(lengths) == 1 and re.fullmatch(r"[0-9]{1,5}", lengths[0]):
        if int(lengths[0]) > MAX_RESPONSE_BYTES:
            if diag is not None:
                diag["framing_code"] = "SIZE"
            raise ValueError("SIZE")
    data = neon._body(response)
    if len(data) > MAX_RESPONSE_BYTES:
        if diag is not None:
            diag["framing_code"] = "SIZE"
            diag["response_bytes"] = len(data)
        raise ValueError("SIZE")
    return data


def _post_count_tokens(data, key):
    """Header-only HTTPS POST to :countTokens. Zero redirects, retries, proxies, or ?key=."""
    if "?" in ENDPOINT_PATH or "key=" in ENDPOINT_PATH.lower():
        raise ValueError("AUTH_POLICY")
    _validate_api_key(key)
    if key.encode("utf-8") in data:
        raise ValueError("KEY_IN_PAYLOAD")
    diag = neon._ACTIVE_DIAG.get()
    if diag is not None:
        diag["stage"] = "CONNECT"
        diag["transport"] = "NOT_SENT"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    conn = http.client.HTTPSConnection(ENDPOINT_HOST, timeout=SOCKET_TIMEOUT_SEC, context=context)
    conn.set_debuglevel(0)
    conn.response_class = neon._NeonResponse
    try:
        if callable(getattr(conn, "connect", None)) and getattr(conn, "sock", None) is None:
            conn.connect()
        if diag is not None:
            diag["stage"] = "REQUEST"
            diag["transport"] = "UNKNOWN_0_OR_1"
        conn.request(
            "POST",
            ENDPOINT_PATH,
            data,
            {"Content-Type": "application/json", "x-goog-api-key": key},
        )
        if diag is not None:
            diag["stage"] = "STATUS"
        response = conn.getresponse()
        if (not isinstance(response, neon._NeonResponse)
                or not response.status_checked
                or response.status != 200):
            if diag is not None and diag.get("error") in (None, "NONE"):
                diag["error"] = "HTTP_STATUS_INVALID"
            raise ValueError("HTTP")
        if diag is not None:
            diag["stage"] = "BODY"
            diag["transport"] = "RESPONSE_RECEIVED"
        return _read_bounded_body(response)
    finally:
        conn.close()


def _check_details(obj, key_name, expected):
    if key_name not in obj:
        return
    rows = obj[key_name]
    if type(rows) is not list or len(rows) > 1:
        raise ValueError("SCHEMA_INVALID")
    if not rows:
        if expected != 0:
            raise ValueError("SCHEMA_INVALID")
        return
    [row] = rows
    if (not isinstance(row, dict)
            or set(row) != {"modality", "tokenCount"}
            or row["modality"] != "TEXT"
            or type(row["tokenCount"]) is not int
            or row["tokenCount"] != expected):
        raise ValueError("SCHEMA_INVALID")


def parse_and_validate_response(raw_bytes, key=None):
    """Strictly validate official 4-field CountTokensResponse with local client rules."""
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) > MAX_RESPONSE_BYTES:
        raise ValueError("SCHEMA_INVALID")
    if key and key.encode("utf-8") in raw_bytes:
        raise ValueError("KEY_ECHO_DETECTED")
    obj = neon.parse(bytes(raw_bytes))
    if not isinstance(obj, dict) or not set(obj).issubset(ALLOWED_RESPONSE_KEYS):
        raise ValueError("SCHEMA_INVALID")
    if key and key in canonical(obj):
        raise ValueError("KEY_ECHO_DETECTED")
    if "totalTokens" not in obj:
        raise ValueError("TOTAL_TOKENS_INVALID")
    total = obj["totalTokens"]
    if type(total) is not int or not 1 <= total <= _TOTAL_TOKENS_MAX:
        raise ValueError("TOTAL_TOKENS_INVALID")
    cached = None
    if "cachedContentTokenCount" in obj:
        cached = obj["cachedContentTokenCount"]
        if type(cached) is not int or not 0 <= cached <= total:
            raise ValueError("SCHEMA_INVALID")
    expected_cached = 0 if cached is None else cached
    _check_details(obj, "promptTokensDetails", total)
    _check_details(obj, "cacheTokensDetails", expected_cached)
    return {
        "total_tokens": total,
        "cached_content_token_count": cached,
        "unexpected_cached_tokens": expected_cached > 0,
        "meets_or_exceeds_current_cache_floor_4096": total >= CACHE_FLOOR_4096,
        "exceeds_prototype_input_assumption_8192": total > PROTOTYPE_INPUT_ASSUMPTION_8192,
    }


def _forbidden_authority_paths():
    paths = set()
    for auth in (budget.LEDGER, budget.ANCHOR):
        base = os.path.abspath(os.fspath(auth))
        base_p = Path(base)
        for suffix in _AUTH_SIDECAR_SUFFIXES:
            candidate = base + suffix
            paths.add(os.path.normcase(os.path.abspath(candidate)))
            paths.add(os.path.normcase(os.path.realpath(candidate)))
        dot_lock = str(base_p.with_name(f".{base_p.name}.lock"))
        paths.add(os.path.normcase(os.path.abspath(dot_lock)))
        paths.add(os.path.normcase(os.path.realpath(dot_lock)))
    return paths


def _check_raw_windows_path(raw_str):
    if not raw_str or "\x00" in raw_str or any(ord(c) < 0x20 for c in raw_str):
        raise ValueError("UNSAFE_STATE_PATH")
    # Reject Win32 extended/device prefixes before any normalization.
    if raw_str.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        raise ValueError("UNSAFE_STATE_PATH")
    # Reject NTFS ADS colons outside a leading Windows drive designator.
    colon_rest = raw_str[2:] if _WIN_DRIVE_RE.match(raw_str) else raw_str
    if ":" in colon_rest:
        raise ValueError("UNSAFE_STATE_PATH")
    # Reject trailing spaces/dots and Windows reserved device names on path segments.
    body = raw_str[3:] if _WIN_DRIVE_RE.match(raw_str) else raw_str
    for seg in re.split(r"[\\/]+", body):
        if not seg or seg in (".", ".."):
            continue
        if seg.endswith((" ", ".")):
            raise ValueError("UNSAFE_STATE_PATH")
        stem = seg.split(".", 1)[0].upper()
        if stem in _WIN_RESERVED_DEVICES:
            raise ValueError("UNSAFE_STATE_PATH")


def _check_state_path_safe(state_path):
    if state_path is None:
        raise ValueError("UNSAFE_STATE_PATH")
    try:
        raw_str = os.fspath(state_path)
    except TypeError:
        raise ValueError("UNSAFE_STATE_PATH") from None
    if type(raw_str) is not str:
        raise ValueError("UNSAFE_STATE_PATH")
    _check_raw_windows_path(raw_str)
    # Check lexical link / '..' junction traversal BEFORE abspath folding.
    if budget._has_link_component(raw_str):
        raise ValueError("UNSAFE_STATE_PATH")
    p = Path(os.path.abspath(raw_str))
    if budget._has_link_component(p) or budget._has_link_component(p.parent):
        raise ValueError("UNSAFE_STATE_PATH")
    if not p.parent.is_dir() or p.is_dir():
        raise ValueError("UNSAFE_STATE_PATH")
    forbidden = _forbidden_authority_paths()
    if (os.path.normcase(str(p)) in forbidden
            or os.path.normcase(os.path.realpath(str(p))) in forbidden):
        raise ValueError("UNSAFE_STATE_PATH")
    try:
        target_st = os.lstat(str(p))
    except FileNotFoundError:
        target_st = None
    except OSError:
        raise ValueError("UNSAFE_STATE_PATH") from None
    if target_st is not None:
        target_id = (target_st.st_dev, target_st.st_ino)
        for fpath in forbidden:
            try:
                fst = os.lstat(fpath)
            except OSError:
                continue
            if (fst.st_dev, fst.st_ino) == target_id:
                raise ValueError("UNSAFE_STATE_PATH")
    return p


def _base_record(built, attempt_utc):
    return {
        "schema": SCHEMA,
        "plan_version": PLAN_VERSION,
        "phase": "IN_PROGRESS",
        "status": "IN_PROGRESS",
        "measurement_valid": False,
        "measurement_only": True,
        "billing_guarantee": False,
        "authorizes_generation": False,
        "cache_floor_note": _CACHE_FLOOR_NOTE,
        "fee_note": _FEE_NOTE,
        "token_bound_note": _TOKEN_BOUND_NOTE,
        "model": MODEL_RESOURCE,
        "endpoint_path": ENDPOINT_PATH,
        "request_hash": built["request_hash"],
        "wire_bytes": built["wire_bytes"],
        "wire_hash": built["wire_hash"],
        "ct_bytes": built["ct_bytes"],
        "ct_hash": built["ct_hash"],
        "attempt_utc": neon._opt_utc(attempt_utc),
        "recorded_utc": neon._opt_utc(attempt_utc),
        "elapsed_ms": 0,
        "transport": "UNKNOWN_0_OR_1",
        "error": "NONE",
        "auth_mode": "HEADER_X_GOOG_API_KEY_ONLY",
    }


def _safe_record(record):
    out = {k: v for k, v in record.items() if k in _ALLOWED_STATE_KEYS}
    out["schema"] = SCHEMA
    out["plan_version"] = PLAN_VERSION
    out["phase"] = "FINAL" if out.get("phase") == "FINAL" else "IN_PROGRESS"
    out["status"] = out.get("status") if out.get("status") in _STATUS_ENUM else "FAILED"
    out["measurement_valid"] = bool(out.get("measurement_valid"))
    out["measurement_only"] = True
    out["billing_guarantee"] = False
    out["authorizes_generation"] = False
    out["transport"] = out.get("transport") if out.get("transport") in _TRANSPORT_ENUM else "UNKNOWN_0_OR_1"
    out["error"] = out.get("error") if out.get("error") in _ERROR_ENUM else "INTERNAL_ERROR"
    out["elapsed_ms"] = neon._opt_int(out.get("elapsed_ms"), 86_400_000) or 0
    if "http_version" in out and out["http_version"] not in (None, "HTTP/1.0", "HTTP/1.1"):
        out["http_version"] = None
    if "http_status" in out:
        hs = out["http_status"]
        if hs is not None and (type(hs) is not int or not 100 <= hs <= 599):
            out["http_status"] = None
    if "framing_code" in out and out["framing_code"] not in neon._FRAMING_ENUM:
        out["framing_code"] = None
    if "response_bytes" in out:
        out["response_bytes"] = neon._opt_int(out["response_bytes"], 65_536)
    encoded = canonical(out)
    if len(encoded.encode("utf-8")) <= MAX_STATE_BYTES and all(0x20 <= ord(c) <= 0x7e for c in encoded):
        return out
    return {
        "schema": SCHEMA,
        "plan_version": PLAN_VERSION,
        "phase": "FINAL",
        "status": "FAILED",
        "measurement_valid": False,
        "measurement_only": True,
        "billing_guarantee": False,
        "authorizes_generation": False,
        "ct_hash": neon._hex64(out.get("ct_hash")),
        "transport": out["transport"],
        "error": "INTERNAL_ERROR" if out["error"] == "NONE" else out["error"],
        "truncated": True,
    }


def _create_once_marker(path, record):
    """Atomically create once-only state file with O_CREAT|O_EXCL. Fails if anything exists."""
    payload = canonical(_safe_record(record)).encode("utf-8")
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    return True


def _validate_state_obj(obj):
    if not isinstance(obj, dict) or not set(obj).issubset(_ALLOWED_STATE_KEYS):
        return None
    for req in (
        "schema", "plan_version", "phase", "status", "measurement_valid",
        "measurement_only", "billing_guarantee", "authorizes_generation",
        "transport", "error",
    ):
        if req not in obj:
            return None
    if obj["schema"] != SCHEMA or obj["plan_version"] != PLAN_VERSION:
        return None
    if obj["phase"] not in ("IN_PROGRESS", "FINAL"):
        return None
    if obj["status"] not in _STATUS_ENUM:
        return None
    if obj["transport"] not in _TRANSPORT_ENUM:
        return None
    if obj["error"] not in _ERROR_ENUM:
        return None
    if (type(obj["measurement_valid"]) is not bool
            or obj["measurement_only"] is not True
            or obj["billing_guarantee"] is not False
            or obj["authorizes_generation"] is not False):
        return None
    const_checks = {
        "model": MODEL_RESOURCE,
        "endpoint_path": ENDPOINT_PATH,
        "auth_mode": "HEADER_X_GOOG_API_KEY_ONLY",
        "cache_floor_note": _CACHE_FLOOR_NOTE,
        "fee_note": _FEE_NOTE,
        "token_bound_note": _TOKEN_BOUND_NOTE,
    }
    for k, expected in const_checks.items():
        if k in obj and obj[k] != expected:
            return None
    for hkey in ("request_hash", "wire_hash", "ct_hash"):
        if hkey in obj and obj[hkey] is not None and neon._hex64(obj[hkey]) is None:
            return None
    if "wire_bytes" in obj and (type(obj["wire_bytes"]) is not int or not 0 <= obj["wire_bytes"] <= 32_000):
        return None
    if "ct_bytes" in obj and (type(obj["ct_bytes"]) is not int or not 0 <= obj["ct_bytes"] <= MAX_CT_REQUEST_BYTES):
        return None
    for tkey in ("attempt_utc", "recorded_utc"):
        if tkey in obj and obj[tkey] is not None and neon._opt_utc(obj[tkey]) is None:
            return None
    if "elapsed_ms" in obj and (type(obj["elapsed_ms"]) is not int or not 0 <= obj["elapsed_ms"] <= 86_400_000):
        return None
    if "http_version" in obj and obj["http_version"] not in (None, "HTTP/1.0", "HTTP/1.1"):
        return None
    if "http_status" in obj:
        hs = obj["http_status"]
        if hs is not None and (type(hs) is not int or not 100 <= hs <= 599):
            return None
    if "framing_code" in obj and obj["framing_code"] not in neon._FRAMING_ENUM:
        return None
    if "response_bytes" in obj and obj["response_bytes"] is not None:
        if type(obj["response_bytes"]) is not int or not 0 <= obj["response_bytes"] <= 65_536:
            return None
    if "total_tokens" in obj:
        tv = obj["total_tokens"]
        if type(tv) is not int or not 1 <= tv <= _TOTAL_TOKENS_MAX:
            return None
    if "cached_content_token_count" in obj and obj["cached_content_token_count"] is not None:
        cv = obj["cached_content_token_count"]
        if type(cv) is not int or not 0 <= cv <= _TOTAL_TOKENS_MAX:
            return None
    for bkey in (
        "unexpected_cached_tokens",
        "meets_or_exceeds_current_cache_floor_4096",
        "exceeds_prototype_input_assumption_8192",
    ):
        if bkey in obj and type(obj[bkey]) is not bool:
            return None
    if "truncated" in obj and obj["truncated"] is not True:
        return None
    if obj["status"] == "MEASURED":
        if (obj["phase"] != "FINAL"
                or obj["measurement_valid"] is not True
                or obj["error"] != "NONE"
                or obj.get("truncated") is True
                or "total_tokens" not in obj):
            return None
        total = obj["total_tokens"]
        if (obj.get("meets_or_exceeds_current_cache_floor_4096") is not (total >= CACHE_FLOOR_4096)
                or obj.get("exceeds_prototype_input_assumption_8192") is not (total > PROTOTYPE_INPUT_ASSUMPTION_8192)):
            return None
        cached = obj.get("cached_content_token_count")
        if cached is not None:
            if cached > total or obj.get("unexpected_cached_tokens") is not (cached > 0):
                return None
        elif "unexpected_cached_tokens" in obj and obj["unexpected_cached_tokens"] is not False:
            return None
    else:
        if obj["measurement_valid"] is not False:
            return None
    rendered = canonical(obj)
    if len(rendered.encode("utf-8")) > MAX_STATE_BYTES:
        return None
    if any(not (0x20 <= ord(ch) <= 0x7e) for ch in rendered):
        return None
    return obj


def read_state(state_path):
    """Read-only strict validation of measurement state file."""
    try:
        p = _check_state_path_safe(state_path)
    except ValueError:
        return None
    try:
        lst = os.lstat(str(p))
    except OSError:
        return None
    if not stat.S_ISREG(lst.st_mode) or lst.st_nlink != 1 or budget._is_link_stat(lst):
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = None
    try:
        fd = os.open(str(p), flags)
        fst = os.fstat(fd)
        if (not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1
                or (lst.st_dev, lst.st_ino) != (fst.st_dev, fst.st_ino)):
            return None
        data = os.read(fd, MAX_STATE_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(data) > MAX_STATE_BYTES:
        return None
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=budget.unique)
    except Exception:
        return None
    return _validate_state_obj(obj)


def _finalize_marker(path, record, expected_ct_hash):
    lock_path = path.with_name(f".{path.name}.lock")
    lock_handle = neon._acquire_diag_lock(lock_path)
    if lock_handle is None:
        return False
    tmp = None
    try:
        if budget._has_link_component(path) or path.is_dir():
            return False
        existing = read_state(path)
        if (existing is None
                or existing.get("phase") != "IN_PROGRESS"
                or existing.get("ct_hash") != expected_ct_hash):
            return False
        payload = canonical(_safe_record(record)).encode("utf-8")
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        tmp = None
        return True
    except Exception:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        return False
    finally:
        try:
            neon._release_diag_lock(lock_path, lock_handle)
        except Exception:
            pass


def _classify_failure(exc, diag):
    if diag.get("error") not in (None, "NONE"):
        return diag["error"]
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, _SSL_ERROR):
        return "TLS_ERROR"
    if isinstance(exc, (ConnectionError, OSError)):
        return "CONNECTION_ERROR"
    code = exc.args[0] if isinstance(exc, ValueError) and exc.args and type(exc.args[0]) is str else None
    if code in ("KEY_ECHO_DETECTED", "TOTAL_TOKENS_INVALID", "SCHEMA_INVALID"):
        return code
    if diag.get("stage") == "STATUS":
        return "HTTP_FRAMING" if isinstance(exc, http.client.HTTPException) else "HTTP_STATUS_INVALID"
    if diag.get("stage") == "BODY" or diag.get("framing_code"):
        return "HTTP_FRAMING"
    if diag.get("stage") == "PARSE" and isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, ValueError)):
        return "JSON_PARSE"
    return "INTERNAL_ERROR"


def measure_count_tokens(*, state_path, mode="disabled", enabled=False, owner_approval=False,
                         verified_plan=None, verified_ct_hash=None, api_key=None, transport=None):
    """Execute at most ONE fixed synthetic countTokens measurement.

    Defaults to mode='disabled' (0 files, 0 calls). Live mode requires explicit
    opt-in flags and separate owner execution approval; never call in tests.
    """
    if mode == "disabled" or enabled is not True or owner_approval is not True:
        return {"status": "DISABLED", "measurement_valid": False, "calls": 0}
    if mode not in ("mock", "live"):
        return {"status": "BLOCKED", "error": "BAD_MODE", "measurement_valid": False, "calls": 0}
    if verified_plan != PLAN_VERSION or verified_ct_hash != EXPECTED_CT_HASH:
        return {"status": "BLOCKED", "error": "PLAN_OR_HASH_UNVERIFIED", "measurement_valid": False, "calls": 0}
    try:
        budget.assert_safe_env_overrides()
        if mode == "live":
            budget.require_expected_msix_namespace()
        built = build_fixed_request()
        p = _check_state_path_safe(state_path)
        key = _validate_api_key(api_key)
        if key.encode("utf-8") in built["data"]:
            return {"status": "BLOCKED", "error": "KEY_IN_PAYLOAD", "measurement_valid": False, "calls": 0}
    except ValueError:
        return {"status": "BLOCKED", "error": "PREFLIGHT_REJECTED", "measurement_valid": False, "calls": 0}

    attempt_utc = _utc_now()
    t0 = time.monotonic()
    record = _base_record(built, attempt_utc)
    try:
        created = _create_once_marker(p, record)
    except OSError:
        return {"status": "BLOCKED", "error": "STATE_CREATE_FAILED", "measurement_valid": False, "calls": 0}
    if not created:
        return {"status": "ALREADY_ATTEMPTED", "measurement_valid": False, "calls": 0}

    diag = {
        "stage": "CONNECT",
        "transport": "UNKNOWN_0_OR_1",
        "error": "NONE",
        "http_version": None,
        "http_status": None,
        "framing_code": None,
        "response_bytes": None,
    }
    token = neon._ACTIVE_DIAG.set(diag)
    sender = transport if (mode == "mock" and callable(transport)) else (
        _post_count_tokens if mode == "live" else None
    )
    try:
        if sender is None:
            raise ValueError("MOCK_TRANSPORT_REQUIRED")
        raw_bytes = sender(built["data"], key)
        diag["stage"] = "PARSE"
        diag["transport"] = "RESPONSE_RECEIVED"
        parsed = parse_and_validate_response(raw_bytes, key=key)
        record.update(parsed)
        record["phase"] = "FINAL"
        record["status"] = "MEASURED"
        record["measurement_valid"] = True
        record["error"] = "NONE"
    except Exception as exc:
        record["phase"] = "FINAL"
        record["status"] = "FAILED"
        record["measurement_valid"] = False
        record["error"] = _classify_failure(exc, diag)
    finally:
        key = None
        record["transport"] = diag["transport"]
        record["http_version"] = diag["http_version"]
        record["http_status"] = diag["http_status"]
        record["framing_code"] = diag["framing_code"]
        record["response_bytes"] = diag["response_bytes"]
        record["recorded_utc"] = _utc_now()
        record["elapsed_ms"] = max(0, min(int((time.monotonic() - t0) * 1000), 86_400_000))
        neon._ACTIVE_DIAG.reset(token)
        _finalize_marker(p, record, built["ct_hash"])
    return _safe_record(record)


def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("fingerprint", allow_abbrev=False)
    status = sub.add_parser("status", allow_abbrev=False)
    status.add_argument("--state", required=True)
    measure = sub.add_parser("measure", allow_abbrev=False)
    measure.add_argument("--state", required=True)
    measure.add_argument("--enable-count-tokens", action="store_true", required=True)
    measure.add_argument("--owner-approved", action="store_true", required=True)
    measure.add_argument("--verified-plan", required=True)
    measure.add_argument("--verified-ct-hash", required=True)
    args = parser.parse_args(argv)
    if args.action == "fingerprint":
        return fingerprint()
    if args.action == "status":
        return read_state(args.state)
    api_key = os.environ.pop("GEMINI_API_KEY", None)
    try:
        return measure_count_tokens(
            state_path=args.state,
            mode="live",
            enabled=args.enable_count_tokens,
            owner_approval=args.owner_approved,
            verified_plan=args.verified_plan,
            verified_ct_hash=args.verified_ct_hash,
            api_key=api_key,
        )
    finally:
        api_key = None
        os.environ.pop("GEMINI_API_KEY", None)


if __name__ == "__main__":
    try:
        result = main()
        print(canonical(result))
        if isinstance(result, dict) and result.get("status") not in (None, "MEASURED") and "ct_hash" not in result:
            raise SystemExit(1)
        if isinstance(result, dict) and result.get("status") == "FAILED":
            raise SystemExit(2)
    except Exception:
        raise SystemExit("STOP count-tokens NO RETRY") from None
