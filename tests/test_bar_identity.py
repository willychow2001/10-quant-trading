"""Durable observation identity: an OHLC bar cannot be replayed as a later bar."""
from datetime import timedelta, timezone
import sqlite3

import pytest

from tenseat.cli import Clock
from tenseat.engine import Engine
from tenseat.fixtures import fake_bar, fake_event, fake_votes
from tenseat.models import canonical, utc_instant
from tenseat.store import Store


def changed(model, **updates):
    return type(model).model_validate({**model.model_dump(), **updates})


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("payload", ["identical", "changed", "utc_offset"])
def test_new_id_cannot_turn_same_instant_ambiguous_entry_into_target(tmp_path, restart, payload):
    path = str(tmp_path / "identity.db")
    clock, store = Clock(fake_event().cutoff), Store(path)
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    bar = fake_bar("touch", open="105", high="112", low="99", close="106")
    clock.at = bar.at
    engine.process_bar(bar)
    before = engine.report()
    assert len(before["fills"]) == len(before["positions"]) == 1
    assert before["events"][0]["reasons"] == ["ENTRY_BAR_TARGET_ORDER_UNKNOWN"]
    if restart:
        store.close()
        store = Store(path)
        engine = Engine(store, clock)
    alias = changed(bar, id="same-instant-new-id")
    if payload == "changed":
        alias = changed(alias, high="113", close="107")
    elif payload == "utc_offset":
        alias = changed(alias, at=bar.at.astimezone(timezone.utc))
    changes = store.db.total_changes
    with pytest.raises(ValueError, match="symbol/instant"):
        engine.process_bar(alias)
    assert engine.report() == before
    assert store.db.total_changes == changes
    assert store.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 1
    assert store.db.execute("SELECT COUNT(*) FROM bar_instants").fetchone()[0] == 1
    # Exact same-ID retries remain no-ops, including after SQLite close/reopen.
    engine.process_bar(bar)
    assert engine.report() == before
    # A genuinely later instant is eligible for the target and retains audit history.
    clock.at += timedelta(minutes=1)
    engine.process_bar(changed(bar, id="later", at=clock.at))
    after = engine.report()
    assert len(after["fills"]) == 2 and after["positions"] == []
    assert after["fills"][-1]["price_cents"] == 10989
    assert after["events"][0]["reasons"] == ["ENTRY_BAR_TARGET_ORDER_UNKNOWN", "TARGET"]
    store.close()


def test_alias_conflict_rejects_whole_batch_before_other_symbol_mutation():
    clock, store = Clock(fake_bar().at), Store()
    engine = Engine(store, clock)
    bar = fake_bar("original")
    engine.process_bar(bar)
    before = engine.report()
    with pytest.raises(ValueError, match="symbol/instant"):
        engine.process_bars([changed(bar, id="other", symbol="OTHER"), changed(bar, id="alias")])
    assert engine.report() == before
    assert store.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 1
    store.close()


@pytest.mark.parametrize("stage", ["after_fill", "before_commit"])
def test_failed_fill_rolls_back_observation_identity_and_allows_retry(stage):
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    def crash(at):
        if at == stage:
            raise RuntimeError("identity rollback")
    engine.failpoint = crash
    with pytest.raises(RuntimeError, match="identity rollback"):
        engine.process_bar(fake_bar())
    assert store.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM bar_instants").fetchone()[0] == 0
    engine.failpoint = lambda _: None
    engine.process_bar(fake_bar())
    assert len(engine.report()["fills"]) == 1
    assert store.db.execute("SELECT COUNT(*) FROM bar_instants").fetchone()[0] == 1
    store.close()


def legacy_bars(path, bars):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE bars(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
    db.executemany("INSERT INTO bars VALUES(?,?)", [(b.id, canonical(b)) for b in bars])
    db.commit()
    db.close()


def test_legacy_history_backfill_prevents_new_id_after_restart(tmp_path):
    path = str(tmp_path / "legacy.db")
    bar = fake_bar("legacy")
    legacy_bars(path, [bar])
    store = Store(path)
    assert tuple(store.db.execute("SELECT * FROM bar_instants").fetchone()) == (bar.symbol, utc_instant(bar.at), bar.id)
    clock = Clock(bar.at)
    engine = Engine(store, clock)
    before = engine.report()
    engine.process_bar(bar)
    with pytest.raises(ValueError, match="symbol/instant"):
        engine.process_bar(changed(bar, id="alias"))
    assert engine.report() == before
    store.close()


def test_conflicting_legacy_history_fails_closed_without_choosing_or_rewriting(tmp_path):
    path = str(tmp_path / "legacy-conflict.db")
    bar = fake_bar("first")
    alias = changed(bar, id="second", at=bar.at.astimezone(timezone.utc))
    legacy_bars(path, [bar, alias])
    with pytest.raises(ValueError, match="conflicting symbol/instant"):
        Store(path)
    db = sqlite3.connect(path)
    assert db.execute("SELECT id,body FROM bars ORDER BY id").fetchall() == [(bar.id, canonical(bar)), (alias.id, canonical(alias))]
    # All backfill records rolled back, not just the conflicting row.
    assert db.execute("SELECT COUNT(*) FROM bar_instants").fetchone()[0] == 0
    db.close()


def test_database_constraint_enforces_symbol_instant_uniqueness():
    clock, store = Clock(fake_bar().at), Store()
    engine = Engine(store, clock)
    bar = fake_bar("first")
    engine.process_bar(bar)
    alias = changed(bar, id="second")
    with pytest.raises(sqlite3.IntegrityError):
        with store.atomic():
            store.db.execute("INSERT INTO bars VALUES(?,?)", (alias.id, canonical(alias)))
            store.db.execute("INSERT INTO bar_instants VALUES(?,?,?)", (bar.symbol, utc_instant(bar.at), alias.id))
    assert store.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 1
    store.close()
