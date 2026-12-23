"""One local Gate D cash envelope. All money in integer micro-USD."""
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


def unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("DUPLICATE")
    return result


def verify_price(version):
    if version != VERSION or digest(json.loads(PRICE.read_text("utf8"), object_pairs_hook=unique)) != PIN:
        raise ValueError("PRICE_UNVERIFIED")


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


def balance(db):
    [(run, pin, cap, prior)] = db.execute("SELECT run,pin,cap,prior FROM policy")
    if (run, pin, cap) != (RUN, PIN, LIMIT) or not 10_000 <= prior <= LIMIT:
        raise ValueError("POLICY")
    used = prior
    stopped = False
    for amount, result, cash, invoice in db.execute("""
            SELECT amount,r.state,actual_cash,i.state FROM holds
            LEFT JOIN results r USING(id) LEFT JOIN invoices i USING(id)"""):
        if amount != HOLD:
            raise ValueError("HOLD")
        stopped |= "BREACH" in (result, invoice)
        used += cash if invoice == "VERIFIED" else max(amount, cash or 0)
    return {"used": used, "stopped": stopped or used > LIMIT, "prior": prior}


def reserve(identity, request_hash, wire_hash):
    with transaction() as db:
        status = balance(db)
        if status["stopped"] or status["used"] + HOLD > LIMIT:
            raise ValueError("BLOCKED")
        db.execute("INSERT INTO holds VALUES(?,?,?,?)",
                   (digest(identity), request_hash, wire_hash, HOLD))


def record(identity, state, usage=(None, None, None, None)):
    with transaction() as db:
        db.execute("INSERT INTO results VALUES(?,?,?,?,?,?)", (digest(identity), state, *usage))


def reconcile(identity, gross, credits, cash):
    """Only final, attributable USD invoices. An anomaly is permanent."""
    with transaction() as db:
        balance(db)
        key = digest(identity)
        [(expected,)] = db.execute("""SELECT gross FROM results JOIN holds USING(id)
                                   WHERE id=? AND state='METERED'""", (key,))
        valid = (all(type(x) is int and 0 <= x <= LIMIT for x in (gross, credits, cash))
                 and gross == expected and credits <= gross
                 and gross - credits <= cash <= (gross * 3 + 1) // 2)
        state = "VERIFIED" if valid else "BREACH"
        db.execute("INSERT INTO invoices VALUES(?,?,?,?,?)",
                   (key, gross if type(gross) is int and 0 <= gross < 2**63 else None,
                    credits if valid else None,
                    cash if type(cash) is int and 0 <= cash < 2**63 else None, state))
        return state


def report():
    with transaction() as db:
        db.row_factory = sqlite3.Row
        return {**balance(db), "run": RUN, "cap": LIMIT, "price": VERSION,
                "attempts": [dict(row) for row in db.execute("""
            SELECT h.*,coalesce(r.state,'UNKNOWN') AS usage_state,prompt,thoughts,answer,
                   gross,billed_gross,verified_credits,actual_cash,i.state AS invoice_state
            FROM holds h LEFT JOIN results r USING(id) LEFT JOIN invoices i USING(id)""")]}
