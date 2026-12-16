"""Regression evidence for the independent GPT and Gemini Neon reviews."""
from datetime import datetime, timedelta
import json

import pytest
from pydantic import ValidationError

from tenseat.cli import Clock, replay
from tenseat.engine import Engine
from tenseat.fixtures import fake_bar, fake_event, fake_replay, fake_votes
from tenseat.models import Config, D, HK, Vote, canonical
from tenseat.store import Store


def changed(model, **updates):
    return type(model).model_validate({**model.model_dump(), **updates})


def deposit_record(at, amount="50000", id_="flow-001"):
    return {"kind": "deposit", "id": id_, "at": at.isoformat(), "amount": amount}


@pytest.mark.parametrize("placement", ["only", "middle", "trailing"])
def test_deposit_replay_is_idempotent_after_persisted_restart(tmp_path, placement):
    data = fake_replay()
    if placement == "only":
        data = {"records": [deposit_record(fake_event().cutoff)]}
    elif placement == "middle":
        data["records"].insert(2, deposit_record(fake_bar().at + timedelta(minutes=15)))
    else:
        data["records"].append(deposit_record(fake_bar().at + timedelta(minutes=30)))
    path = str(tmp_path / "flows.db")
    clock, store = Clock(fake_event().cutoff), Store(path)
    first = replay(Engine(store, clock), clock, data)
    store.close()
    clock, store = Clock(fake_event().cutoff), Store(path)
    second = replay(Engine(store, clock), clock, data)
    assert first == second
    assert store.db.execute("SELECT COUNT(*) FROM ledger WHERE kind='DEPOSIT'").fetchone()[0] == 1
    store.close()


def test_final_deposit_suffix_retry_and_changed_content_are_safe(tmp_path):
    path = str(tmp_path / "suffix.db")
    clock, store = Clock(fake_event().cutoff), Store(path)
    engine = Engine(store, clock)
    data = {"records": [deposit_record(clock.at)]}
    first = replay(engine, clock, data)
    store.close()
    store = Store(path)
    engine = Engine(store, clock)
    assert replay(engine, clock, data) == first
    with pytest.raises(ValueError, match="changed data"):
        engine.deposit(D("60000"), deposit_id="flow-001")
    assert engine.report() == first
    assert engine.deposit(D("50000"), deposit_id="different-flow")
    assert engine.report()["cash"] == "200000"
    store.close()


def test_deposit_identity_and_journal_rollback_together():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    before = engine.report()
    def crash(stage):
        if stage == "after_deposit":
            raise RuntimeError("deposit crash")
    engine.failpoint = crash
    with pytest.raises(RuntimeError, match="deposit crash"):
        engine.deposit(D("50000"), deposit_id="flow")
    assert engine.report() == before
    assert store.db.execute("SELECT COUNT(*) FROM deposits").fetchone()[0] == 0
    engine.failpoint = lambda _: None
    assert engine.deposit(D("50000"), deposit_id="flow")
    assert engine.reconcile() == []
    store.close()


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity", "not-a-decimal", "-10", "0", "0.004", "1e30", 1.2, True])
def test_malformed_late_deposit_fails_complete_stream_preflight(amount):
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    before = engine.report()
    data = fake_replay()
    data["records"].append(deposit_record(fake_bar().at + timedelta(minutes=30), amount=amount))
    with pytest.raises((ValidationError, ValueError)):
        replay(engine, clock, data)
    assert engine.report() == before
    assert store.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    store.close()


def test_conflicting_deposit_ids_and_missing_id_fail_preflight():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    first = deposit_record(clock.at)
    for records in ([first, {**first, "amount": "60000"}], [{k: v for k, v in first.items() if k != "id"}]):
        with pytest.raises(ValidationError):
            replay(engine, clock, {"records": records})
    assert engine.report()["cash"] == "100000"
    store.close()


def test_duplicate_seats_fail_before_any_stream_or_run_mutation():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    data = fake_replay()
    duplicate = dict(data["records"][0])
    duplicate["at"] = data["records"][-1]["bar"]["at"]
    duplicate["event"] = changed(fake_event(), id="invalid-later-event").model_dump(mode="json")
    duplicate["votes"] = [*duplicate["votes"][:-1], duplicate["votes"][0]]
    data["records"].append(duplicate)
    with pytest.raises(ValidationError, match="Duplicate seat"):
        replay(engine, clock, data)
    with pytest.raises(ValueError, match="Duplicate seat"):
        engine.run_once(fake_event(), [fake_votes()[0], fake_votes()[0]])
    assert engine.report()["events"] == []
    store.close()


def test_split_simultaneous_bar_batch_fails_preflight():
    clock, store = Clock(fake_bar().at), Store()
    engine = Engine(store, clock)
    data = {"records": [
        {"kind": "bar", "bar": fake_bar("first").model_dump(mode="json")},
        deposit_record(clock.at),
        {"kind": "bar", "bar": changed(fake_bar("second"), symbol="OTHER").model_dump(mode="json")},
    ]}
    with pytest.raises(ValidationError, match="contiguous"):
        replay(engine, clock, data)
    assert engine.report()["cash"] == "100000"
    assert store.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 0
    store.close()


def test_refused_replay_deposit_is_an_explicit_error():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    clock.at += timedelta(hours=2)
    with pytest.raises(ValueError, match="Deposit refused"):
        replay(engine, clock, {"records": [deposit_record(clock.at)]})
    assert store.db.execute("SELECT COUNT(*) FROM deposits").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM ledger WHERE kind='DEPOSIT'").fetchone()[0] == 0
    store.close()


@pytest.mark.parametrize("corrupt", ["symbol", "stop", "config", "opened_at", "invalid_plan", "snapshot"])
def test_instrument_and_frozen_plan_corruption_halts_before_exit(corrupt):
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    if corrupt == "symbol":
        store.db.execute("UPDATE positions SET symbol='WRONG'")
    elif corrupt == "opened_at":
        store.db.execute("UPDATE positions SET opened_at='2026-01-05T09:00:00+08:00'")
    elif corrupt == "invalid_plan":
        store.db.execute("UPDATE positions SET plan='{}'")
    elif corrupt == "snapshot":
        store.db.execute("UPDATE runs SET snapshot='wrong'")
    else:
        plan = json.loads(store.db.execute("SELECT plan FROM positions").fetchone()[0])
        if corrupt == "stop":
            plan["event"]["stop"] = "1"
        else:
            plan["config"]["fee"] = "0"
        store.db.execute("UPDATE positions SET plan=?", (canonical(plan),))
    clock.at += timedelta(minutes=5)
    engine.process_bar(fake_bar("gap", at=clock.at, open="94", high="96", low="92", close="93"))
    result = engine.report()
    assert not result["accounting_trusted"]
    assert "LEDGER_MISMATCH" in result["persisted_halt_reasons"]
    assert len(result["fills"]) == len(result["positions"]) == 1
    store.close()


def test_report_is_read_only_and_later_observation_cannot_poison_resume(tmp_path):
    path = str(tmp_path / "report.db")
    clock, store = Clock(fake_event().cutoff), Store(path)
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    before = engine._state()
    changes = store.db.total_changes
    clock.at += timedelta(hours=2)
    report = engine.report()
    assert report["valuation"] == "STALE" and report["observation_reasons"] == ["STALE_PRICE"]
    assert report["persisted_halt_reasons"] == []
    assert store.db.total_changes == changes and engine._state() == before
    store.close()
    clock, store = Clock(fake_bar().at + timedelta(minutes=10)), Store(path)
    engine = Engine(store, clock)
    assert engine.report()["halt_reasons"] == []
    engine.process_bar(fake_bar("resume", at=clock.at))
    assert engine.report()["halt_reasons"] == []
    store.close()


def test_report_has_one_consistent_sqlite_snapshot_during_concurrent_deposit(tmp_path, monkeypatch):
    path = str(tmp_path / "consistent.db")
    clock, store = Clock(fake_event().cutoff), Store(path)
    store.db.execute("PRAGMA journal_mode=WAL")
    reader = Engine(store, clock)
    other = Store(path)
    writer = Engine(other, clock)
    reconcile = reader.reconcile
    def concurrent_write():
        assert writer.deposit(D("100"), deposit_id="concurrent")
        return reconcile()
    monkeypatch.setattr(reader, "reconcile", concurrent_write)
    report = reader.report()
    assert report["cash"] == "100000" and report["accounting_trusted"]
    monkeypatch.setattr(reader, "reconcile", reconcile)
    assert reader.report()["cash"] == "100100"
    store.close()
    other.close()


def test_zero_units_corruption_returns_untrusted_report():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    state = engine._state()
    state["units"] = "0"
    engine._save(state)
    report = engine.report()
    assert not report["accounting_trusted"] and report["unit_nav"] is None
    store.close()


@pytest.mark.parametrize("batched", [True, False])
def test_overnight_simultaneous_symbols_do_not_permanently_self_halt(batched):
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    for symbol in ("AAA", "BBB"):
        engine.run_once(fake_event(symbol, symbol=symbol), fake_votes())
    for day in (0, 1):
        clock.at = fake_bar().at + timedelta(days=day)
        bars = [changed(fake_bar(f"{symbol}-{day}", at=clock.at), symbol=symbol) for symbol in ("AAA", "BBB")]
        if batched or day == 0:
            engine.process_bars(bars)
        else:
            for bar in bars:
                engine.process_bar(bar)
    result = engine.report()
    assert result["halt_reasons"] == [] and len(result["positions"]) == 2
    store.close()


def test_overnight_event_approval_does_not_permanently_halt_old_marks():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    event = fake_event("next-day", symbol="OTHER", day=fake_event().trading_day + timedelta(days=1))
    clock.at = event.cutoff
    assert engine.run_once(event, fake_votes())["status"] == "APPROVED"
    assert engine._state()["halt"] == []
    assert "STALE_PRICE" in engine.report()["observation_reasons"]
    store.close()


def test_new_buy_waits_for_fresh_held_symbol_then_fills_in_atomic_batch():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    event = fake_event("next-day", symbol="OTHER", day=fake_event().trading_day + timedelta(days=1))
    clock.at = event.cutoff
    engine.run_once(event, fake_votes())
    clock.at = fake_bar().at + timedelta(days=1)
    other_bar = changed(fake_bar("other", at=clock.at), symbol="OTHER")
    engine.process_bar(other_bar)
    assert len(engine.report()["fills"]) == 1
    assert next(r for r in engine.report()["events"] if r["event_id"] == event.id)["status"] == "APPROVED"
    clock.at += timedelta(minutes=5)
    engine.process_bars([fake_bar("held-fresh", at=clock.at), changed(other_bar, id="other-fresh", at=clock.at)])
    assert len(engine.report()["fills"]) == 2 and engine.report()["halt_reasons"] == []
    store.close()


def test_replay_groups_simultaneous_symbols_before_new_day_entry():
    day1 = fake_event()
    day2 = fake_event("new-day", symbol="OTHER", day=day1.trading_day + timedelta(days=1))
    clock, store = Clock(day1.cutoff), Store()
    engine = Engine(store, clock)
    data = {"records": [
        {"kind": "event", "at": day1.cutoff.isoformat(), "event": day1.model_dump(mode="json"),
         "votes": [v.model_dump(mode="json") for v in fake_votes()]},
        {"kind": "bar", "bar": fake_bar("first").model_dump(mode="json")},
        {"kind": "event", "at": day2.cutoff.isoformat(), "event": day2.model_dump(mode="json"),
         "votes": [v.model_dump(mode="json") for v in fake_votes()]},
        {"kind": "bar", "bar": changed(fake_bar("new-day-other", at=fake_bar().at + timedelta(days=1)), symbol="OTHER").model_dump(mode="json")},
        {"kind": "bar", "bar": fake_bar("new-day-held", at=fake_bar().at + timedelta(days=1)).model_dump(mode="json")},
    ]}
    report = replay(engine, clock, data)
    assert len(report["fills"]) == len(report["positions"]) == 2
    assert report["halt_reasons"] == []
    store.close()


def test_multi_symbol_batch_failure_rolls_back_all_positions_and_bar_ids():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    for symbol in ("AAA", "BBB"):
        engine.run_once(fake_event(symbol, symbol=symbol), fake_votes())
    clock.at = fake_bar().at
    bars = [changed(fake_bar(symbol, at=clock.at), symbol=symbol) for symbol in ("AAA", "BBB")]
    def crash(stage):
        if stage == "before_commit":
            raise RuntimeError("batch crash")
    engine.failpoint = crash
    with pytest.raises(RuntimeError, match="batch crash"):
        engine.process_bars(bars)
    assert engine.report()["fills"] == engine.report()["positions"] == []
    assert store.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 0
    engine.failpoint = lambda _: None
    engine.process_bars(list(reversed(bars)))
    assert len(engine.report()["positions"]) == 2
    store.close()


def test_pending_snapshot_corruption_cannot_enter():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    store.db.execute("UPDATE runs SET snapshot='changed'")
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    report = engine.report()
    assert report["fills"] == [] and not report["accounting_trusted"]
    assert report["persisted_halt_reasons"] == ["LEDGER_MISMATCH"]
    store.close()


def test_deposit_identity_corruption_is_reconciled():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    assert engine.deposit(D("50000"), deposit_id="deposit")
    store.db.execute("UPDATE deposits SET body=?", (canonical({"at": clock.at.isoformat(), "amount_cents": 1}),))
    assert "deposit identity does not match ledger" in engine.reconcile()
    store.close()


def hybrid_scenario(hold_id, target_id, symbols=("FAKE", "FAKE")):
    clock, store = Clock(fake_event().cutoff), Store()
    config = Config(risk_fraction="0.05", position_fraction="1", max_drawdown="0.01", fee="0", sell_slippage="0")
    engine = Engine(store, clock, config)
    for id_, symbol, target in ((hold_id, symbols[0], None), (target_id, symbols[1], "104")):
        engine.run_once(changed(fake_event(id_, symbol=symbol), stop="90", target=target), fake_votes())
    clock.at = fake_bar().at
    engine.process_bars([changed(fake_bar(f"entry-{symbol}", at=clock.at, open="100", high="100", low="100", close="100"), symbol=symbol)
                         for symbol in sorted(set(symbols))])
    assert sum(p["shares"] for p in engine.report()["positions"]) == 1000
    clock.at += timedelta(minutes=5)
    engine.process_bars([changed(fake_bar(f"move-{symbol}", at=clock.at, open="100", high="104", low="96", close="96"), symbol=symbol)
                         for symbol in sorted(set(symbols))])
    result = engine.report()
    store.close()
    return result


@pytest.mark.parametrize("symbols", [("FAKE", "FAKE"), ("AAA", "BBB")])
def test_multi_position_close_drawdown_is_order_independent(symbols):
    a = hybrid_scenario("ev-1", "ev-2", symbols)
    b = hybrid_scenario("ev-2", "ev-1", symbols)
    for report in (a, b):
        assert report["equity"] == "100000"
        assert report["drawdown"] == report["max_drawdown"] == "0"
        assert report["halt_reasons"] == []


def test_fee_reserve_allows_penny_gap_exit_without_stranding():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock, Config(initial_cash="101", risk_fraction="1", position_fraction="1"))
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar(high="100", close="99"))
    assert engine.report()["cash"] == "1"
    clock.at += timedelta(minutes=5)
    engine.process_bar(fake_bar("penny", at=clock.at, open="0.01", high="0.50", low="0.01", close="0.02"))
    report = engine.report()
    assert report["positions"] == [] and report["cash"] == "0"
    assert report["fills"][-1]["price_cents"] == 0 and report["fees"] == "2"
    assert report["accounting_trusted"]
    store.close()


def test_legacy_unreserved_exit_records_fee_liability_instead_of_raising():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock, Config(initial_cash="100", risk_fraction="1", position_fraction="1"))
    event = fake_event()
    engine.run_once(event, fake_votes())
    clock.at = fake_bar().at
    # Seed a valid, fully invested original-M1 ledger through the atomic fill primitive.
    with store.atomic():
        engine._advance(clock.at)
        engine._fill(event, engine.config, "BUY", 1, 9900, clock.at, "LEGACY_ENTRY")
        engine._decision(event.id, event.strategy_version, "ENTERED", [])
    clock.at += timedelta(minutes=5)
    engine.process_bar(fake_bar("low-gap", at=clock.at, open="0.50", high="1", low="0.25", close="0.50"))
    report = engine.report()
    assert report["cash"] == "-0.51" and report["positions"] == []
    assert report["accounting_trusted"] and "FEE_DEFICIT" in report["persisted_halt_reasons"]
    store.close()


def test_completed_bar_at_decision_instant_cannot_fill():
    clock, store = Clock(fake_event().cutoff + timedelta(minutes=30)), Store()
    engine = Engine(store, clock)
    decision = engine.run_once(fake_event(), fake_votes())
    assert decision["decided_at"] == clock.at.isoformat()
    with pytest.raises(ValueError, match="decision time"):
        engine.process_bar(fake_bar(at=clock.at))
    assert engine.report()["fills"] == []
    clock.at += timedelta(minutes=1)
    engine.process_bar(fake_bar(at=clock.at))
    assert len(engine.report()["fills"]) == 1
    store.close()


def test_entry_ambiguity_survives_later_target_exit():
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar(open="105", high="112", low="99", close="106"))
    clock.at += timedelta(minutes=5)
    engine.process_bar(fake_bar("exit", at=clock.at, open="108", high="112", low="107", close="111"))
    assert engine.report()["events"][0]["reasons"] == ["ENTRY_BAR_TARGET_ORDER_UNKNOWN", "TARGET"]
    store.close()


@pytest.mark.parametrize("gap", [False, True])
def test_account_drawdown_limit_does_not_change_with_live_config(gap):
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock, Config(max_drawdown="0.005"))
    engine.run_once(fake_event(), fake_votes())
    clock.at = fake_bar().at
    engine.process_bar(fake_bar())
    engine.config = changed(engine.config, max_drawdown="0.50", version="later")
    clock.at += timedelta(minutes=5)
    engine.process_bar(fake_bar("loss", at=clock.at, open="94" if gap else "100", high="101", low="94", close="96"))
    assert "DRAWDOWN" in engine.report()["persisted_halt_reasons"]
    store.close()


def test_boolean_seat_is_not_a_vote_id():
    with pytest.raises(ValidationError):
        Vote(seat=True, choice="BUY")
    clock, store = Clock(fake_event().cutoff), Store()
    engine = Engine(store, clock)
    event = fake_event()
    snapshot = engine.begin_event(event)["snapshot"]
    with pytest.raises(ValueError, match="seat"):
        engine.commit_vote(event.id, event.strategy_version, snapshot, True, "f" * 64)
    store.close()
