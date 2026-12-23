"""One local Gate D cash envelope. All money in integer micro-USD."""
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .research.common import digest

LEDGER = Path.home() / ".tenseat-neon-v1.sqlite"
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


def verify_price(version):
    if version != VERSION or digest(json.loads(PRICE.read_text("utf8"))) != PIN:
        raise ValueError("PRICE_UNVERIFIED")


@contextmanager
def transaction():
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


def setup(prior):
    if type(prior) is not int or not 10_000 <= prior <= LIMIT:
        raise ValueError("PRIOR_REQUIRED")
    verify_price(VERSION)
    LEDGER.touch(exist_ok=False)
    with transaction() as db:
        db.execute("CREATE TABLE policy(run TEXT PRIMARY KEY, pin TEXT, cap INTEGER, prior INTEGER) STRICT")
        db.execute("INSERT INTO policy VALUES(?,?,?,?)", (RUN, PIN, LIMIT, prior))
        db.execute("""CREATE TABLE holds(id TEXT PRIMARY KEY, request_hash TEXT UNIQUE,
                   wire_hash TEXT, amount INTEGER) STRICT""")
        db.execute("""CREATE TABLE results(id TEXT PRIMARY KEY, state TEXT, prompt INTEGER,
                   thoughts INTEGER, answer INTEGER, gross INTEGER) STRICT""")
        db.execute("""CREATE TABLE invoices(id TEXT PRIMARY KEY, billed_gross INTEGER, verified_credits INTEGER,
                   actual_cash INTEGER, state TEXT) STRICT""")
        for table in ("policy", "holds", "results", "invoices"):
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER forbid_{table}_{op} BEFORE {op} ON {table}
                            BEGIN SELECT RAISE(ABORT,'immutable'); END""")


def balance(db):
    [(run, pin, cap, prior)] = db.execute("SELECT * FROM policy")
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
