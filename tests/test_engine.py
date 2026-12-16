from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest
from pydantic import ValidationError

from tenseat.cli import Clock, Replay, main, replay
from tenseat.engine import Engine
from tenseat.fixtures import fake_bar, fake_event, fake_replay, fake_votes
from tenseat.models import Bar, Choice, Config, D, Event, Evidence, HK, Vote, commitment
from tenseat.store import Store


def changed(model, **updates):
    return type(model).model_validate({**model.model_dump(), **updates})


@pytest.fixture
def desk():
    store = Store()
    clock = Clock(fake_event().cutoff)
    engine = Engine(store, clock)
    yield engine, clock
    store.close()


def apply_bar(engine, clock, bar=None):
    bar = bar or fake_bar()
    clock.at = bar.at
    engine.process_bar(bar)
    return engine.report()


@pytest.mark.parametrize("buys,status", [(0, "REJECTED"), (7, "REJECTED"), (8, "APPROVED"), (10, "APPROVED")])
def test_vote_threshold_and_fixed_denominator(desk, buys, status):
    engine, _ = desk
    result = engine.run_once(fake_event(), fake_votes(buys))
    assert result["status"] == status
    assert result["buy_count"] == buys and result["denominator"] == 10


def test_skeptic_is_one_ordinary_vote(desk):
    engine, _ = desk
    votes = fake_votes(8)
    votes[9] = Vote(seat=10, choice=Choice.NO_BUY, reason="skeptic")
    assert engine.run_once(fake_event(), votes)["status"] == "APPROVED"


@pytest.mark.parametrize("case,reason", [("veto", "RISK_VETO"), ("missing", "MISSING_VOTE"),
                                         ("timeout", "TIMEOUT"), ("unverified", "CRITICAL_DATA_UNVERIFIED"),
                                         ("no_evidence", "CRITICAL_DATA_UNVERIFIED"), ("support", "MISSING_VERIFIED_SUPPORT")])
def test_review_overrides_ten_buy_votes(desk, case, reason):
    engine, _ = desk
    event, votes = fake_event(), fake_votes(10)
    if case == "veto":
        event = changed(event, risk_veto=True)
    elif case == "missing":
        votes = votes[:-1]
    elif case == "timeout":
        votes[9] = changed(votes[9], timeout=True)
    elif case == "unverified":
        event = changed(event, evidence=(changed(event.evidence[0], verified=False), *event.evidence[1:]))
    elif case == "no_evidence":
        event = changed(event, evidence=())
    else:
        votes[0] = changed(votes[0], evidence_ids=("unknown",))
    result = engine.run_once(event, votes)
    assert result["status"] == "REVIEW" and reason in result["reasons"]


def test_missing_seat_overrides_seven_vote_rejection(desk):
    engine, _ = desk
    result = engine.run_once(fake_event(), fake_votes(7)[:-1])
    assert result["status"] == "REVIEW" and "MISSING_VOTE" in result["reasons"]


@pytest.mark.parametrize("independent,expected", [(False, "REVIEW"), (True, "APPROVED")])
def test_duplicate_evidence_needs_independent_extra_support(desk, independent, expected):
    engine, _ = desk
    event, votes = fake_event(), fake_votes()
    shared = Evidence(id="shared", published_at=event.quote_at, independent=False)
    event = changed(event, evidence=tuple(changed(e, independent=independent) for e in event.evidence) + (shared,))
    for i in range(8):
        votes[i] = changed(votes[i], evidence_ids=("shared", f"fake-source-{i+1}"))
    result = engine.run_once(event, votes)
    assert result["status"] == expected


def test_identical_buy_support_is_review(desk):
    engine, _ = desk
    votes = fake_votes()
    votes[1] = changed(votes[1], evidence_ids=votes[0].evidence_ids)
    result = engine.run_once(fake_event(), votes)
    assert "DUPLICATE_EVIDENCE" in result["reasons"]


def test_semantic_equivalence_is_not_inferred(desk):
    engine, _ = desk
    votes = [changed(v, reason="identical narrative") for v in fake_votes()]
    assert engine.run_once(fake_event(), votes)["status"] == "APPROVED"


@pytest.mark.parametrize("source", ["evidence", "quote"])
def test_future_published_data_rejected_at_hk_cutoff(desk, source):
    engine, _ = desk
    event = fake_event()
    future = event.cutoff + timedelta(seconds=1)
    event = (changed(event, evidence=(changed(event.evidence[0], published_at=future), *event.evidence[1:]))
             if source == "evidence" else changed(event, quote_at=future))
    result = engine.run_once(event, fake_votes())
    assert "LOOKAHEAD" in result["reasons"] and result["status"] == "REVIEW"


def test_cutoff_and_clock_are_explicit_and_immutable(desk):
    engine, clock = desk
    event = fake_event()
    assert event.cutoff.isoformat() == "2026-01-05T05:30:00+08:00"
    with pytest.raises(ValidationError):
        event.limit = D(1)
    clock.at = event.cutoff - timedelta(seconds=1)
    assert "CUTOFF_NOT_REACHED" in engine.run_once(event, fake_votes())["reasons"]


def test_commit_before_reveal_and_invalid_reveal(desk):
    engine, _ = desk
    event, votes = fake_event(), fake_votes()
    snap = engine.begin_event(event)["snapshot"]
    engine.commit_vote(event.id, event.strategy_version, snap, 1, commitment(votes[0], "a"))
    with pytest.raises(ValueError, match="ten commitments"):
        engine.reveal_vote(event.id, event.strategy_version, snap, votes[0], "a")
    for vote in votes[1:]:
        engine.commit_vote(event.id, event.strategy_version, snap, vote.seat, commitment(vote, "a"))
    with pytest.raises(ValueError, match="commitment"):
        engine.reveal_vote(event.id, event.strategy_version, snap, votes[0], "wrong")
    with pytest.raises(ValueError, match="immutable"):
        engine.commit_vote(event.id, event.strategy_version, snap, 1, "f" * 64)
    with pytest.raises(ValueError, match="snapshot"):
        engine.reveal_vote(event.id, event.strategy_version, "bad", votes[0], "a")


def test_restart_resumes_only_unfinished_seats_without_mixing_snapshots(tmp_path):
    path = str(tmp_path / "paper.db")
    clock, event, votes = Clock(fake_event().cutoff), fake_event(), fake_votes()
    store = Store(path)
    engine = Engine(store, clock)
    snapshot = engine.begin_event(event)["snapshot"]
    for vote in votes:
        engine.commit_vote(event.id, event.strategy_version, snapshot, vote.seat, commitment(vote, f"fake-nonce-{vote.seat}"))
    for vote in votes[:4]:
        engine.reveal_vote(event.id, event.strategy_version, snapshot, vote, f"fake-nonce-{vote.seat}")
    stored_votes = list(store.db.execute("SELECT vote FROM seats ORDER BY seat"))[:4]
    store.close()
    resumed_store = Store(path)
    resumed = Engine(resumed_store, clock)
    assert resumed.unfinished_seats(event.id, event.strategy_version) == list(range(5, 11))
    conflict = resumed.begin_event(changed(event, limit="101"))
    assert conflict["reasons"] == ["SNAPSHOT_CONFLICT"]
    assert resumed.run_once(event, votes)["status"] == "APPROVED"
    assert [r[0] for r in resumed_store.db.execute("SELECT vote FROM seats ORDER BY seat")][:4] == [r[0] for r in stored_votes]
    assert resumed.unfinished_seats(event.id, event.strategy_version) == []
    resumed_store.close()


@pytest.mark.parametrize("open_,low,expected", [("99", "98", 9900), ("105", "99", 10000), ("100", "100", 10000)])
def test_limit_open_improvement_and_touch_never_fill_higher(desk, open_, low, expected):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    bar = fake_bar(open=open_, high="106", low=low, close="102")
    result = apply_bar(engine, clock, bar)
    assert result["fills"][0]["price_cents"] == expected
    assert len(result["positions"]) == 1


def test_no_touch_and_day_order_expires(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    result = apply_bar(engine, clock, fake_bar(open="105", high="106", low="101", close="102"))
    assert result["fills"] == []
    engine.expire_day(fake_event().trading_day)
    assert engine.report()["events"][0]["status"] == "EXPIRED"


def test_next_day_cannot_fill_day_order(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    result = apply_bar(engine, clock, fake_bar(at=fake_bar().at + timedelta(days=1)))
    assert result["fills"] == [] and result["events"][0]["status"] == "EXPIRED"


def test_entry_gap_through_stop_rejected(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    result = apply_bar(engine, clock, fake_bar(open="94", high="100", low="93", close="98"))
    assert result["fills"] == [] and "ENTRY_AT_OR_BELOW_STOP" in result["events"][0]["reasons"]


@pytest.mark.parametrize("cash,expected", [("101", 1), ("100", 0), ("99", 0)])
def test_cash_sizing_includes_fee_and_never_zero_share_fill(cash, expected):
    clock = Clock(fake_event().cutoff)
    store = Store()
    engine = Engine(store, clock, Config(initial_cash=cash, risk_fraction="1", position_fraction="1"))
    engine.run_once(fake_event(), fake_votes())
    result = apply_bar(engine, clock, fake_bar(high="100", close="99"))
    assert (result["fills"][0]["shares"] if result["fills"] else 0) == expected
    assert D(result["cash"]) >= 0
    if not expected:
        assert result["events"][0]["reasons"] == ["ZERO_SHARES"]
    store.close()


def test_risk_sizing_includes_exit_slippage_and_both_fees(desk):
    engine, clock = desk
    engine.run_once(changed(fake_event(), stop="1"), fake_votes())
    result = apply_bar(engine, clock, fake_bar(open="100", low="99", close="100"))
    fill = result["fills"][0]
    assert fill["shares"] == 10
    risk = fill["shares"] * (10000 - 99) + 200
    assert risk <= 100000 < (fill["shares"] + 1) * (10000 - 99) + 200


def test_concentration_limit_includes_entry_fee_and_existing_symbol_exposure(desk):
    engine, clock = desk
    event = changed(fake_event(), stop="99")
    engine.run_once(event, fake_votes())
    engine.run_once(changed(event, id="another-event"), fake_votes())
    result = apply_bar(engine, clock, fake_bar(open="100", low="99.50", close="100"))
    assert sum(p["shares"] for p in result["positions"]) == 99
    assert len(result["fills"]) == 1
    assert any(e["reasons"] == ["ZERO_SHARES"] for e in result["events"])


def test_new_entry_never_reuses_uncertain_same_bar_exit_cash_or_future_close(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    engine.run_once(changed(fake_event(), id="second", limit="90", stop="80"), fake_votes())
    apply_bar(engine, clock)
    result = apply_bar(engine, clock, fake_bar("intrabar", at=clock.at + timedelta(minutes=5),
                                             open="100", high="101", low="50", close="60"))
    assert len([f for f in result["fills"] if f["side"] == "BUY"]) == 1
    assert next(e for e in result["events"] if e["event_id"] == "second")["reasons"] == ["ZERO_SHARES"]
    assert result["positions"] == []


def test_pnl_fees_and_gap_slippage(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    first = apply_bar(engine, clock)
    assert first["cash"] == "90000" and first["unrealized_pnl"] == "302"
    result = apply_bar(engine, clock, fake_bar("gap", at=clock.at + timedelta(minutes=30),
                                             open="94", high="96", low="92", close="93"))
    assert result["fills"][1]["price_cents"] == 9390
    assert result["fills"][1]["reason"] == "GAP_STOP"
    assert result["cash"] == "99482.9" and result["realized_pnl"] == "-517.1"
    assert result["fees"] == "2" and result["positions"] == []
    assert result["reconciliation_errors"] == []


@pytest.mark.parametrize("entry", [True, False])
def test_same_bar_stop_target_stop_first(desk, entry):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    if not entry:
        apply_bar(engine, clock)
    bar = fake_bar("both", at=clock.at + timedelta(minutes=1), open="100", high="112", low="94", close="105")
    result = apply_bar(engine, clock, bar)
    assert result["fills"][-1]["side"] == "SELL"
    assert result["fills"][-1]["price_cents"] == 9490
    assert result["fills"][-1]["reason"] == ("ENTRY_BAR_AMBIGUITY_STOP_FIRST" if entry else "STOP_FIRST")


def test_touch_entry_target_ambiguity_is_reported_and_not_profitable_exit(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    result = apply_bar(engine, clock, fake_bar(open="105", high="112", low="99", close="106"))
    assert len(result["fills"]) == 1
    assert "ENTRY_BAR_TARGET_ORDER_UNKNOWN" in result["events"][0]["reasons"]


def test_target_exit_costs_and_max_holding_period(desk):
    engine, clock = desk
    event = changed(fake_event(), max_holding_days=1)
    engine.run_once(event, fake_votes())
    apply_bar(engine, clock)
    result = apply_bar(engine, clock, fake_bar("next-day", at=clock.at + timedelta(days=1),
                                             open="102", high="104", low="100", close="103"))
    assert result["fills"][-1]["reason"] == "MAX_HOLDING_DAYS"
    assert result["fills"][-1]["price_cents"] == 10289


def test_target_exit_on_later_bar(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    result = apply_bar(engine, clock, fake_bar("target", at=clock.at + timedelta(minutes=1),
                                             open="108", high="112", low="107", close="111"))
    assert result["fills"][-1]["reason"] == "TARGET"
    assert result["fills"][-1]["price_cents"] == 10989


@pytest.mark.parametrize("explicit", [True, False])
def test_stale_quote_halts_buys_and_never_fabricates_exit(desk, explicit):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    bar = fake_bar("stale", at=clock.at + timedelta(minutes=5), open="80", high="90", low="70", close="85", stale=explicit)
    clock.at = bar.at if explicit else bar.at + timedelta(hours=2)
    engine.process_bar(bar)
    result = engine.report()
    assert "STALE_PRICE" in result["halt_reasons"]
    assert len(result["positions"]) == 1 and len(result["fills"]) == 1
    assert result["positions"][0]["mark_cents"] == 10200


def test_stale_decision_quote_halts(desk):
    engine, clock = desk
    clock.at += timedelta(hours=2)
    assert "STALE_PRICE" in engine.run_once(fake_event(), fake_votes())["reasons"]


def test_drawdown_halt_and_deposit_cannot_erase_loss_or_unhalt():
    store, clock = Store(), Clock(fake_event().cutoff)
    engine = Engine(store, clock, Config(max_drawdown="0.005"))
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    before = apply_bar(engine, clock, fake_bar("loss", at=clock.at + timedelta(minutes=5),
                                              open="94", high="96", low="92", close="93"))
    assert "DRAWDOWN" in before["halt_reasons"]
    assert engine.deposit(D("100000"))
    after = engine.report()
    assert after["halt_reasons"] == before["halt_reasons"]
    assert D(after["drawdown"]) == pytest.approx(D(before["drawdown"]), abs=D("1e-25"))
    assert after["realized_pnl"] == before["realized_pnl"]
    assert D(after["unit_nav"]) == pytest.approx(D(before["unit_nav"]), abs=D("1e-25"))
    assert D(after["cash"]) == D(before["cash"]) + 100000
    store.close()


def test_deposit_before_loss_does_not_create_artificial_return(desk):
    engine, _ = desk
    before = engine.report()
    engine.deposit(D("50000"))
    after = engine.report()
    assert after["unit_nav"] == before["unit_nav"] == "1"
    assert after["drawdown"] == "0" and after["fees"] == "0"


def test_multiple_deposits_reconcile_issued_units(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    before = engine.report()
    for amount in ("1.01", "1000.57", "40000.09"):
        assert engine.deposit(D(amount))
        assert engine.reconcile() == []
    result = engine.report()
    assert D(result["unit_nav"]) == pytest.approx(D(before["unit_nav"]), abs=D("1e-25"))
    state = engine._state()
    state["units"] = str(D(state["units"]) + 1)
    engine._save(state)
    assert "units do not match cash flow journal" in engine.reconcile()
    assert "LEDGER_MISMATCH" in engine.report()["halt_reasons"]


def test_stale_halt_blocks_an_already_approved_buy_but_fresh_exit_allowed(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    second = changed(fake_event(), id="second", symbol="OTHER")
    engine.run_once(second, fake_votes())
    apply_bar(engine, clock)
    apply_bar(engine, clock, fake_bar("stale", at=clock.at + timedelta(minutes=1), stale=True))
    assert engine.deposit(D("1000")) is False
    result = apply_bar(engine, clock, changed(fake_bar("other", at=clock.at + timedelta(minutes=1)), symbol="OTHER"))
    assert next(e for e in result["events"] if e["event_id"] == "second")["status"] == "REVIEW"
    assert len(result["fills"]) == 1
    result = apply_bar(engine, clock, fake_bar("fresh-exit", at=clock.at + timedelta(minutes=1),
                                             open="94", high="96", low="92", close="93"))
    assert len(result["fills"]) == 2 and result["positions"] == []
    assert "STALE_PRICE" in result["halt_reasons"]


def test_drawdown_halt_blocks_pending_buys_after_loss():
    store, clock = Store(), Clock(fake_event().cutoff)
    engine = Engine(store, clock, Config(max_drawdown="0.005"))
    engine.run_once(fake_event(), fake_votes())
    engine.run_once(changed(fake_event(), id="next", symbol="OTHER"), fake_votes())
    apply_bar(engine, clock)
    apply_bar(engine, clock, fake_bar("loss", at=clock.at + timedelta(minutes=5),
                                     open="94", high="96", low="92", close="93"))
    result = apply_bar(engine, clock, changed(fake_bar("other", at=clock.at + timedelta(minutes=1)), symbol="OTHER"))
    assert next(e for e in result["events"] if e["event_id"] == "next")["reasons"] == ["DRAWDOWN"]
    assert len(result["fills"]) == 2
    store.close()


@pytest.mark.parametrize("corruption", ["cash", "position", "fill", "ledger"])
def test_reconciliation_halts_and_never_exits_corrupt_ledger(desk, corruption):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    if corruption == "cash":
        state = engine._state()
        state["cash"] += 1
        engine._save(state)
    elif corruption == "position":
        engine.db.execute("UPDATE positions SET shares=shares+1")
    elif corruption == "fill":
        engine.db.execute("UPDATE fills SET fee_cents=fee_cents+1")
    else:
        engine.db.execute("DELETE FROM ledger WHERE kind='BUY'")
    result = apply_bar(engine, clock, fake_bar("should-not-exit", at=clock.at + timedelta(minutes=5),
                                             open="80", high="90", low="70", close="85"))
    assert not result["accounting_trusted"] and result["reconciliation_errors"]
    assert "LEDGER_MISMATCH" in result["halt_reasons"]
    assert len(result["fills"]) == 1 and len(result["positions"]) == 1
    assert engine.deposit(D("100")) is False


@pytest.mark.parametrize("stage", ["after_fill", "after_ledger", "after_position", "before_commit"])
def test_sqlite_atomic_rollback_and_retry(desk, stage):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    before = engine.report()
    def crash(at):
        if at == stage:
            raise RuntimeError("injected crash")
    engine.failpoint = crash
    clock.at = fake_bar().at
    with pytest.raises(RuntimeError, match="injected crash"):
        engine.process_bar(fake_bar())
    after = engine.report()
    assert after["cash"] == before["cash"] and after["fills"] == after["positions"] == []
    assert engine.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 0
    assert engine.reconcile() == []
    engine.failpoint = lambda _: None
    result = apply_bar(engine, clock)
    assert len(result["fills"]) == 1 and len(result["positions"]) == 1


@pytest.mark.parametrize("stage", ["after_fill", "after_ledger", "after_position", "before_commit"])
def test_exit_transaction_rolls_back_position_and_cash(desk, stage):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    before = apply_bar(engine, clock)
    bar = fake_bar("exit-crash", at=clock.at + timedelta(minutes=5), open="94", high="96", low="92", close="93")
    clock.at = bar.at
    def crash(at):
        if at == stage:
            raise RuntimeError("exit crash")
    engine.failpoint = crash
    with pytest.raises(RuntimeError, match="exit crash"):
        engine.process_bar(bar)
    after = engine.report()
    assert after["positions"] == before["positions"]
    assert after["cash"] == before["cash"] and after["fills"] == before["fills"]
    assert engine.reconcile() == []
    engine.failpoint = lambda _: None
    result = apply_bar(engine, clock, bar)
    assert result["positions"] == [] and len(result["fills"]) == 2


def test_repeat_event_and_changed_snapshot_config_never_double_enters(desk):
    engine, clock = desk
    event = fake_event()
    engine.run_once(event, fake_votes())
    apply_bar(engine, clock)
    assert engine.run_once(event, fake_votes())["status"] == "ENTERED"
    assert engine.run_once(changed(event, limit="101"), fake_votes())["reasons"] == ["SNAPSHOT_CONFLICT"]
    engine.config = changed(engine.config, version="test-v2")
    assert engine.run_once(event, fake_votes())["reasons"] == ["SNAPSHOT_CONFLICT"]
    result = apply_bar(engine, clock, fake_bar("again", at=clock.at + timedelta(minutes=1)))
    assert len(result["fills"]) == 1


def test_no_reentry_after_exit(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    result = apply_bar(engine, clock, fake_bar(high="111", close="110"))
    assert result["events"][0]["status"] == "CLOSED"
    assert engine.run_once(fake_event(), fake_votes())["status"] == "CLOSED"
    result = apply_bar(engine, clock, fake_bar("later", at=clock.at + timedelta(minutes=1)))
    assert len(result["fills"]) == 2 and result["positions"] == []


def test_deterministic_replay_restart_and_full_replay_idempotence(tmp_path):
    data = fake_replay()
    clock = Clock(fake_event().cutoff)
    store = Store(str(tmp_path / "replay.db"))
    first = replay(Engine(store, clock), clock, data)
    store.close()
    store = Store(str(tmp_path / "replay.db"))
    clock = Clock(fake_event().cutoff)
    repeated = replay(Engine(store, clock), clock, data)
    store.close()
    other = Store()
    clock = Clock(fake_event().cutoff)
    fresh = replay(Engine(other, clock), clock, data)
    assert first == repeated == fresh
    other.close()


def test_restart_after_first_bar_matches_uninterrupted(tmp_path):
    data = fake_replay()
    store, clock = Store(str(tmp_path / "resume.db")), Clock(fake_event().cutoff)
    partial = {"records": data["records"][:2]}
    # Do not expire an unfinished stream; replay finishes a day by design, use APIs here.
    engine = Engine(store, clock)
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    store.close()
    store, clock = Store(str(tmp_path / "resume.db")), Clock(fake_bar().at)
    resumed = replay(Engine(store, clock), clock, {"records": data["records"][2:]})
    other, other_clock = Store(), Clock(fake_event().cutoff)
    full = replay(Engine(other, other_clock), other_clock, data)
    assert resumed == full
    store.close()
    other.close()


def test_out_of_order_replay_rejected_before_writes(desk):
    engine, clock = desk
    data = fake_replay()
    data["records"] = list(reversed(data["records"]))
    with pytest.raises(ValidationError, match="chronological"):
        replay(engine, clock, data)
    assert engine.report()["events"] == []


def test_future_bar_rejected_without_writes(desk):
    engine, _ = desk
    with pytest.raises(ValueError, match="future"):
        engine.process_bar(fake_bar())
    assert engine.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == 0


def test_report_cannot_use_clock_before_saved_state(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    clock.at = fake_event().cutoff
    with pytest.raises(ValueError, match="predates"):
        engine.report()


def test_replay_rejects_changed_frozen_event(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    data = fake_replay()
    data["records"][0]["event"]["limit"] = "101"
    with pytest.raises(ValueError, match="SNAPSHOT_CONFLICT"):
        replay(engine, clock, data)
    assert engine.report()["fills"] == []


def test_cutoff_compares_instants_across_utc_offset(desk):
    engine, _ = desk
    event = fake_event()
    source = changed(event.evidence[0], published_at=datetime.fromisoformat("2026-01-04T21:30:00+00:00"))
    event = changed(event, evidence=(source, *event.evidence[1:]))
    assert engine.run_once(event, fake_votes())["status"] == "APPROVED"


def test_missing_required_stop_and_unknown_fields_rejected():
    data = fake_event().model_dump()
    del data["stop"]
    with pytest.raises(ValidationError):
        Event.model_validate(data)
    with pytest.raises(ValidationError):
        changed(fake_event(), broker_api_key="not-supported")


def test_duplicate_seat_and_unknown_vote_support_cannot_pass(desk):
    engine, _ = desk
    votes = fake_votes()
    votes[-1] = votes[0]
    with pytest.raises(ValueError, match="Duplicate seat"):
        engine.run_once(fake_event(), votes)


def test_ledger_mismatch_blocks_new_approval(desk):
    engine, _ = desk
    state = engine._state()
    state["cash"] += 1
    engine._save(state)
    result = engine.run_once(fake_event(), fake_votes(10))
    assert result["status"] == "REVIEW" and "LEDGER_MISMATCH" in result["reasons"]


def test_reused_bar_id_with_changed_prices_rejected(desk):
    engine, clock = desk
    engine.run_once(fake_event(), fake_votes())
    apply_bar(engine, clock)
    with pytest.raises(ValueError, match="changed data"):
        engine.process_bar(changed(fake_bar(), close="101"))


@pytest.mark.parametrize("field,value", [("limit", 100.1), ("stop", "NaN"), ("limit", "100.001"), ("stop", "100")])
def test_invalid_money_and_stops_rejected(field, value):
    with pytest.raises((ValidationError, ValueError)):
        changed(fake_event(), **{field: value})


def test_naive_clock_and_data_rejected(desk):
    engine, _ = desk
    with pytest.raises(ValueError, match="timezone"):
        Engine(engine.store, lambda: datetime(2026, 1, 5))
    with pytest.raises(ValidationError):
        changed(fake_event(), quote_at=datetime(2026, 1, 5))


def test_cli_examples_and_roundtrip_fixture(capsys, tmp_path):
    assert main(["run-once"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["events"][0]["status"] == "APPROVED"
    assert main(["fixture"]) == 0
    fixture = tmp_path / "fake.json"
    fixture.write_text(capsys.readouterr().out, encoding="utf-8")
    database = str(tmp_path / "cli.db")
    assert main(["--db", database, "replay", "--input", str(fixture)]) == 0
    first = json.loads(capsys.readouterr().out)
    assert main(["--db", database, "report", "--at", "2026-01-05T10:30:00+08:00"]) == 0
    assert json.loads(capsys.readouterr().out) == first
