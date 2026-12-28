"""Explicit, single-shot Gate D Neon path. Never imported by subscription."""
import argparse
import contextvars
import errno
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

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None
try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

from . import neon_budget as budget
from .research.common import canonical, digest, instant
from .subscription import Adapter, fixture, manifest

DIAG_SCHEMA = "neon-diag-v1"
MAX_DIAG_BYTES = 1024
_USAGE_INT_MAX = 1_000_000_000_000
_LOCK_TIMEOUT_SEC = 2.0
_OS = os
_LINK_REPARSE_TAGS = frozenset({
    getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
    getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
})
_UTC_ISO_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)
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
    "TLS_ERROR", "EOF_BEFORE_STATUS", "HTTP_STATUS_INVALID", "HTTP_STATUS_ERROR",
    "HTTP_FRAMING", "JSON_PARSE", "USAGE_MISSING", "USAGE_UNSUPPORTED",
    "USAGE_DETAILS", "USAGE_INVALID", "MODEL_OR_TIER_BREACH",
    "USAGE_LIMIT_BREACH", "USAGE_BREACH", "CANDIDATES_INVALID",
    "FINISH_REASON", "PARTS_INVALID", "PART_INVALID", "OUTPUT_PARSE",
    "OUTPUT_INVALID", "INTERNAL_ERROR",
})
_FRAMING_ENUM = frozenset({
    None, "FRAMING", "LENGTH", "SIZE", "SHORT", "CHUNK", "CHUNKS",
    "CONTENT_ENCODING", "HEADER_DEFECT",
})
_MISSING_FIELD_ENUM = frozenset({None, "usageMetadata", *USAGE_REQUIRED_KEYS})
_OPTIONAL_OMIT_NONE_KEYS = (
    "request_hash", "wire_hash", "attempt_utc", "recorded_utc",
    "framing_code", "response_bytes", "model_match", "service_tier_ok",
    "usage", "usage_overflow", "missing_field", "extra_usage_field_count",
    "candidate_count", "finish_reason", "part_count", "has_thought_part",
    "unknown_part_field_count",
)
_ALLOWED_DIAG_KEYS = frozenset({
    "schema", "phase", "outcome", "identity_hash", "request_hash", "wire_hash",
    "attempt_utc", "recorded_utc", "elapsed_ms", "stage", "error", "transport",
    "http_version", "http_status", "content_encoding_present", "framing_code",
    "response_bytes", "model_match", "service_tier_ok", "usage", "usage_overflow",
    "missing_field", "extra_usage_field_count", "candidate_count",
    "finish_reason", "part_count", "has_thought_part",
    "unknown_part_field_count", "usage_state", "truncated",
})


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
        "usage_overflow": None,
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


def _opt_utc(value):
    if type(value) is str and len(value) <= 40 and _UTC_ISO_RE.fullmatch(value):
        return value
    return None


def _clean_usage(raw):
    if not isinstance(raw, dict):
        return None, False
    cleaned = {}
    overflow = False
    for k in USAGE_INT_KEYS:
        if k in raw and type(raw[k]) is int:
            v = raw[k]
            if 0 <= v <= _USAGE_INT_MAX:
                cleaned[k] = v
            elif v > _USAGE_INT_MAX:
                overflow = True
    return (cleaned or None), overflow


def _is_link_stat(st):
    return (
        stat.S_ISLNK(st.st_mode)
        or getattr(st, "st_reparse_tag", 0) in _LINK_REPARSE_TAGS
    )


def _check_one_path_link(p, *, allow_missing=False):
    lstat_fn = getattr(os, "lstat", _OS.lstat)
    try:
        st = lstat_fn(str(p))
    except FileNotFoundError:
        return False if allow_missing else True
    except OSError:
        return True
    if _is_link_stat(st):
        return True
    is_junc = getattr(p, "is_junction", None)
    if callable(is_junc):
        try:
            if is_junc():
                return True
        except OSError:
            return True
    return False


def _has_link_component(path):
    """Reject symlinks, NTFS junctions, and link reparse points on leaf or any ancestor."""
    try:
        raw_str = _OS.fspath(path)
        if not raw_str or "\x00" in raw_str:
            return True
    except TypeError:
        return True
    raw = Path(raw_str)
    # Check every cumulative lexical prefix across any '..' segments (POSIX & Windows)
    # as well as the lexically normalized abspath prefixes.
    if ".." in raw.parts:
        prefix = None
        for part in raw.parts:
            prefix = Path(part) if prefix is None else prefix / part
            if _check_one_path_link(prefix, allow_missing=True):
                return True
    abs_path = Path(_OS.path.abspath(raw_str))
    if _check_one_path_link(abs_path, allow_missing=True):
        return True
    for parent in abs_path.parents:
        if _check_one_path_link(parent, allow_missing=False):
            return True
    return False


def _is_regular_single_link(path):
    lstat_fn = getattr(os, "lstat", _OS.lstat)
    try:
        st = lstat_fn(_OS.fspath(path))
    except OSError:
        return False
    return (
        stat.S_ISREG(st.st_mode)
        and st.st_nlink == 1
        and not _is_link_stat(st)
    )


def _safe_diag(record):
    # Rebuild strictly from allowlisted fields. Never copy raw provider or error strings.
    usage, overflow = _clean_usage(record.get("usage"))
    usage_overflow = True if (record.get("usage_overflow") is True or overflow) else None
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
        "attempt_utc": _opt_utc(record.get("attempt_utc")),
        "recorded_utc": _opt_utc(record.get("recorded_utc")),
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
        "usage_overflow": usage_overflow,
        "missing_field": record.get("missing_field") if record.get("missing_field") in _MISSING_FIELD_ENUM else None,
        "extra_usage_field_count": _opt_int(record.get("extra_usage_field_count"), 999),
        "candidate_count": _opt_int(record.get("candidate_count"), 999),
        "finish_reason": fr,
        "part_count": _opt_int(record.get("part_count"), 999),
        "has_thought_part": _opt_bool(record.get("has_thought_part")),
        "unknown_part_field_count": _opt_int(record.get("unknown_part_field_count"), 999),
        "usage_state": record.get("usage_state") if record.get("usage_state") in _USAGE_STATE_ENUM else None,
    }
    # Omit optional None fields and default false content_encoding_present to keep
    # full legal responses (with optional usage fields) safely under 1,024 bytes.
    for key in _OPTIONAL_OMIT_NONE_KEYS:
        if safe.get(key) is None:
            safe.pop(key, None)
    if not safe["content_encoding_present"]:
        safe.pop("content_encoding_present", None)
    if len(canonical(safe).encode("utf-8")) <= MAX_DIAG_BYTES:
        return safe
    trunc = {
        "schema": DIAG_SCHEMA,
        "phase": safe["phase"],
        "outcome": safe["outcome"],
        "identity_hash": safe["identity_hash"],
        "stage": safe["stage"],
        "error": safe["error"],
        "transport": safe["transport"],
        "http_status": safe["http_status"],
        "usage_state": safe["usage_state"],
        "truncated": True,
    }
    if safe.get("recorded_utc") is not None:
        trunc["recorded_utc"] = safe["recorded_utc"]
    return trunc


def _validate_diag_obj(obj):
    """Strictly validate a parsed diagnostic dict from disk; reject unknown/unsafe fields."""
    if not isinstance(obj, dict) or obj.get("schema") != DIAG_SCHEMA:
        return None
    if not set(obj).issubset(_ALLOWED_DIAG_KEYS):
        return None
    for req in ("phase", "stage", "error", "transport", "identity_hash"):
        if req not in obj:
            return None
    if obj["phase"] not in ("IN_PROGRESS", "FINAL"):
        return None
    if obj["stage"] not in _STAGE_ENUM:
        return None
    if obj["error"] not in _ERROR_ENUM:
        return None
    if obj["transport"] not in _TRANSPORT_ENUM:
        return None
    if _hex64(obj["identity_hash"]) is None:
        return None
    if "outcome" in obj and obj["outcome"] not in _OUTCOME_ENUM:
        return None
    if "usage_state" in obj and obj["usage_state"] not in _USAGE_STATE_ENUM:
        return None
    if "http_version" in obj and obj["http_version"] not in (None, "HTTP/1.0", "HTTP/1.1"):
        return None
    if "http_status" in obj:
        hs = obj["http_status"]
        if hs is not None and (type(hs) is not int or not 100 <= hs <= 599):
            return None
    if "request_hash" in obj and obj["request_hash"] is not None and _hex64(obj["request_hash"]) is None:
        return None
    if "wire_hash" in obj and obj["wire_hash"] is not None and _hex64(obj["wire_hash"]) is None:
        return None
    if "attempt_utc" in obj and obj["attempt_utc"] is not None and _opt_utc(obj["attempt_utc"]) is None:
        return None
    if "recorded_utc" in obj and obj["recorded_utc"] is not None and _opt_utc(obj["recorded_utc"]) is None:
        return None
    if "elapsed_ms" in obj and (type(obj["elapsed_ms"]) is not int or not 0 <= obj["elapsed_ms"] <= 86_400_000):
        return None
    if "content_encoding_present" in obj and type(obj["content_encoding_present"]) is not bool:
        return None
    if "framing_code" in obj and obj["framing_code"] not in _FRAMING_ENUM:
        return None
    if "response_bytes" in obj and obj["response_bytes"] is not None:
        if type(obj["response_bytes"]) is not int or not 0 <= obj["response_bytes"] <= 65536:
            return None
    for bkey in ("model_match", "service_tier_ok", "has_thought_part", "usage_overflow"):
        if bkey in obj and obj[bkey] is not None and type(obj[bkey]) is not bool:
            return None
    if "usage" in obj and obj["usage"] is not None:
        u = obj["usage"]
        if not isinstance(u, dict) or not u or not set(u).issubset(USAGE_INT_KEYS):
            return None
        for v in u.values():
            if type(v) is not int or not 0 <= v <= _USAGE_INT_MAX:
                return None
    if "missing_field" in obj and obj["missing_field"] not in _MISSING_FIELD_ENUM:
        return None
    for ikey in ("extra_usage_field_count", "candidate_count", "part_count", "unknown_part_field_count"):
        if ikey in obj and obj[ikey] is not None:
            if type(obj[ikey]) is not int or not 0 <= obj[ikey] <= 999:
                return None
    if "finish_reason" in obj and obj["finish_reason"] is not None:
        if obj["finish_reason"] not in SAFE_FINISH_REASONS and obj["finish_reason"] != "UNRECOGNIZED":
            return None
    if "truncated" in obj and obj["truncated"] is not True:
        return None
    rendered = canonical(obj)
    if len(rendered.encode("utf-8")) > MAX_DIAG_BYTES:
        return None
    if any(not (0x20 <= ord(ch) <= 0x7E) for ch in rendered):
        return None
    return obj


def _read_diag_raw(path):
    """Return (status, obj) where status is 'MISSING', 'OK', or 'UNSAFE_OR_ERROR'."""
    if path is None:
        return "UNSAFE_OR_ERROR", None
    try:
        raw_str = _OS.fspath(path)
        if not raw_str or "\x00" in raw_str:
            return "UNSAFE_OR_ERROR", None
    except TypeError:
        return "UNSAFE_OR_ERROR", None
    p = Path(raw_str)
    if _has_link_component(p):
        return "UNSAFE_OR_ERROR", None
    lstat_fn = getattr(os, "lstat", _OS.lstat)
    fstat_fn = getattr(os, "fstat", _OS.fstat)
    close_fn = getattr(os, "close", _OS.close)
    try:
        lst = lstat_fn(raw_str)
    except FileNotFoundError:
        return "MISSING", None
    except OSError:
        return "UNSAFE_OR_ERROR", None
    if not stat.S_ISREG(lst.st_mode) or lst.st_nlink != 1 or _is_link_stat(lst):
        return "UNSAFE_OR_ERROR", None
    flags = (
        getattr(os, "O_RDONLY", _OS.O_RDONLY)
        | getattr(os, "O_BINARY", getattr(_OS, "O_BINARY", 0))
        | getattr(os, "O_NOFOLLOW", getattr(_OS, "O_NOFOLLOW", 0))
    )
    fd = None
    try:
        fd = os.open(raw_str, flags)
        fst = fstat_fn(fd)
        if (not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1
                or (lst.st_dev, lst.st_ino) != (fst.st_dev, fst.st_ino)):
            return "UNSAFE_OR_ERROR", None
        chunks = []
        total = 0
        while total <= MAX_DIAG_BYTES:
            chunk = _OS.read(fd, (MAX_DIAG_BYTES + 1) - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_DIAG_BYTES:
            return "UNSAFE_OR_ERROR", None
        data = b"".join(chunks)
    except OSError:
        return "UNSAFE_OR_ERROR", None
    finally:
        if fd is not None:
            try:
                close_fn(fd)
            except OSError:
                pass
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=budget.unique)
    except Exception:
        return "UNSAFE_OR_ERROR", None
    validated = _validate_diag_obj(obj)
    if validated is None:
        return "UNSAFE_OR_ERROR", None
    return "OK", validated


def read_diag(path, expected_identity=None):
    status, obj = _read_diag_raw(path)
    if status != "OK" or obj is None:
        return None
    if expected_identity is not None:
        if type(expected_identity) is not str or obj.get("identity_hash") != digest(expected_identity):
            return None
    return obj


def _try_lock_fd(fd):
    """Acquire non-blocking exclusive OS lock on fd. Return 'OK', 'CONTENDED', or 'ERROR'."""
    if _msvcrt is not None:
        try:
            _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
            return "OK"
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return "CONTENDED"
            return "ERROR"
    if _fcntl is not None:
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            return "OK"
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)):
                return "CONTENDED"
            return "ERROR"
    return "ERROR"


def _unlock_fd(fd):
    if _msvcrt is not None:
        try:
            _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    elif _fcntl is not None:
        try:
            _fcntl.flock(fd, _fcntl.LOCK_UN)
        except OSError:
            pass


def _unlink_if_same(lock_str, expected_id):
    lstat_fn = getattr(os, "lstat", _OS.lstat)
    unlink_fn = getattr(os, "unlink", _OS.unlink)
    try:
        lst = lstat_fn(lock_str)
        if (not stat.S_ISREG(lst.st_mode) or lst.st_nlink != 1
                or _is_link_stat(lst) or (lst.st_dev, lst.st_ino) != expected_id):
            return
        unlink_fn(lock_str)
    except OSError:
        pass


def _cleanup_failed_create(lock_str, fd, *, locked=False):
    """Clean up a newly O_EXCL-created lock fd on fstat/lock failure without racing."""
    lstat_fn = getattr(os, "lstat", _OS.lstat)
    close_fn = getattr(os, "close", _OS.close)
    if _msvcrt is not None:
        # Windows pins the open handle against deletion; close first, then unlink if same inode.
        own_id = None
        try:
            lst = lstat_fn(lock_str)
            if stat.S_ISREG(lst.st_mode) and lst.st_nlink == 1 and not _is_link_stat(lst):
                own_id = (lst.st_dev, lst.st_ino)
        except OSError:
            own_id = None
        if locked:
            _unlock_fd(fd)
        try:
            close_fn(fd)
        except OSError:
            pass
        if own_id is not None:
            _unlink_if_same(lock_str, own_id)
    else:
        # POSIX: NEVER unlink without holding the exclusive kernel lock (unlink(2)
        # removes the directory entry even while another holder holds flock(2) on the inode).
        if locked:
            own_id = None
            try:
                lst = lstat_fn(lock_str)
                if stat.S_ISREG(lst.st_mode) and lst.st_nlink == 1 and not _is_link_stat(lst):
                    own_id = (lst.st_dev, lst.st_ino)
            except OSError:
                own_id = None
            if own_id is not None:
                _unlink_if_same(lock_str, own_id)
            _unlock_fd(fd)
        try:
            close_fn(fd)
        except OSError:
            pass


def _acquire_diag_lock(lock_path):
    """Acquire an OS-kernel-locked sibling lock file, held open until release.

    Never unlinks another holder's lock by age. Crash recovery relies on the OS
    kernel releasing byte-range/flock locks automatically when a process exits.
    On any link, hardlink, inode mismatch, or lock error, fail closed (return None).
    """
    if _msvcrt is None and _fcntl is None:
        return None
    lock_str = _OS.fspath(lock_path)
    lstat_fn = getattr(os, "lstat", _OS.lstat)
    fstat_fn = getattr(os, "fstat", _OS.fstat)
    close_fn = getattr(os, "close", _OS.close)
    no_follow = getattr(os, "O_NOFOLLOW", getattr(_OS, "O_NOFOLLOW", 0))
    deadline = time.monotonic() + _LOCK_TIMEOUT_SEC
    while True:
        if _has_link_component(lock_path):
            return None
        created = False
        pre_stat = None
        try:
            fd = os.open(lock_str, os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow, 0o600)
            created = True
        except FileExistsError:
            try:
                pre_stat = lstat_fn(lock_str)
            except FileNotFoundError:
                if time.monotonic() >= deadline:
                    return None
                continue
            except OSError:
                return None
            if not stat.S_ISREG(pre_stat.st_mode) or pre_stat.st_nlink != 1 or _is_link_stat(pre_stat):
                return None
            try:
                fd = os.open(lock_str, os.O_WRONLY | no_follow)
            except FileNotFoundError:
                if time.monotonic() >= deadline:
                    return None
                continue
            except PermissionError:
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.005)
                continue
            except OSError:
                return None
        except OSError:
            return None

        # Verify fd identity before locking. Never keep an orphan lock on fstat failure.
        try:
            fst = fstat_fn(fd)
        except OSError:
            if created:
                _cleanup_failed_create(lock_str, fd, locked=False)
            else:
                try:
                    close_fn(fd)
                except OSError:
                    pass
            return None
        lock_id = (fst.st_dev, fst.st_ino)
        if (not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1
                or (pre_stat is not None and (pre_stat.st_dev, pre_stat.st_ino) != lock_id)):
            if created:
                _cleanup_failed_create(lock_str, fd, locked=False)
            else:
                try:
                    close_fn(fd)
                except OSError:
                    pass
            return None

        lock_state = _try_lock_fd(fd)
        if lock_state != "OK":
            if lock_state == "CONTENDED":
                # Another live holder owns the lock file regardless of whether we created it.
                # Never unlink; close and retry until deadline.
                try:
                    close_fn(fd)
                except OSError:
                    pass
                if time.monotonic() < deadline:
                    time.sleep(0.005)
                    continue
                return None
            if created:
                _cleanup_failed_create(lock_str, fd, locked=False)
                return None
            try:
                close_fn(fd)
            except OSError:
                pass
            return None

        # Re-verify path still points to the exact same inode after acquiring the OS lock
        # (defends against POSIX unlink-on-release races while another waiter held the old inode).
        try:
            if _has_link_component(lock_path):
                _unlock_fd(fd)
                try:
                    close_fn(fd)
                except OSError:
                    pass
                return None
            post_stat = lstat_fn(lock_str)
        except FileNotFoundError:
            _unlock_fd(fd)
            try:
                close_fn(fd)
            except OSError:
                pass
            if time.monotonic() < deadline:
                continue
            return None
        except OSError:
            _unlock_fd(fd)
            try:
                close_fn(fd)
            except OSError:
                pass
            return None
        if (not stat.S_ISREG(post_stat.st_mode) or post_stat.st_nlink != 1
                or _is_link_stat(post_stat) or (post_stat.st_dev, post_stat.st_ino) != lock_id):
            _unlock_fd(fd)
            try:
                close_fn(fd)
            except OSError:
                pass
            if time.monotonic() < deadline:
                continue
            return None
        return fd, lock_id


def _release_diag_lock(lock_path, lock_handle):
    fd, lock_id = lock_handle
    lock_str = _OS.fspath(lock_path)
    close_fn = getattr(os, "close", _OS.close)
    if _msvcrt is not None:
        # Windows: keep fd open until unlock; any concurrent opener blocks our unlink cleanly.
        _unlock_fd(fd)
        try:
            close_fn(fd)
        except OSError:
            pass
        _unlink_if_same(lock_str, lock_id)
    else:
        # POSIX: unlink while still holding the exclusive lock, then unlock and close.
        _unlink_if_same(lock_str, lock_id)
        _unlock_fd(fd)
        try:
            close_fn(fd)
        except OSError:
            pass


def _write_diag(target, record):
    if target is None:
        return False
    tmp = None
    lock_path = None
    lock_handle = None
    try:
        raw_str = _OS.fspath(target)
        if not raw_str or "\x00" in raw_str:
            return False
        p = Path(raw_str)
        if _has_link_component(p) or p.is_dir() or not p.parent.is_dir():
            return False
        safe = _safe_diag(record)
        if safe.get("identity_hash") is None:
            return False
        payload = canonical(safe).encode("utf-8")
        if len(payload) > MAX_DIAG_BYTES:
            return False
        lock_path = p.with_name(f".{p.name}.lock")
        lock_handle = _acquire_diag_lock(lock_path)
        if lock_handle is None:
            return False
        # Re-check under the exclusive lock before any replacement.
        if _has_link_component(p) or p.is_dir():
            return False
        status, existing = _read_diag_raw(p)
        if status == "UNSAFE_OR_ERROR":
            return False
        if status == "OK":
            if (existing is None
                    or existing.get("phase") != "IN_PROGRESS"
                    or existing.get("identity_hash") != safe["identity_hash"]):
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
    finally:
        if lock_path is not None and lock_handle is not None:
            try:
                _release_diag_lock(lock_path, lock_handle)
            except Exception:
                pass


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
            "USAGE_MISSING": "USAGE_MISSING",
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


def manifests(envelope=budget.DEFAULT_ENVELOPE):
    spec = budget._envelope_spec(envelope)
    gemini = manifest("gemini", "neon-api")
    params = {"thinkingLevel": "LOW", "maxOutputTokens": spec["max_output"],
              "candidateCount": 1, "tier": "standard", "price": budget.VERSION}
    if envelope == budget.SMALL_ENVELOPE:
        params["envelope"] = budget.SMALL_ENVELOPE
    gemini.update(model=budget.MODEL, provenance="NEON_API_LOCAL_UNATTESTED",
                  parameters=params)
    gemini["cost"].update(api_cash="SEE_SEPARATE_LEDGER")
    return {"gemini": gemini, "gpt": manifest("gpt", "recorded")}


class NeonAdapter(Adapter):
    last_diag = None

    @staticmethod
    def _validate_manifest(value, seat):
        encoded = canonical(value)
        allowed = (canonical(manifests(budget.DEFAULT_ENVELOPE)[seat]),
                   canonical(manifests(budget.SMALL_ENVELOPE)[seat]))
        if encoded not in allowed:
            raise ValueError("CONTROL")


def now():
    return datetime.now(timezone.utc).isoformat()


def wire(bundle, *, envelope=budget.DEFAULT_ENVELOPE):
    spec = budget._envelope_spec(envelope)
    text = ("Return only one JSON object with status and claims. Follow the prompt field. "
            + canonical(bundle))
    body = {"contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"candidateCount": 1, "maxOutputTokens": spec["max_output"],
                                 "thinkingConfig": {"thinkingLevel": "LOW"},
                                 "responseMimeType": "application/json"}}
    data = canonical(body).encode()
    if len(data) > spec["max_wire_bytes"]:
        raise ValueError("INPUT")
    if envelope == budget.SMALL_ENVELOPE and any(not (0x20 <= byte <= 0x7e) for byte in data):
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
        if diag is not None:
            if line:
                diag["transport"] = "RESPONSE_RECEIVED"
            else:
                diag["error"] = "EOF_BEFORE_STATUS"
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
                elif line:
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


def meter(response, *, envelope=budget.DEFAULT_ENVELOPE):
    spec = budget._envelope_spec(envelope)
    diag = _ACTIVE_DIAG.get()
    if diag is not None and isinstance(response, dict):
        diag["model_match"] = response.get("modelVersion") == budget.MODEL
        um = response.get("usageMetadata")
        if um is None:
            diag["missing_field"] = "usageMetadata"
        elif isinstance(um, dict):
            diag["service_tier_ok"] = um.get("serviceTier", "standard") in ("standard", "STANDARD")
            safe_usage, overflow = _clean_usage(um)
            diag["usage"] = safe_usage
            if overflow:
                diag["usage_overflow"] = True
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
    if not isinstance(u, dict):
        raise ValueError("USAGE_MISSING" if u is None else "USAGE")
    if (response.get("modelVersion") != budget.MODEL
            or u.get("serviceTier", "standard") not in ("standard", "STANDARD")):
        if diag is not None:
            diag["error"] = "MODEL_OR_TIER_BREACH"
        return None
    if u.get("toolUsePromptTokenCount", 0) != 0:
        if diag is not None:
            diag["error"] = "USAGE_BREACH"
        return None
    for field, limit in (("totalTokenCount", spec["max_total"]),
                         ("promptTokenCount", spec["max_input"]),
                         ("thoughtsTokenCount", spec["max_output"]),
                         ("candidatesTokenCount", spec["max_output"])):
        if type(u.get(field)) is int and u[field] > limit:
            if diag is not None:
                diag["error"] = "USAGE_LIMIT_BREACH"
            return None
    p, t, a, total = (u[k] for k in ("promptTokenCount", "thoughtsTokenCount",
                                     "candidatesTokenCount", "totalTokenCount"))
    if any(type(n) is not int or n < 0 for n in (p, t, a, total)):
        raise ValueError("USAGE")
    gross = p * 3 + (t + a) * 15
    if p + t + a != total or t + a > spec["max_output"] or not p or not a or gross > spec["max_pre_buffer"]:
        if diag is not None:
            diag["error"] = (
                "USAGE_LIMIT_BREACH"
                if (t + a > spec["max_output"] or gross > spec["max_pre_buffer"])
                else "USAGE_BREACH"
            )
        return None
    _check_optional(u, p, a)
    return p, t, a, gross


def output(response, key):
    diag = _ACTIVE_DIAG.get()
    if diag is not None and isinstance(response, dict):
        cands = response.get("candidates")
        if isinstance(cands, list):
            diag["candidate_count"] = min(len(cands), 999)
            if len(cands) == 1 and isinstance(cands[0], dict):
                if "finishReason" in cands[0]:
                    fr = cands[0]["finishReason"]
                    diag["finish_reason"] = fr if (type(fr) is str and fr in SAFE_FINISH_REASONS) else "UNRECOGNIZED"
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


def dispatch(store, identity, *, enabled=False, verified_price=None, cash_bound=False,
             diag_path=None, envelope=None, verified_small_price=None):
    if enabled is not True or cash_bound is not True:
        return "DISABLED"
    chosen = budget.DEFAULT_ENVELOPE if envelope is None else envelope
    if type(chosen) is not str or chosen not in budget.ENVELOPES:
        return "BLOCKED"
    try:
        return _dispatch(store, identity, verified_price, diag_path=diag_path,
                         envelope=chosen, verified_small_price=verified_small_price)
    except ValueError as exc:
        if exc.args == ("SMALL_TOKEN_BOUND_UNPROVEN",):
            return "BLOCKED_TOKEN_BOUND_UNPROVEN"
        return "BLOCKED_OR_UNKNOWN"
    except Exception:
        return "BLOCKED_OR_UNKNOWN"


def _dispatch(store, identity, version, *, diag_path=None,
              envelope=budget.DEFAULT_ENVELOPE, verified_small_price=None):
    budget.verify_price(version)
    if envelope == budget.SMALL_ENVELOPE:
        small_spec = budget.verify_small_price(verified_small_price)
        budget.require_small_token_bound_proof(small_spec)
        budget.validate_small_identity(identity)
    bundles = store.bundles(identity)
    bundle = bundles["gemini"]
    bundle_env = bundle["manifest"]["parameters"].get("envelope", budget.DEFAULT_ENVELOPE)
    if bundle_env != envelope:
        raise ValueError("ENVELOPE_MISMATCH")
    # Reconstruct both bundles from the fixed synthetic fixture before spending.
    check = NeonAdapter()
    try:
        expected = check.freeze(identity, bundle["nonce"], fixture(), manifests(envelope),
                                deadline=bundle["deadline"])
        if canonical(expected) != canonical(bundles) or instant(now()) > instant(bundle["deadline"]):
            raise ValueError("BINDING")
    finally:
        check.close()
    data = wire(bundle, envelope=envelope)
    key = os.environ.get("GEMINI_API_KEY", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{20,256}", key) or key.encode() in data:
        return "BLOCKED"
    if not store.begin(identity, "gemini", now()):
        return "ALREADY_STARTED_OR_EXPIRED"
    # Isolate all diagnostic setup so helper failures after store.begin() cannot
    # escape and leave seat.db stuck in INTENT.
    target = None
    attempt_utc = None
    t0 = None
    diag = None
    token = None
    try:
        target = diag_path if diag_path is not None else globals()["diag_path"](store, identity)
    except Exception:
        target = None
    try:
        attempt_utc = _opt_utc(now())
    except Exception:
        attempt_utc = None
    try:
        t0 = time.monotonic()
    except Exception:
        t0 = None
    try:
        diag = _new_diag(identity, digest(bundle), digest(data), attempt_utc)
        token = _ACTIVE_DIAG.set(diag)
    except Exception:
        diag = None
        token = None
    reserved = False
    sealed = False
    recorded_state = None
    finalized = False

    def _elapsed():
        if t0 is None:
            return 0
        try:
            return max(0, min(int((time.monotonic() - t0) * 1000), 86_400_000))
        except Exception:
            return 0

    def _safe_now_utc():
        try:
            return _opt_utc(now())
        except Exception:
            return None

    def persist_in_progress():
        try:
            if diag is None:
                return
            diag["stage"] = "DEADLINE"
            diag["transport"] = "UNKNOWN_0_OR_1"
            diag["recorded_utc"] = _safe_now_utc()
            diag["elapsed_ms"] = _elapsed()
            safe = _safe_diag(diag)
            store.last_diag = safe
            _write_diag(target, safe)
        except Exception:
            pass

    def finalize(outcome, usage_state, error=None):
        nonlocal finalized
        if finalized:
            return
        finalized = True
        try:
            if recorded_state == "METERED":
                outcome, usage_state = "SEALED_AWAITING_INVOICE", "METERED"
            elif recorded_state == "BREACH":
                outcome, usage_state = "BREACH", "BREACH"
            elif recorded_state == "UNKNOWN":
                outcome, usage_state = "UNKNOWN", "UNKNOWN"
            base = diag if diag is not None else _new_diag(identity, digest(bundle), digest(data), attempt_utc)
            base["phase"] = "FINAL"
            base["outcome"] = outcome
            base["usage_state"] = usage_state
            if error is not None:
                base["error"] = error
            base["recorded_utc"] = _safe_now_utc()
            base["elapsed_ms"] = _elapsed()
            safe = _safe_diag(base)
            store.last_diag = safe
            _write_diag(target, safe)
        except Exception:
            pass

    try:
        if diag is not None:
            diag["stage"] = "RESERVE"
            diag["transport"] = "NOT_SENT"
        budget.reserve(identity, digest(bundle), digest(data), envelope=envelope)
        reserved = True
        # Persist crash-recovery marker immediately after reserve commits.
        persist_in_progress()
        if instant(now()) > instant(bundle["deadline"]):
            if diag is not None:
                diag["transport"] = "NOT_SENT"
            raise ValueError("EXPIRED")
        if diag is not None:
            diag["stage"] = "POST"
            diag["transport"] = "UNKNOWN_0_OR_1"
        raw_bytes = _post(data, key)
        if diag is not None:
            diag["stage"] = "PARSE"
            diag["transport"] = "RESPONSE_RECEIVED"
        response = parse(raw_bytes)
        if diag is not None:
            diag["stage"] = "METER"
        usage = meter(response, envelope=envelope)
        if usage is None:
            breach_err = (
                diag["error"]
                if diag is not None and diag.get("error") in ("MODEL_OR_TIER_BREACH", "USAGE_LIMIT_BREACH", "USAGE_BREACH")
                else "MODEL_OR_TIER_BREACH"
            )
            if diag is not None:
                diag["error"] = breach_err
            budget.record(identity, "BREACH")
            recorded_state = "BREACH"
            store._seal(identity, "gemini", None, now(), control="UNKNOWN")
            sealed = True
            finalize("BREACH", "BREACH", breach_err)
            return "BREACH"
        if diag is not None:
            diag["stage"] = "OUTPUT"
        value = output(response, key)
        if diag is not None:
            diag["stage"] = "SEAL"
        store.seal(identity, "gemini", value, now())
        sealed = True
        if diag is not None:
            diag["stage"] = "LEDGER"
        budget.record(identity, "METERED", usage)
        recorded_state = "METERED"
        if diag is not None:
            diag["stage"] = "COMPLETE"
        finalize("SEALED_AWAITING_INVOICE", "METERED", "NONE")
        return "SEALED_AWAITING_INVOICE"
    except Exception as exc:
        stage = diag["stage"] if diag is not None else "POST"
        err = _classify_error(stage, exc, diag or {})
        if diag is not None and recorded_state not in ("METERED", "BREACH"):
            diag["error"] = err
        try:
            if reserved and recorded_state is None:
                budget.record(identity, "UNKNOWN")
                recorded_state = "UNKNOWN"
            if not sealed:
                store._seal(identity, "gemini", None, now(), control="UNKNOWN")
                sealed = True
        finally:
            if recorded_state == "METERED":
                finalize("SEALED_AWAITING_INVOICE", "METERED", "NONE")
            elif recorded_state == "BREACH":
                breach_err = (
                    diag["error"]
                    if diag is not None and diag.get("error") in ("MODEL_OR_TIER_BREACH", "USAGE_LIMIT_BREACH", "USAGE_BREACH")
                    else "MODEL_OR_TIER_BREACH"
                )
                finalize("BREACH", "BREACH", breach_err)
            else:
                finalize("UNKNOWN" if reserved else "BLOCKED", "UNKNOWN" if reserved else None, err)
        if recorded_state == "METERED":
            return "SEALED_AWAITING_INVOICE"
        if recorded_state == "BREACH":
            return "BREACH"
        return "UNKNOWN" if reserved else "BLOCKED"
    finally:
        if token is not None:
            try:
                _ACTIVE_DIAG.reset(token)
            except Exception:
                pass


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
            sub.add_argument("--envelope", choices=tuple(budget.ENVELOPES), default=budget.DEFAULT_ENVELOPE)
        elif action == "send":
            sub.add_argument("--enable-neon-api", action="store_true", required=True)
            sub.add_argument("--verified-price", required=True)
            sub.add_argument("--verified-cash-bound", action="store_true", required=True)
            sub.add_argument("--envelope", choices=tuple(budget.ENVELOPES), default=budget.DEFAULT_ENVELOPE)
            sub.add_argument("--verified-small-price")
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
        if _has_link_component(db_path) or not _is_regular_single_link(db_path):
            return None
        return read_diag(_diag_file(_OS.path.abspath(str(db_path)), args.identity), expected_identity=args.identity)
    if args.action == "send" and not Path(args.db).is_file():
        return "BLOCKED"
    store = NeonAdapter(args.db)
    try:
        if args.action == "prepare":
            return store.freeze(args.identity, args.nonce, fixture(), manifests(args.envelope), deadline=args.deadline)
        return dispatch(store, args.identity, enabled=args.enable_neon_api,
                        verified_price=args.verified_price, cash_bound=args.verified_cash_bound,
                        envelope=args.envelope, verified_small_price=args.verified_small_price)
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
