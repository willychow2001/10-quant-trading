"""One local Gate D cash envelope. All money in integer micro-USD."""
from decimal import Decimal, localcontext
import json
import os
import sqlite3
import re
import stat
import sys
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .research.common import digest

# Owner-specific authority. Never derive either path from process environment.
LEDGER = Path("C:/Users/VisMed/.tenseat-neon-v1.sqlite")
ANCHOR = Path("C:/Users/VisMed/AppData/Local/tenseat-neon-activation-v1.sqlite")
PRICE = Path(__file__).with_name("neon-v1.json")
PIN = "8ae417f4bef3e502454cb599d71b8f07d480043d96a5988afde6d99aac1c8036"
VERSION = "neon-standard-20261223-v1"
MODEL = "gemini-4-neon"
RUN = "gate-d-owner-20261223"
LIMIT = 5_000_000
CONTEXT = 1_048_576
OUTPUT = 512
# Round up with a 50% allowance, conditional on owner verifying this bound.
HOLD = ((CONTEXT * 3 + OUTPUT * 15) * 3 + 1) // 2

# Opt-in small-budget envelope on the SAME ledger/anchor authority.
# Conservative engineering bound, NOT a vendor tokenizer proof (countTokens forbidden offline).
DEFAULT_ENVELOPE = "full-v1"
SMALL_ENVELOPE = "small-v1"
SMALL_PRICE = Path(__file__).with_name("neon-small-v1.json")
SMALL_PIN = "384b68cdebc326b897f4e215fb427f9b841260e7c80ec569fc69d37ccdaa4474"
SMALL_VERSION = "neon-small-20261228-v1"
SMALL_MAX_WIRE_BYTES = 2_048
SMALL_BYTE_TO_TOKEN_FACTOR = 1
SMALL_OVERHEAD_TOKENS = 6_144
SMALL_INPUT = SMALL_MAX_WIRE_BYTES * SMALL_BYTE_TO_TOKEN_FACTOR + SMALL_OVERHEAD_TOKENS  # 8,192
SMALL_OUTPUT = 512
SMALL_TOTAL = SMALL_INPUT + SMALL_OUTPUT  # 8,704
SMALL_PRE_BUFFER_MAX = SMALL_INPUT * 3 + SMALL_OUTPUT * 15  # 32,256
SMALL_BUFFER_NUM = 2
SMALL_BUFFER_DEN = 1
SMALL_HOLD = (SMALL_PRE_BUFFER_MAX * SMALL_BUFFER_NUM + SMALL_BUFFER_DEN - 1) // SMALL_BUFFER_DEN  # 64,512 (hypothetical estimate only)
SMALL_TARGET_CEILING = 100_000
SMALL_TOKEN_BOUND_STATUS = "CONSERVATIVE_ENGINEERING_BOUND_NOT_VENDOR_PROOF"
ORIGINAL_ATTEMPT_IDENTITY = "neon-synthetic-01"
EXPECTED_MSIX_PFN = "PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0"
UNSAFE_TRUST_PROXY_ENV_VARS = (
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONINSPECT",
    "SSLKEYLOGFILE", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
    "https_proxy", "http_proxy", "all_proxy", "no_proxy",
)
_LINK_REPARSE_TAGS = frozenset({
    getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
    getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
})
_MSIX_PFN_RE = re.compile(r"(?:Program Files\\WindowsApps|Microsoft\\WindowsApps)\\([^\\/]+)", re.IGNORECASE)
_MSIX_FAMILY_RE = re.compile(r"^([A-Za-z0-9.\-]+)_[0-9.]+_[A-Za-z0-9]+__([A-Za-z0-9]+)$")
_SMALL_IDENTITY_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,47}")

ENVELOPES = {
    DEFAULT_ENVELOPE: {
        "name": DEFAULT_ENVELOPE,
        "hold": HOLD,
        "max_wire_bytes": 32_000,
        "max_input": CONTEXT,
        "max_output": OUTPUT,
        "max_total": CONTEXT,
        "max_pre_buffer": CONTEXT * 3 + OUTPUT * 15,
        "buffer_num": 3,
        "buffer_den": 2,
    },
    SMALL_ENVELOPE: {
        "name": SMALL_ENVELOPE,
        "hold": SMALL_HOLD,
        "max_wire_bytes": SMALL_MAX_WIRE_BYTES,
        "max_input": SMALL_INPUT,
        "max_output": SMALL_OUTPUT,
        "max_total": SMALL_TOTAL,
        "max_pre_buffer": SMALL_PRE_BUFFER_MAX,
        "buffer_num": SMALL_BUFFER_NUM,
        "buffer_den": SMALL_BUFFER_DEN,
    },
}


def _ceil_ratio(value, num, den):
    if any(type(x) is not int for x in (value, num, den)) or value < 0 or num < 1 or den < 1:
        raise ValueError("ARITHMETIC")
    with localcontext() as ctx:
        ctx.prec = 28
        dec_val = (Decimal(value) * Decimal(num)) / Decimal(den)
    int_ceil = (value * num + den - 1) // den
    if Decimal(int_ceil) < dec_val or Decimal(int_ceil - 1) >= dec_val:
        raise ValueError("ARITHMETIC")
    return int_ceil


def _envelope_spec(envelope):
    if type(envelope) is not str or envelope not in ENVELOPES:
        raise ValueError("ENVELOPE")
    return ENVELOPES[envelope]


def _envelope_by_hold(amount):
    for spec in ENVELOPES.values():
        if type(amount) is int and amount == spec["hold"]:
            return spec
    raise ValueError("HOLD")


def validate_small_identity(identity):
    if (type(identity) is not str
            or not _SMALL_IDENTITY_RE.fullmatch(identity)
            or identity == ORIGINAL_ATTEMPT_IDENTITY):
        raise ValueError("SMALL_IDENTITY")
    return identity


def unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("DUPLICATE")
    return result


def verify_price(version):
    if version != VERSION or digest(json.loads(PRICE.read_text("utf8"), object_pairs_hook=unique)) != PIN:
        raise ValueError("PRICE_UNVERIFIED")


def verify_small_price(version):
    """Verify frozen base pricing plus small-envelope spec with exact integer/Decimal checks."""
    verify_price(VERSION)
    if type(version) is not str or version != SMALL_VERSION:
        raise ValueError("SMALL_PRICE_UNVERIFIED")
    spec = json.loads(SMALL_PRICE.read_text("utf8"), object_pairs_hook=unique)
    if digest(spec) != SMALL_PIN:
        raise ValueError("SMALL_PRICE_UNVERIFIED")
    expected_exact = {
        "version": SMALL_VERSION,
        "envelope": SMALL_ENVELOPE,
        "base_price_version": VERSION,
        "base_price_pin": PIN,
        "model": MODEL,
        "tier": "standard",
        "input_micro_usd": 3,
        "output_including_thinking_micro_usd": 15,
        "max_wire_bytes": SMALL_MAX_WIRE_BYTES,
        "byte_to_token_factor": SMALL_BYTE_TO_TOKEN_FACTOR,
        "special_overhead_tokens": SMALL_OVERHEAD_TOKENS,
        "max_input_tokens": SMALL_INPUT,
        "max_output_tokens": SMALL_OUTPUT,
        "max_total_tokens": SMALL_TOTAL,
        "pre_buffer_max_micro_usd": SMALL_PRE_BUFFER_MAX,
        "buffer_numerator": SMALL_BUFFER_NUM,
        "buffer_denominator": SMALL_BUFFER_DEN,
        "reserve_micro_usd": SMALL_HOLD,
        "target_ceiling_micro_usd": SMALL_TARGET_CEILING,
        "token_bound_status": SMALL_TOKEN_BOUND_STATUS,
    }
    for k, v in expected_exact.items():
        if k not in spec or type(spec[k]) is not type(v) or spec[k] != v:
            raise ValueError("SMALL_PRICE_UNVERIFIED")
    if set(spec) != set(expected_exact) | {"assumptions"}:
        raise ValueError("SMALL_PRICE_UNVERIFIED")
    if (not isinstance(spec["assumptions"], list) or not spec["assumptions"]
            or any(type(item) is not str or not item for item in spec["assumptions"])):
        raise ValueError("SMALL_PRICE_UNVERIFIED")
    with localcontext() as ctx:
        ctx.prec = 28
        in_tok = Decimal(spec["max_wire_bytes"]) * Decimal(spec["byte_to_token_factor"]) + Decimal(spec["special_overhead_tokens"])
        tot_tok = in_tok + Decimal(spec["max_output_tokens"])
        pre_buf = in_tok * Decimal(spec["input_micro_usd"]) + Decimal(spec["max_output_tokens"]) * Decimal(spec["output_including_thinking_micro_usd"])
    if (in_tok != Decimal(SMALL_INPUT) or tot_tok != Decimal(SMALL_TOTAL)
            or pre_buf != Decimal(SMALL_PRE_BUFFER_MAX)
            or _ceil_ratio(SMALL_PRE_BUFFER_MAX, SMALL_BUFFER_NUM, SMALL_BUFFER_DEN) != SMALL_HOLD
            or not 0 < SMALL_HOLD <= SMALL_TARGET_CEILING < LIMIT):
        raise ValueError("SMALL_PRICE_UNVERIFIED")
    return spec


def _is_link_stat(st):
    return (
        stat.S_ISLNK(st.st_mode)
        or getattr(st, "st_reparse_tag", 0) in _LINK_REPARSE_TAGS
    )


def _check_one_path_link(p, *, allow_missing=False):
    try:
        st = os.lstat(str(p))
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
    """Reject symlinks, NTFS directory junctions, and link reparse points on leaf or any ancestor."""
    try:
        raw_str = os.fspath(path)
        if not raw_str or "\x00" in raw_str:
            return True
    except TypeError:
        return True
    raw = Path(raw_str)
    if ".." in raw.parts:
        prefix = None
        for part in raw.parts:
            prefix = Path(part) if prefix is None else prefix / part
            if _check_one_path_link(prefix, allow_missing=True):
                return True
    abs_path = Path(os.path.abspath(raw_str))
    if _check_one_path_link(abs_path, allow_missing=True):
        return True
    for parent in abs_path.parents:
        if _check_one_path_link(parent, allow_missing=False):
            return True
    return False


def _extract_msix_pfn(path_text):
    if not path_text:
        return None
    norm = str(path_text).replace("/", "\\")
    match = _MSIX_PFN_RE.search(norm)
    if not match:
        return None
    raw_name = match.group(1)
    # Program Files\WindowsApps includes version/arch: Name_Ver_Arch__PubId -> Name_PubId
    fam = _MSIX_FAMILY_RE.match(raw_name)
    if fam:
        return f"{fam.group(1)}_{fam.group(2)}"
    return raw_name


def inspect_runtime_namespace(*, base_prefix=None, base_executable=None, platform=None):
    """Pure runtime namespace inspection (never accesses real formal DBs or secrets)."""
    plat = sys.platform if platform is None else platform
    bp = sys.base_prefix if base_prefix is None else base_prefix
    be = getattr(sys, "_base_executable", "") if base_executable is None else base_executable
    if plat != "win32":
        return {"mode": "NON_WINDOWS", "package_family_name": None, "local_appdata_split_risk": False}
    pfn_prefix = _extract_msix_pfn(bp)
    pfn_exec = _extract_msix_pfn(be)
    if pfn_prefix is not None or pfn_exec is not None:
        if pfn_prefix and pfn_exec and pfn_prefix.casefold() != pfn_exec.casefold():
            raise ValueError("RUNTIME_NAMESPACE_MISMATCH")
        pfn = pfn_prefix or pfn_exec
        return {"mode": "MSIX_VIRTUALIZED", "package_family_name": pfn, "local_appdata_split_risk": True}
    return {"mode": "NATIVE_WIN32", "package_family_name": None, "local_appdata_split_risk": True}


def require_expected_msix_namespace(*, expected_pfn=EXPECTED_MSIX_PFN, base_prefix=None,
                                    base_executable=None, platform=None):
    """Fail closed if runtime namespace does not match the pinned original host MSIX PFN."""
    info = inspect_runtime_namespace(
        base_prefix=base_prefix, base_executable=base_executable, platform=platform
    )
    if (info["mode"] != "MSIX_VIRTUALIZED"
            or not isinstance(info["package_family_name"], str)
            or info["package_family_name"].casefold() != expected_pfn.casefold()):
        raise ValueError("RUNTIME_NAMESPACE_MISMATCH")
    return info


def assert_safe_env_overrides(environ=None):
    """Fail closed on unsafe Python/TLS/proxy environment overrides without reading/logging values."""
    env = os.environ if environ is None else environ
    for name in UNSAFE_TRUST_PROXY_ENV_VARS:
        if env.get(name):
            raise ValueError("UNSAFE_ENV_OVERRIDE")


def require_small_token_bound_proof(spec):
    """Hard fail-closed gate: offline scope has NO vendor-proven token bound.

    No operator confirmation, string label, margin, or post-hoc BREACH may waive
    this gate. Do NOT invent a proof status or self-signed JSON bypass here;
    unlocking requires a separate reviewed evidence workflow and code change.
    """
    raise ValueError("SMALL_TOKEN_BOUND_UNPROVEN")


@contextmanager
def _locked(path):
    if _has_link_component(path):
        raise ValueError("AUTHORITY")
    try:
        pre = os.lstat(os.fspath(path))
    except FileNotFoundError:
        raise sqlite3.OperationalError("AUTHORITY_MISSING") from None
    except OSError:
        raise ValueError("AUTHORITY") from None
    if not stat.S_ISREG(pre.st_mode) or pre.st_nlink != 1 or _is_link_stat(pre):
        raise ValueError("AUTHORITY")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
        try:
            post = os.lstat(os.fspath(path))
        except OSError:
            raise ValueError("AUTHORITY") from None
        if (not stat.S_ISREG(post.st_mode) or post.st_nlink != 1 or _is_link_stat(post)
                or (pre.st_dev, pre.st_ino) != (post.st_dev, post.st_ino)):
            raise ValueError("AUTHORITY")
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


def _snapshot(db):
    return digest({name: [tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY 1")]
                   for name in ("policy", "holds", "results", "invoices")})


@contextmanager
def transaction():
    # Always lock ledger first. Publish the independent checkpoint FIRST while
    # retaining the ledger lock. A crash between commits therefore stops the run.
    with _locked(LEDGER) as db, _locked(ANCHOR) as anchor:
        [(epoch, audit, seq, expected)] = anchor.execute(
            "SELECT epoch,audit,seq,snapshot FROM history ORDER BY seq DESC LIMIT 1")
        [(actual_epoch, actual_audit)] = db.execute("SELECT epoch,audit FROM policy")
        if ((epoch, audit) != (actual_epoch, actual_audit) or _snapshot(db) != expected
                or anchor.execute("SELECT count(*) FROM history").fetchone()[0] != seq):
            raise ValueError("AUDIT_REQUIRED")
        yield db
        if db.total_changes:
            anchor.execute("INSERT INTO history VALUES(?,?,?,?)",
                           (seq + 1, epoch, audit, _snapshot(db)))


def _check_prior(prior):
    if type(prior) is not int or not 10_000 <= prior <= LIMIT:
        raise ValueError("PRIOR_REQUIRED")
    verify_price(VERSION)


def setup(prior):
    """Routine preflight only. Never provision, reset or repair authority."""
    _check_prior(prior)
    with transaction() as db:
        status = balance(db)
        if status["prior"] != prior or status["stopped"]:
            raise ValueError("AUDIT_REQUIRED")


def activate_once(run, prior, audit_sha256):
    """Out-of-band first provisioning only, after documented owner reconciliation.

    No CLI fallback. The digest identifies external evidence, not a signature.
    Never remove artifacts after a failure, even if they appear empty.
    """
    _check_prior(prior)
    if run != RUN or not re.fullmatch("[0-9a-f]{64}", audit_sha256):
        raise ValueError("AUDIT_REQUIRED")
    if LEDGER.exists() or ANCHOR.exists():
        raise FileExistsError("AUDIT_REQUIRED")
    ANCHOR.touch(exist_ok=False)
    LEDGER.touch(exist_ok=False)
    epoch = uuid.uuid4().hex
    with _locked(LEDGER) as db, _locked(ANCHOR) as anchor:
        anchor.execute("""CREATE TABLE history(seq INTEGER PRIMARY KEY, epoch TEXT,
                       audit TEXT, snapshot TEXT) STRICT""")
        db.execute("""CREATE TABLE policy(run TEXT PRIMARY KEY, pin TEXT, cap INTEGER,
                   prior INTEGER, epoch TEXT, audit TEXT) STRICT""")
        db.execute("INSERT INTO policy VALUES(?,?,?,?,?,?)",
                   (RUN, PIN, LIMIT, prior, epoch, audit_sha256))
        db.execute("""CREATE TABLE holds(id TEXT PRIMARY KEY, request_hash TEXT UNIQUE,
                   wire_hash TEXT, amount INTEGER) STRICT""")
        db.execute("""CREATE TABLE results(id TEXT PRIMARY KEY, state TEXT, prompt INTEGER,
                   thoughts INTEGER, answer INTEGER, gross INTEGER) STRICT""")
        db.execute("""CREATE TABLE invoices(id TEXT PRIMARY KEY, billed_gross INTEGER, verified_credits INTEGER,
                   actual_cash INTEGER, state TEXT) STRICT""")
        for table in ("policy", "holds", "results", "invoices", "history"):
            target = anchor if table == "history" else db
            for op in ("UPDATE", "DELETE"):
                target.execute(f"""CREATE TRIGGER forbid_{table}_{op} BEFORE {op} ON {table}
                            BEGIN SELECT RAISE(ABORT,'immutable'); END""")
        anchor.execute("INSERT INTO history VALUES(1,?,?,?)", (epoch, audit_sha256, _snapshot(db)))


def _valid_usage_for_spec(spec, prompt, thoughts, answer, gross):
    return (
        all(type(x) is int and x >= 0 for x in (prompt, thoughts, answer, gross))
        and 0 < prompt <= spec["max_input"]
        and thoughts <= spec["max_output"]
        and 0 < answer <= spec["max_output"]
        and thoughts + answer <= spec["max_output"]
        and prompt + thoughts + answer <= spec["max_total"]
        and gross == prompt * 3 + (thoughts + answer) * 15
        and gross <= spec["max_pre_buffer"]
    )


def _valid_small_usage(prompt, thoughts, answer, gross):
    return _valid_usage_for_spec(ENVELOPES[SMALL_ENVELOPE], prompt, thoughts, answer, gross)


def balance(db):
    [(run, pin, cap, prior)] = db.execute("SELECT run,pin,cap,prior FROM policy")
    if (run, pin, cap) != (RUN, PIN, LIMIT) or not 10_000 <= prior <= LIMIT:
        raise ValueError("POLICY")
    used = prior
    stopped = False
    for amount, result, prompt, thoughts, answer, gross, cash, invoice in db.execute("""
            SELECT amount,r.state,prompt,thoughts,answer,gross,actual_cash,i.state FROM holds
            LEFT JOIN results r USING(id) LEFT JOIN invoices i USING(id)"""):
        spec = _envelope_by_hold(amount)
        stopped |= "BREACH" in (result, invoice)
        if spec["name"] == SMALL_ENVELOPE and result == "METERED":
            if not _valid_small_usage(prompt, thoughts, answer, gross):
                stopped = True
        used += cash if invoice == "VERIFIED" else max(amount, cash or 0)
    return {"used": used, "stopped": stopped or used > LIMIT, "prior": prior}


def reserve(identity, request_hash, wire_hash, *, envelope=DEFAULT_ENVELOPE):
    spec = _envelope_spec(envelope)
    if envelope == SMALL_ENVELOPE:
        small_spec = verify_small_price(SMALL_VERSION)
        require_small_token_bound_proof(small_spec)
    with transaction() as db:
        status = balance(db)
        if status["stopped"] or status["used"] + spec["hold"] > LIMIT:
            raise ValueError("BLOCKED")
        db.execute("INSERT INTO holds VALUES(?,?,?,?)",
                   (digest(identity), request_hash, wire_hash, spec["hold"]))


def record(identity, state, usage=(None, None, None, None)):
    key = digest(identity)
    with transaction() as db:
        row = db.execute("SELECT amount FROM holds WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("HOLD_MISSING")
        spec = _envelope_by_hold(row[0])
        if state == "METERED" and spec["name"] == SMALL_ENVELOPE:
            if len(usage) != 4 or not _valid_small_usage(*usage):
                raise ValueError("SMALL_LIMIT")
        db.execute("INSERT INTO results VALUES(?,?,?,?,?,?)", (key, state, *usage))


def reconcile(identity, gross, credits, cash):
    """Only final, attributable USD invoices. An anomaly is permanent."""
    with transaction() as db:
        balance(db)
        key = digest(identity)
        [(prompt, thoughts, answer, expected, hold_amount)] = db.execute("""
            SELECT prompt,thoughts,answer,gross,amount FROM results JOIN holds USING(id)
            WHERE id=? AND state='METERED'""", (key,))
        spec = _envelope_by_hold(hold_amount)
        usage_ok = _valid_usage_for_spec(spec, prompt, thoughts, answer, expected)
        valid = (usage_ok
                 and all(type(x) is int and 0 <= x <= LIMIT for x in (gross, credits, cash))
                 and expected <= spec["max_pre_buffer"]
                 and gross == expected and credits <= gross
                 and gross - credits <= cash <= _ceil_ratio(gross, spec["buffer_num"], spec["buffer_den"])
                 and (spec["name"] != SMALL_ENVELOPE or cash <= spec["hold"]))
        state = "VERIFIED" if valid else "BREACH"
        db.execute("INSERT INTO invoices VALUES(?,?,?,?,?)",
                   (key, gross if type(gross) is int and 0 <= gross < 2**63 else None,
                    credits if valid else None,
                    cash if type(cash) is int and 0 <= cash < 2**63 else None, state))
        return state


def small_preflight_existing(prior, *, old_identity=ORIGINAL_ATTEMPT_IDENTITY, new_identity=None):
    """Read-only gate verifying existing authority, then hard-blocking unproven small token bound."""
    _check_prior(prior)
    small_spec = verify_small_price(SMALL_VERSION)
    require_small_token_bound_proof(small_spec)
    if new_identity is not None:
        validate_small_identity(new_identity)
    with transaction() as db:
        status = balance(db)
        if status["prior"] != prior or status["stopped"]:
            raise ValueError("AUDIT_REQUIRED")
        old_key = digest(old_identity)
        old_row = db.execute("""SELECT amount,r.state,i.state FROM holds h
                                LEFT JOIN results r USING(id) LEFT JOIN invoices i USING(id)
                                WHERE h.id=?""", (old_key,)).fetchone()
        if old_row is None or old_row[0] != HOLD or old_row[1] != "UNKNOWN" or old_row[2] is not None:
            raise ValueError("OLD_UNKNOWN_REQUIRED")
        if new_identity is not None:
            new_key = digest(new_identity)
            if db.execute("SELECT 1 FROM holds WHERE id=?", (new_key,)).fetchone() is not None:
                raise ValueError("ALREADY_ATTEMPTED")
        if status["used"] + SMALL_HOLD > LIMIT:
            raise ValueError("BLOCKED")
        attempts_count = db.execute("SELECT count(*) FROM holds").fetchone()[0]
        return {
            "run": RUN,
            "cap": LIMIT,
            "prior": status["prior"],
            "used": status["used"],
            "remaining": LIMIT - status["used"],
            "old_hold": HOLD,
            "small_hold": SMALL_HOLD,
            "stopped": False,
            "attempts_count": attempts_count,
        }


def report():
    with transaction() as db:
        db.row_factory = sqlite3.Row
        status = balance(db)
        attempts = []
        for row in db.execute("""
            SELECT h.*,coalesce(r.state,'UNKNOWN') AS usage_state,prompt,thoughts,answer,
                   gross,billed_gross,verified_credits,actual_cash,i.state AS invoice_state
            FROM holds h LEFT JOIN results r USING(id) LEFT JOIN invoices i USING(id)"""):
            item = dict(row)
            item["envelope"] = _envelope_by_hold(item["amount"])["name"]
            attempts.append(item)
        return {**status, "remaining": max(0, LIMIT - status["used"]),
                "run": RUN, "cap": LIMIT, "price": VERSION, "attempts": attempts}
