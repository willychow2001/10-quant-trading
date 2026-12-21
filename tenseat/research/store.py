"""Separate append-only research database; no account/ledger initialization."""
import json
import sqlite3
from contextlib import contextmanager

from .common import canonical, digest


class ResearchStore:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        tables = {r[0] for r in self.db.execute("select name from sqlite_master where type='table'")}
        allowed = {"research_identity", "objects", "blobs", "runs", "jobs", "attempts", "audit"}
        if tables and ("research_identity" not in tables or tables - allowed):
            self.db.close()
            raise ValueError("Refusing non-research database (including M1)")
        if tables and [row[0] for row in self.db.execute("SELECT version FROM research_identity")] != ["m2-offline-v1"]:
            self.db.close()
            raise ValueError("Unsupported research database version")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS research_identity(version TEXT PRIMARY KEY);
        INSERT OR IGNORE INTO research_identity VALUES('m2-offline-v1');
        CREATE TABLE IF NOT EXISTS objects(id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS blobs(id TEXT PRIMARY KEY, body BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, hash TEXT NOT NULL, body TEXT NOT NULL, last_at TEXT NOT NULL, closed INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS jobs(run TEXT NOT NULL, seat INTEGER NOT NULL, state TEXT NOT NULL, request TEXT, seal TEXT, PRIMARY KEY(run,seat));
        CREATE TABLE IF NOT EXISTS attempts(run TEXT NOT NULL, seat INTEGER NOT NULL, request_hash TEXT NOT NULL, reserved INTEGER NOT NULL, PRIMARY KEY(run,seat));
        CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY, run TEXT NOT NULL, body TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS no_object_update BEFORE UPDATE ON objects BEGIN SELECT RAISE(ABORT,'immutable object'); END;
        CREATE TRIGGER IF NOT EXISTS no_object_delete BEFORE DELETE ON objects BEGIN SELECT RAISE(ABORT,'immutable object'); END;
        CREATE TRIGGER IF NOT EXISTS no_blob_update BEFORE UPDATE ON blobs BEGIN SELECT RAISE(ABORT,'immutable blob'); END;
        CREATE TRIGGER IF NOT EXISTS no_blob_delete BEFORE DELETE ON blobs BEGIN SELECT RAISE(ABORT,'immutable blob'); END;
        CREATE TRIGGER IF NOT EXISTS no_seal_update BEFORE UPDATE ON jobs WHEN OLD.seal IS NOT NULL BEGIN SELECT RAISE(ABORT,'sealed job'); END;
        CREATE TRIGGER IF NOT EXISTS no_seal_delete BEFORE DELETE ON jobs WHEN OLD.seal IS NOT NULL BEGIN SELECT RAISE(ABORT,'sealed job'); END;
        CREATE TRIGGER IF NOT EXISTS no_run_rebind BEFORE UPDATE OF hash,body ON runs BEGIN SELECT RAISE(ABORT,'frozen run'); END;
        CREATE TRIGGER IF NOT EXISTS no_run_identity_change BEFORE UPDATE OF id ON runs BEGIN SELECT RAISE(ABORT,'frozen run'); END;
        CREATE TRIGGER IF NOT EXISTS no_run_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'frozen run'); END;
        CREATE TRIGGER IF NOT EXISTS no_run_reopen BEFORE UPDATE OF closed ON runs WHEN NEW.closed NOT IN (0,1) OR (OLD.closed=1 AND NEW.closed != 1) BEGIN SELECT RAISE(ABORT,'closed run'); END;
        CREATE TRIGGER IF NOT EXISTS no_attempt_update BEFORE UPDATE ON attempts BEGIN SELECT RAISE(ABORT,'immutable attempt'); END;
        CREATE TRIGGER IF NOT EXISTS no_attempt_delete BEFORE DELETE ON attempts BEGIN SELECT RAISE(ABORT,'immutable attempt'); END;
        CREATE TRIGGER IF NOT EXISTS no_audit_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'append-only audit'); END;
        CREATE TRIGGER IF NOT EXISTS no_audit_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'append-only audit'); END;
        """)

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def put(self, kind, value):
        if kind == "artifact":
            raise ValueError("Use artifact() to register verified artifact bytes")
        return self._put(kind, value)

    def _put(self, kind, value):
        key, body = digest(value), canonical(value)
        self.db.execute("INSERT OR IGNORE INTO objects VALUES(?,?,?)", (key, kind, body))
        if self.db.execute("SELECT kind FROM objects WHERE id=?", (key,)).fetchone()[0] != kind:
            raise ValueError("Object kind conflict")
        return key

    def artifact(self, artifact, raw):
        from .evidence import ingest
        if digest(raw) != artifact["raw_hash"]:
            raise ValueError("Raw hash mismatch")
        if canonical(ingest(raw, artifact["metadata"])) != canonical(artifact):
            raise ValueError("Artifact manifest/span/family mismatch")
        with self.transaction():
            self.db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)", (digest(raw), raw))
            return self._put("artifact", artifact)

    def verified_artifact(self, key):
        """Revalidate durable bytes/manifest at freeze, including legacy records."""
        from .evidence import ingest
        artifact = self.object(key, kind="artifact")
        row = self.db.execute("SELECT body FROM blobs WHERE id=?", (artifact["raw_hash"],)).fetchone()
        if not row or digest(row[0]) != artifact["raw_hash"]:
            raise ValueError("Artifact blob missing/hash mismatch")
        if canonical(ingest(row[0], artifact["metadata"])) != canonical(artifact):
            raise ValueError("Artifact manifest/span/family mismatch")
        return artifact

    def audit(self, run, value):
        self.db.execute("INSERT INTO audit(run,body) VALUES(?,?)", (run, canonical(value)))

    def object(self, key, kind=None):
        row = self.db.execute("SELECT body,kind FROM objects WHERE id=?", (key,)).fetchone()
        if not row or digest(json.loads(row[0])) != key:
            raise ValueError("Object missing/hash mismatch")
        if kind is not None and row[1] != kind:
            raise ValueError("Object kind mismatch")
        return json.loads(row[0])

    def close(self):
        self.db.close()
