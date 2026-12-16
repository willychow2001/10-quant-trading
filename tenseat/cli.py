"""Local JSON input only; commands never obtain prices or evidence from a service."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from .engine import Engine
from .fixtures import fake_event, fake_replay, fake_votes
from .models import Bar, Config, Event, Frozen, HK, Money, Vote, deposit_cents
from .store import Store
from pydantic import Field, model_validator
from typing import Literal


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


class Record(Frozen):
    kind: Literal["event", "bar", "deposit"]
    at: datetime | None = None
    event: Event | None = None
    votes: tuple[Vote, ...] = ()
    bar: Bar | None = None
    id: str | None = Field(default=None, min_length=1)
    amount: Money | None = None

    @model_validator(mode="after")
    def required_payload(self):
        if self.kind == "event" and (self.event is None or self.at is None):
            raise ValueError("Event record requires event and at")
        if self.kind == "bar" and self.bar is None:
            raise ValueError("Bar record requires bar")
        if self.kind == "deposit" and (self.amount is None or self.at is None):
            raise ValueError("Deposit record requires amount and at")
        if self.kind == "deposit":
            if self.id is None:
                raise ValueError("Deposit record requires a durable id")
            deposit_cents(self.amount)
        if len({v.seat for v in self.votes}) != len(self.votes):
            raise ValueError("Duplicate seat")
        return self

    @property
    def timestamp(self):
        return self.bar.at if self.kind == "bar" else self.at


class Replay(Frozen):
    records: tuple[Record, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def ordered(self):
        times = [r.timestamp for r in self.records]
        if times != sorted(times):
            raise ValueError("Replay records must already be chronological; input is never silently sorted")
        deposits = {}
        bars = {}
        bar_ids = {}
        active_bar_time = None
        closed_bar_times = set()
        for record in self.records:
            if record.kind == "bar":
                if record.timestamp in closed_bar_times:
                    raise ValueError("Simultaneous bars must be contiguous")
                active_bar_time = record.timestamp
            elif active_bar_time is not None:
                closed_bar_times.add(active_bar_time)
                active_bar_time = None
            if record.kind == "deposit":
                identity = (record.at, deposit_cents(record.amount))
                if record.id in deposits and deposits[record.id] != identity:
                    raise ValueError("Deposit ID reused with changed data")
                deposits[record.id] = identity
            if record.kind == "bar":
                if record.bar.id in bar_ids and bar_ids[record.bar.id] != record.bar:
                    raise ValueError("Bar ID reused with changed data")
                bar_ids[record.bar.id] = record.bar
                key = (record.timestamp, record.bar.symbol)
                if key in bars and bars[key] != record.bar:
                    raise ValueError("Only one bar per symbol and timestamp is supported")
                bars[key] = record.bar
        return self


def replay(engine, clock, records):
    """Validate the complete stream before applying any record."""
    parsed = Replay.model_validate(records)
    index = 0
    while index < len(parsed.records):
        record = parsed.records[index]
        clock.at = record.timestamp
        if record.kind == "event":
            result = engine.run_once(record.event, list(record.votes))
            if "SNAPSHOT_CONFLICT" in result["reasons"]:
                raise ValueError("SNAPSHOT_CONFLICT: replay cannot replace a frozen event")
        elif record.kind == "bar":
            batch = []
            while index < len(parsed.records) and parsed.records[index].kind == "bar" and parsed.records[index].timestamp == clock.at:
                batch.append(parsed.records[index].bar)
                index += 1
            engine.process_bars(batch)
            continue
        else:
            if not engine.deposit(record.amount, deposit_id=record.id):
                raise ValueError(f"Deposit refused: {record.id}; account requires fresh trusted valuation")
        index += 1
    engine.expire_day(clock.at.astimezone(HK).date())
    return engine.report()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline ten-seat fake-event simulator; USD, long-only.")
    parser.add_argument("--db", default=":memory:", help="Local SQLite path; defaults to disposable memory")
    parser.add_argument("--config", type=Path, help="Local JSON Config; all defaults are test-only")
    sub = parser.add_subparsers(dest="command", required=True)
    once = sub.add_parser("run-once", help="Commit/reveal ten fake votes for one invented event")
    once.add_argument("--input", type=Path, help="JSON containing event, votes and at")
    repeat = sub.add_parser("replay", help="Replay invented events and OHLC bars chronologically")
    repeat.add_argument("--input", type=Path, help="JSON containing records; omitted uses the invented fixture")
    report = sub.add_parser("report", help="Report saved state using an explicit injected time")
    report.add_argument("--at", required=True, type=datetime.fromisoformat)
    fixture = sub.add_parser("fixture", help="Print the invented replay JSON")
    args = parser.parse_args(argv)
    if args.command == "fixture":
        print(json.dumps(fake_replay(), indent=2))
        return 0
    config = Config.model_validate_json(args.config.read_text(encoding="utf-8-sig")) if args.config else Config()
    if args.command == "run-once":
        data = json.loads(args.input.read_text(encoding="utf-8-sig")) if args.input else {
            "kind": "event", "at": fake_event().cutoff.isoformat(),
            "event": fake_event().model_dump(mode="json"), "votes": [v.model_dump(mode="json") for v in fake_votes()]}
        record = Record.model_validate({**data, "kind": "event"})
        clock = Clock(record.timestamp)
    elif args.command == "replay":
        data = json.loads(args.input.read_text(encoding="utf-8-sig")) if args.input else fake_replay()
        parsed = Replay.model_validate(data)
        clock = Clock(parsed.records[0].timestamp)
    else:
        clock = Clock(args.at)
    store = Store(args.db)
    try:
        engine = Engine(store, clock, config)
        if args.command == "run-once":
            decision = engine.run_once(record.event, list(record.votes))
            result = engine.report()
            result["decision"] = decision
        elif args.command == "replay":
            result = replay(engine, clock, data)
        else:
            result = engine.report()
        print(json.dumps(result, indent=2))
    finally:
        store.close()
    return 0
