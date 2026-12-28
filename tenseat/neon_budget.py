"""One local Gate D cash envelope. All money in integer micro-USD."""
from decimal import Decimal, localcontext
import json
import sqlite3
import re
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
SMALL_PIN = "45c698a967652da60bea4a6fcb834bf4ebd01b5c994a4c6a36c9fa03f0723b01"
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
SMALL_HOLD = (SMALL_PRE_BUFFER_MAX * SMALL_BUFFER_NUM + SMALL_BUFFER_DEN - 1) // SMALL_BUFFER_DEN  # 64,512
SMALL_TARGET_CEILING = 100_000
SMALL_TOKEN_BOUND_STATUS = "CONSERVATIVE_ENGINEERING_BOUND_NOT_VENDOR_PROOF"
ORIGINAL_ATTEMPT_IDENTITY = "neon-synthetic-01"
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


@contextmanager
def _locked(path):
    if path.is_symlink():
        raise ValueError("AUTHORITY")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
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


def _valid_small_usage(prompt, thoughts, answer, gross):
    return (
        all(type(x) is int and x >= 0 for x in (prompt, thoughts, answer, gross))
        and 0 < prompt <= SMALL_INPUT
        and thoughts <= SMALL_OUTPUT
        and 0 < answer <= SMALL_OUTPUT
        and thoughts + answer <= SMALL_OUTPUT
        and prompt + thoughts + answer <= SMALL_TOTAL
        and gross == prompt * 3 + (thoughts + answer) * 15
        and gross <= SMALL_PRE_BUFFER_MAX
    )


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
        verify_small_price(SMALL_VERSION)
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
        [(expected, hold_amount)] = db.execute("""SELECT gross,amount FROM results JOIN holds USING(id)
                                   WHERE id=? AND state='METERED'""", (key,))
        spec = _envelope_by_hold(hold_amount)
        valid = (all(type(x) is int and 0 <= x <= LIMIT for x in (gross, credits, cash))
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
    """Read-only gate verifying existing authority and retained UNKNOWN hold before small opt-in."""
    _check_prior(prior)
    verify_small_price(SMALL_VERSION)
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
