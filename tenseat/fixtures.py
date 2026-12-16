"""Entirely invented data, symbols, evidence, votes and prices."""
from datetime import date, datetime, timedelta

from .models import Bar, Choice, D, Event, Evidence, HK, Vote


def fake_event(event_id="fake-event-001", symbol="FAKE", day=date(2026, 1, 5)):
    cutoff = datetime(day.year, day.month, day.day, 5, 30, tzinfo=HK)
    return Event(id=event_id, symbol=symbol, trading_day=day, limit="100", stop="95", target="110",
                 quote_at=cutoff, evidence=tuple(Evidence(id=f"fake-source-{i}", published_at=cutoff - timedelta(minutes=30), independent=True)
                                                for i in range(1, 11)))


def fake_votes(buys=8):
    return [Vote(seat=i, choice=Choice.BUY if i <= buys else Choice.ABSTAIN,
                 evidence_ids=(f"fake-source-{i}",) if i <= buys else ()) for i in range(1, 11)]


def fake_bar(bar_id="fake-bar-001", at=None, **prices):
    values = dict(open="99", high="103", low="98", close="102")
    values.update(prices)
    return Bar(id=bar_id, symbol="FAKE", at=at or datetime(2026, 1, 5, 10, 0, tzinfo=HK), **values)


def fake_replay():
    event = fake_event()
    return {"records": [
        {"kind": "event", "at": event.cutoff.isoformat(), "event": event.model_dump(mode="json"),
         "votes": [v.model_dump(mode="json") for v in fake_votes()]},
        {"kind": "bar", "bar": fake_bar().model_dump(mode="json")},
        {"kind": "bar", "bar": fake_bar("fake-bar-002", at=datetime(2026, 1, 5, 10, 30, tzinfo=HK),
                                          open="94", high="96", low="92", close="93").model_dump(mode="json")},
    ]}
