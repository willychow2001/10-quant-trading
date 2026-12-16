"""Durable SQLite ledger; account data is stored as integer USD cents."""
from contextlib import contextmanager
import sqlite3

from .models import Bar, utc_instant


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(
          event_id TEXT, strategy TEXT, snapshot TEXT NOT NULL, body TEXT NOT NULL,
          status TEXT NOT NULL, reasons TEXT NOT NULL DEFAULT '[]', shares INTEGER NOT NULL DEFAULT 0,
          decided_at TEXT,
          PRIMARY KEY(event_id,strategy));
        CREATE TABLE IF NOT EXISTS seats(
          event_id TEXT, strategy TEXT, seat INTEGER CHECK(seat BETWEEN 1 AND 10),
          commitment TEXT NOT NULL, vote TEXT,
          PRIMARY KEY(event_id,strategy,seat),
          FOREIGN KEY(event_id,strategy) REFERENCES runs(event_id,strategy));
        CREATE TABLE IF NOT EXISTS positions(
          event_id TEXT, strategy TEXT, symbol TEXT NOT NULL, shares INTEGER NOT NULL CHECK(shares>0),
          entry_cents INTEGER NOT NULL, cost_cents INTEGER NOT NULL, mark_cents INTEGER NOT NULL,
          opened_at TEXT NOT NULL, plan TEXT NOT NULL,
          PRIMARY KEY(event_id,strategy),
          FOREIGN KEY(event_id,strategy) REFERENCES runs(event_id,strategy));
        CREATE TABLE IF NOT EXISTS fills(
          id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, strategy TEXT NOT NULL,
          side TEXT NOT NULL CHECK(side IN ('BUY','SELL')), shares INTEGER NOT NULL CHECK(shares>0),
          price_cents INTEGER NOT NULL, gross_cents INTEGER NOT NULL, fee_cents INTEGER NOT NULL,
          at TEXT NOT NULL, reason TEXT NOT NULL,
          UNIQUE(event_id,strategy,side),
          FOREIGN KEY(event_id,strategy) REFERENCES runs(event_id,strategy));
        CREATE TABLE IF NOT EXISTS ledger(
          id INTEGER PRIMARY KEY, kind TEXT NOT NULL, delta_cents INTEGER NOT NULL,
          fill_id INTEGER UNIQUE REFERENCES fills(id), at TEXT NOT NULL,
          units_delta TEXT NOT NULL DEFAULT '0');
        CREATE TABLE IF NOT EXISTS bars(id TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bar_instants(
          symbol TEXT NOT NULL, at_utc TEXT NOT NULL,
          bar_id TEXT UNIQUE NOT NULL REFERENCES bars(id),
          PRIMARY KEY(symbol,at_utc));
        CREATE TABLE IF NOT EXISTS deposits(
          id TEXT PRIMARY KEY, body TEXT NOT NULL, ledger_id INTEGER UNIQUE NOT NULL REFERENCES ledger(id));
        """)
        if "decided_at" not in {r[1] for r in self.db.execute("PRAGMA table_info(runs)")}:
            self.db.execute("ALTER TABLE runs ADD COLUMN decided_at TEXT")
        # Upgrade pre-identity M1 histories atomically. Never choose one of two
        # conflicting observations or rewrite their already-simulated financial history.
        try:
            with self.atomic():
                for row in self.db.execute("SELECT id,body FROM bars ORDER BY id").fetchall():
                    bar = Bar.model_validate_json(row["body"])
                    if row["id"] != bar.id:
                        raise ValueError("Stored bar ID does not match its payload")
                    key = (bar.symbol, utc_instant(bar.at))
                    existing = self.db.execute("SELECT bar_id FROM bar_instants WHERE symbol=? AND at_utc=?", key).fetchone()
                    if existing and existing[0] != bar.id:
                        raise ValueError("Existing history has conflicting symbol/instant bars; use a new simulation database")
                    by_id = self.db.execute("SELECT symbol,at_utc FROM bar_instants WHERE bar_id=?", (bar.id,)).fetchone()
                    if by_id and tuple(by_id) != key:
                        raise ValueError("Stored bar identity metadata does not match its payload")
                    if not existing:
                        self.db.execute("INSERT INTO bar_instants VALUES(?,?,?)", (*key, bar.id))
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def atomic(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    @contextmanager
    def read(self):
        """One consistent read snapshot, without acquiring a write transaction."""
        self.db.execute("BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def close(self):
        self.db.close()
