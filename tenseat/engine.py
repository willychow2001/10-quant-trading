from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
import json
from typing import Callable

from .models import Bar, Choice, Config, D, Event, HK, Vote, canonical, commitment, digest, deposit_cents, utc_instant
from .store import Store


def cents(value: Decimal, rounding=ROUND_HALF_UP) -> int:
    return int((value * 100).to_integral_value(rounding=rounding))


def dollars(value: int) -> Decimal:
    return D(value) / 100


class Engine:
    """Long-only, one-entry-per-event paper engine driven exclusively by supplied data."""

    def __init__(self, store: Store, clock: Callable[[], datetime], config: Config | None = None,
                 failpoint: Callable[[str], None] | None = None):
        self.store, self.db, self.clock = store, store.db, clock
        self.config = config or Config()
        self.failpoint = failpoint or (lambda _: None)
        self._now()  # reject naive injected clocks
        with store.atomic():
            if self.db.execute("SELECT 1 FROM state").fetchone() is None:
                initial = cents(self.config.initial_cash)
                if initial <= 0:
                    raise ValueError("Initial cash must be at least one cent")
                state = {"cash": initial, "units": str(dollars(initial)), "high_nav": "100",
                         "halt": [], "last_at": None, "max_drawdown": "0",
                         "drawdown_limit": str(self.config.max_drawdown), "stale_symbols": []}
                self.db.execute("INSERT INTO state VALUES(1,?)", (canonical(state),))
                self.db.execute("INSERT INTO ledger(kind,delta_cents,at,units_delta) VALUES('INITIAL',?,?,?)",
                                (initial, self._now().isoformat(), str(dollars(initial))))
            else:
                state = self._state()
                if "drawdown_limit" not in state:
                    first = self.db.execute("SELECT body FROM runs ORDER BY rowid LIMIT 1").fetchone()
                    state["drawdown_limit"] = (json.loads(first[0])["config"]["max_drawdown"]
                                               if first else str(self.config.max_drawdown))
                    self._save(state)

    def _now(self):
        now = self.clock()
        if now.utcoffset() is None:
            raise ValueError("Injected clock must be timezone-aware")
        return now

    def _state(self):
        return json.loads(self.db.execute("SELECT body FROM state WHERE id=1").fetchone()[0])

    def _save(self, state):
        self.db.execute("UPDATE state SET body=? WHERE id=1", (canonical(state),))

    def _advance(self, at):
        state = self._state()
        if at > self._now():
            raise ValueError("Cannot process future data")
        if state["last_at"] and at < datetime.fromisoformat(state["last_at"]):
            raise ValueError("Inputs must be chronological")
        state["last_at"] = at.isoformat()
        self._save(state)

    def _halt(self, reason):
        state = self._state()
        if reason not in state["halt"]:
            state["halt"].append(reason)
        self._save(state)

    def _equity(self):
        return self._state()["cash"] + sum(
            row["shares"] * row["mark_cents"] for row in self.db.execute("SELECT * FROM positions"))

    def _drawdown(self):
        state = self._state()
        nav = D(self._equity()) / D(state["units"])
        high = max(D(state["high_nav"]), nav)
        dd = max(D(0), 1 - nav / high)
        state["high_nav"] = str(high)
        state["max_drawdown"] = str(max(D(state["max_drawdown"]), dd))
        self._save(state)
        if dd >= self._drawdown_limit():
            self._halt("DRAWDOWN")
        return dd

    def _drawdown_limit(self):
        return D(self._state().get("drawdown_limit", str(self.config.max_drawdown)))

    def _stale_symbols(self, at):
        stale = set(self._state().get("stale_symbols", []))
        for p in self.db.execute("SELECT symbol,plan FROM positions"):
            plan = json.loads(p["plan"])
            if (at - datetime.fromisoformat(plan["mark_at"])).total_seconds() > self.config.max_quote_age_seconds:
                stale.add(p["symbol"])
        return sorted(stale)

    def _coherent(self, at, phase):
        # Sequential same-instant calls cannot mix one symbol's close with another's open.
        return all(datetime.fromisoformat(plan["mark_at"]) != at or plan.get("mark_phase", "CLOSE") == phase
                   for plan in (json.loads(p[0]) for p in self.db.execute("SELECT plan FROM positions")))

    def reconcile(self):
        """Pure check; callers persist a halt before allowing any financial mutation."""
        problems = []
        ledger = list(self.db.execute("SELECT * FROM ledger ORDER BY id"))
        fills = list(self.db.execute("SELECT * FROM fills ORDER BY id"))
        if self._state()["cash"] != sum(row["delta_cents"] for row in ledger):
            problems.append("cash does not match ledger")
        try:
            units, high = D(self._state()["units"]), D(self._state()["high_nav"])
            if not units.is_finite() or units <= 0 or not high.is_finite() or high <= 0:
                problems.append("invalid account units or high-water NAV")
            if units != sum((D(row["units_delta"]) for row in ledger), D(0)):
                problems.append("units do not match cash flow journal")
        except (ValueError, ArithmeticError):
            problems.append("invalid account units or flow journal")
        linked = {row["fill_id"]: row for row in ledger if row["fill_id"] is not None}
        for row in ledger:
            if row["kind"] not in ("INITIAL", "DEPOSIT", "BUY", "SELL"):
                problems.append("unknown ledger kind")
            if row["fill_id"] is None and (row["kind"] not in ("INITIAL", "DEPOSIT") or row["delta_cents"] <= 0):
                problems.append("invalid cash flow")
            if row["kind"] in ("BUY", "SELL") and D(row["units_delta"]) != 0:
                problems.append("trade cannot issue units")
            if row["kind"] in ("INITIAL", "DEPOSIT") and D(row["units_delta"]) <= 0:
                problems.append("cash flow must issue positive units")
        if sum(row["kind"] == "INITIAL" for row in ledger) != 1:
            problems.append("invalid initial cash flow")
        for run in self.db.execute("SELECT * FROM runs"):
            try:
                frozen = json.loads(run["body"])
                event = Event.model_validate(frozen["event"])
                Config.model_validate(frozen["config"])
                if (digest(frozen) != run["snapshot"] or event.id != run["event_id"] or
                        event.strategy_version != run["strategy"] or frozen["cutoff"] != event.cutoff.isoformat()):
                    problems.append("run snapshot identity mismatch")
                if run["decided_at"] and datetime.fromisoformat(run["decided_at"]).utcoffset() is None:
                    problems.append("invalid decision timestamp")
            except (ValueError, TypeError, KeyError):
                problems.append("invalid frozen run snapshot")
        by_ledger_id = {row["id"]: row for row in ledger}
        for dep in self.db.execute("SELECT * FROM deposits"):
            try:
                line, body = by_ledger_id[dep["ledger_id"]], json.loads(dep["body"])
                if (line["kind"] != "DEPOSIT" or line["delta_cents"] != body["amount_cents"] or
                        datetime.fromisoformat(line["at"]) != datetime.fromisoformat(body["at"])):
                    problems.append("deposit identity does not match ledger")
            except (ValueError, TypeError, KeyError):
                problems.append("invalid deposit identity")
        expected_positions = {}
        for fill in fills:
            expected = (-fill["gross_cents"] - fill["fee_cents"] if fill["side"] == "BUY"
                        else fill["gross_cents"] - fill["fee_cents"])
            line = linked.get(fill["id"])
            if line is None or line["delta_cents"] != expected or line["kind"] != fill["side"]:
                problems.append("fill does not match ledger")
            if fill["gross_cents"] != fill["shares"] * fill["price_cents"]:
                problems.append("fill gross mismatch")
            key = (fill["event_id"], fill["strategy"])
            if fill["side"] == "BUY":
                expected_positions[key] = (fill["shares"], fill["price_cents"], fill["gross_cents"] + fill["fee_cents"])
            elif key not in expected_positions or expected_positions[key][0] != fill["shares"]:
                problems.append("sell without matching buy")
            else:
                del expected_positions[key]
        actual = {(p["event_id"], p["strategy"]): (p["shares"], p["entry_cents"], p["cost_cents"])
                  for p in self.db.execute("SELECT * FROM positions")}
        if expected_positions != actual:
            problems.append("positions do not match fills")
        for p in self.db.execute("SELECT * FROM positions"):
            try:
                run = self._run(p["event_id"], p["strategy"])
                frozen, plan = json.loads(run["body"]), json.loads(p["plan"])
                event, config = Event.model_validate(frozen["event"]), Config.model_validate(frozen["config"])
                buy = next(f for f in fills if f["side"] == "BUY" and f["event_id"] == p["event_id"] and f["strategy"] == p["strategy"])
                if (digest(frozen) != run["snapshot"] or p["symbol"] != event.symbol or
                        p["event_id"] != event.id or p["strategy"] != event.strategy_version or
                        plan["event"] != frozen["event"] or plan["config"] != frozen["config"] or
                        p["opened_at"] != buy["at"] or frozen["cutoff"] != event.cutoff.isoformat()):
                    problems.append("position identity or frozen plan mismatch")
                mark_at = datetime.fromisoformat(plan["mark_at"])
                if (mark_at.utcoffset() is None or mark_at < datetime.fromisoformat(p["opened_at"]) or
                        p["mark_cents"] < 0 or plan.get("mark_phase", "CLOSE") not in ("OPEN", "CLOSE")):
                    problems.append("invalid position mark")
            except (ValueError, TypeError, KeyError, StopIteration):
                problems.append("invalid position identity or plan")
        return problems

    def _health(self, at, phase=None):
        problems = self.reconcile()
        if problems:
            self._halt("LEDGER_MISMATCH")
            return False
        if not self._stale_symbols(at) and (phase is None or self._coherent(at, phase)):
            self._drawdown()
        return True

    def begin_event(self, event: Event):
        """Freeze all inputs once; a changed snapshot can never replace a prior run."""
        body = canonical({"event": event.model_dump(mode="json"),
                          "config": self.config.model_dump(mode="json"),
                          "cutoff": event.cutoff.isoformat()})
        snapshot = digest(json.loads(body))
        with self.store.atomic():
            row = self._run(event.id, event.strategy_version)
            if row:
                if row["snapshot"] != snapshot:
                    return {"status": "REVIEW", "reasons": ["SNAPSHOT_CONFLICT"], "snapshot": row["snapshot"]}
                return self._run_report(row)
            self._advance(self._now())
            self.db.execute("INSERT INTO runs(event_id,strategy,snapshot,body,status) VALUES(?,?,?,?,'COLLECTING')",
                            (event.id, event.strategy_version, snapshot, body))
            return self._run_report(self._run(event.id, event.strategy_version))

    def _run(self, event_id, strategy):
        return self.db.execute("SELECT * FROM runs WHERE event_id=? AND strategy=?", (event_id, strategy)).fetchone()

    def unfinished_seats(self, event_id, strategy):
        rows = list(self.db.execute("SELECT seat,vote FROM seats WHERE event_id=? AND strategy=?", (event_id, strategy)))
        return [seat for seat in range(1, 11) if not any(r["seat"] == seat and r["vote"] for r in rows)]

    def commit_vote(self, event_id, strategy, snapshot, seat, value):
        if type(seat) is not int or seat not in range(1, 11) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("Invalid seat or SHA-256 commitment")
        with self.store.atomic():
            run = self._run(event_id, strategy)
            if not run or run["snapshot"] != snapshot or run["status"] != "COLLECTING":
                raise ValueError("Run is closed or snapshot mismatched")
            existing = self.db.execute("SELECT commitment FROM seats WHERE event_id=? AND strategy=? AND seat=?",
                                       (event_id, strategy, seat)).fetchone()
            if existing:
                if existing[0] != value:
                    raise ValueError("Commitment is immutable")
                return
            # No new commitments are allowed after any reveal.
            if self.db.execute("SELECT 1 FROM seats WHERE event_id=? AND strategy=? AND vote IS NOT NULL",
                               (event_id, strategy)).fetchone():
                raise ValueError("Commit phase has ended")
            self.db.execute("INSERT INTO seats VALUES(?,?,?,?,NULL)", (event_id, strategy, seat, value))

    def reveal_vote(self, event_id, strategy, snapshot, vote: Vote, nonce):
        with self.store.atomic():
            run = self._run(event_id, strategy)
            if not run or run["snapshot"] != snapshot or run["status"] != "COLLECTING":
                raise ValueError("Run is closed or snapshot mismatched")
            rows = list(self.db.execute("SELECT * FROM seats WHERE event_id=? AND strategy=?", (event_id, strategy)))
            if len(rows) != 10:
                raise ValueError("All ten commitments must precede every reveal")
            row = next(r for r in rows if r["seat"] == vote.seat)
            if row["commitment"] != commitment(vote, nonce):
                raise ValueError("Reveal does not match commitment")
            if row["vote"] is not None and row["vote"] != canonical(vote):
                raise ValueError("Reveal is immutable")
            self.db.execute("UPDATE seats SET vote=? WHERE event_id=? AND strategy=? AND seat=?",
                            (canonical(vote), event_id, strategy, vote.seat))

    def finalize_event(self, event_id, strategy):
        with self.store.atomic():
            run = self._run(event_id, strategy)
            if not run:
                raise ValueError("Unknown run")
            if run["status"] != "COLLECTING":
                return self._run_report(run)
            self._advance(self._now())
            frozen = json.loads(run["body"])
            event = Event.model_validate(frozen["event"])
            config = Config.model_validate(frozen["config"])
            rows = list(self.db.execute("SELECT vote FROM seats WHERE event_id=? AND strategy=?", (event_id, strategy)))
            votes = [Vote.model_validate_json(r[0]) for r in rows if r[0]]
            reasons = []
            if len(votes) != 10:
                reasons.append("MISSING_VOTE")
            if any(v.timeout for v in votes):
                reasons.append("TIMEOUT")
            if not event.evidence or any(e.critical and not e.verified for e in event.evidence):
                reasons.append("CRITICAL_DATA_UNVERIFIED")
            if self._now() < event.cutoff:
                reasons.append("CUTOFF_NOT_REACHED")
            if self._now().astimezone(HK).date() != event.trading_day:
                reasons.append("DECISION_OUTSIDE_TRADING_DAY")
            if any(e.published_at > event.cutoff for e in event.evidence) or event.quote_at > event.cutoff:
                reasons.append("LOOKAHEAD")
            if (self._now() - event.quote_at).total_seconds() > config.max_quote_age_seconds:
                reasons.append("STALE_PRICE")
                self._halt("STALE_PRICE")
            evidence = {e.id: e for e in event.evidence}
            buys = [v for v in votes if v.choice == Choice.BUY]
            for vote in buys:
                if not vote.evidence_ids or any(i not in evidence or not evidence[i].verified for i in vote.evidence_ids):
                    reasons.append("MISSING_VERIFIED_SUPPORT")
            supports = [set(v.evidence_ids) for v in buys]
            # Exact IDs only. Each vote sharing evidence needs additional verified support
            # unique among BUY seats; textual similarity is never inferred.
            for i, support in enumerate(supports):
                others = set().union(*(s for j, s in enumerate(supports) if i != j))
                independent_additions = {sid for sid in support - others
                                         if sid in evidence and evidence[sid].verified and evidence[sid].independent}
                if support & others and not independent_additions:
                    reasons.append("DUPLICATE_EVIDENCE")
            self._health(self._now())
            if self._state()["halt"]:
                reasons.extend(self._state()["halt"])
            if event.risk_veto:
                reasons.append("RISK_VETO")
            if reasons:
                status = "REVIEW"
            elif len(buys) < 8:
                status, reasons = "REJECTED", ["INSUFFICIENT_BUY_VOTES"]
            else:
                status = "APPROVED"
            self._decision(event_id, strategy, status, reasons)
            self.db.execute("UPDATE runs SET decided_at=? WHERE event_id=? AND strategy=?",
                            (self._now().isoformat(), event_id, strategy))
            return self._run_report(self._run(event_id, strategy))

    def run_once(self, event: Event, votes: list[Vote]):
        if len({v.seat for v in votes}) != len(votes):
            raise ValueError("Duplicate seat")
        started = self.begin_event(event)
        if started["status"] != "COLLECTING":
            return started
        snapshot = started["snapshot"]
        # Nonces are deterministic test values, not production security secrets.
        for vote in votes:
            self.commit_vote(event.id, event.strategy_version, snapshot, vote.seat,
                             commitment(vote, f"fake-nonce-{vote.seat}"))
        committed = self.db.execute("SELECT COUNT(*) FROM seats WHERE event_id=? AND strategy=?",
                                    (event.id, event.strategy_version)).fetchone()[0]
        if committed == 10:
            unfinished = self.unfinished_seats(event.id, event.strategy_version)
            for vote in votes:
                if vote.seat in unfinished:
                    self.reveal_vote(event.id, event.strategy_version, snapshot, vote, f"fake-nonce-{vote.seat}")
        return self.finalize_event(event.id, event.strategy_version)

    def _decision(self, event_id, strategy, status, reasons):
        previous = self._run(event_id, strategy)
        if previous:
            reasons = json.loads(previous["reasons"]) + list(reasons)
        self.db.execute("UPDATE runs SET status=?,reasons=? WHERE event_id=? AND strategy=?",
                        (status, canonical(list(dict.fromkeys(reasons))), event_id, strategy))

    def _size(self, event, config, price_cents):
        equity, cash = self._equity(), self._state()["cash"]
        fee = cents(config.fee, ROUND_CEILING)
        stop_exit = cents(event.stop * (1 - config.sell_slippage), ROUND_FLOOR)
        risk_per_share = max(1, price_cents - stop_exit)
        existing_exposure = sum(p["shares"] * p["mark_cents"] for p in
                                self.db.execute("SELECT * FROM positions WHERE symbol=?", (event.symbol,)))
        exit_reserve = sum(cents(Config.model_validate(json.loads(p[0])["config"]).fee, ROUND_CEILING)
                           for p in self.db.execute("SELECT plan FROM positions"))
        cash_shares = (cash - exit_reserve - 2 * fee) // price_cents
        concentration_shares = int(((D(equity) * config.position_fraction - existing_exposure - fee)
                                    / price_cents).to_integral_value(rounding=ROUND_FLOOR))
        risk_shares = int(((D(equity) * config.risk_fraction - 2 * fee) / risk_per_share)
                          .to_integral_value(rounding=ROUND_FLOOR))
        return max(0, min(cash_shares, concentration_shares, risk_shares))

    def _fill(self, event, config, side, shares, price_cents, at, reason):
        fee = cents(config.fee, ROUND_CEILING)
        gross = shares * price_cents
        delta = -gross - fee if side == "BUY" else gross - fee
        cursor = self.db.execute("""INSERT INTO fills(event_id,strategy,side,shares,price_cents,
                gross_cents,fee_cents,at,reason) VALUES(?,?,?,?,?,?,?,?,?)""",
                                (event.id, event.strategy_version, side, shares, price_cents, gross, fee, at.isoformat(), reason))
        self.failpoint("after_fill")
        self.db.execute("INSERT INTO ledger(kind,delta_cents,fill_id,at) VALUES(?,?,?,?)",
                        (side, delta, cursor.lastrowid, at.isoformat()))
        self.failpoint("after_ledger")
        state = self._state()
        state["cash"] += delta
        if state["cash"] < 0 and side == "BUY":
            raise ValueError("Insufficient cash")
        self._save(state)
        if state["cash"] < 0:
            self._halt("FEE_DEFICIT")  # record the full exit and explicit fee liability, never strand a holding
        if side == "BUY":
            plan = {"event": event.model_dump(mode="json"), "config": config.model_dump(mode="json"),
                    "mark_at": at.isoformat(), "mark_phase": "OPEN"}
            self.db.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?)",
                            (event.id, event.strategy_version, event.symbol, shares, price_cents,
                             gross + fee, price_cents, at.isoformat(), canonical(plan)))
        else:
            self.db.execute("DELETE FROM positions WHERE event_id=? AND strategy=?", (event.id, event.strategy_version))
        self.failpoint("after_position")

    def process_bar(self, bar: Bar):
        return self.process_bars([bar])

    def process_bars(self, bars: list[Bar]):
        """Atomically value/execute one simultaneous quote batch, without hybrid marks."""
        if not bars:
            return
        at = bars[0].at
        if any(b.at != at for b in bars):
            raise ValueError("Bar batch timestamps must match")
        unique = {}
        by_id = {}
        for bar in bars:
            if bar.symbol in unique and unique[bar.symbol] != bar:
                raise ValueError("Only one bar per symbol and timestamp is supported")
            unique[bar.symbol] = bar
            if bar.id in by_id and by_id[bar.id] != bar:
                raise ValueError("Bar ID reused with changed data")
            by_id[bar.id] = bar
        with self.store.atomic():
            new = []
            for bar in unique.values():
                previous = self.db.execute("SELECT body FROM bars WHERE id=?", (bar.id,)).fetchone()
                if previous:
                    if previous[0] != canonical(bar):
                        raise ValueError("Bar ID reused with changed data")
                else:
                    identity = self.db.execute("SELECT bar_id FROM bar_instants WHERE symbol=? AND at_utc=?",
                                               (bar.symbol, utc_instant(bar.at))).fetchone()
                    if identity:
                        raise ValueError("Bar symbol/instant already processed under a different ID")
                    new.append(bar)
            if not new:
                return
            self._advance(at)
            if not self._health_before_bar():
                return
            fresh = {}
            for bar in new:
                self.db.execute("INSERT INTO bars VALUES(?,?)", (bar.id, canonical(bar)))
                self.db.execute("INSERT INTO bar_instants VALUES(?,?,?)", (bar.symbol, utc_instant(bar.at), bar.id))
                state = self._state()
                stale = set(state.get("stale_symbols", []))
                if bar.stale or (self._now() - at).total_seconds() > self.config.max_quote_age_seconds:
                    stale.add(bar.symbol)
                else:
                    stale.discard(bar.symbol)
                    fresh[bar.symbol] = bar
                state["stale_symbols"] = sorted(stale)
                self._save(state)
                if bar.symbol in stale:
                    self._halt("STALE_PRICE")
            # Sizing can use the open, but never this bar's later close or
            # uncertain intrabar exit proceeds. Only gap stops release cash first.
            opening = list(self.db.execute("SELECT * FROM positions ORDER BY event_id,strategy"))
            for p in opening:
                if p["symbol"] not in fresh:
                    continue
                bar = fresh[p["symbol"]]
                self._mark(p, json.loads(p["plan"]), bar, price=bar.open)
            for p in opening:
                if p["symbol"] not in fresh:
                    continue
                bar = fresh[p["symbol"]]
                plan = json.loads(p["plan"])
                event, cfg = Event.model_validate(plan["event"]), Config.model_validate(plan["config"])
                if bar.open <= event.stop:
                    self._exit(p, event, cfg, bar, entry_bar=False)
            self._health(at, phase="OPEN")
            entered = set()
            for run in list(self.db.execute("SELECT * FROM runs WHERE status='APPROVED' ORDER BY event_id,strategy")):
                frozen = json.loads(run["body"])
                event, cfg = Event.model_validate(frozen["event"]), Config.model_validate(frozen["config"])
                if event.symbol not in fresh:
                    continue
                bar = fresh[event.symbol]
                day = at.astimezone(HK).date()
                if day > event.trading_day:
                    self._decision(event.id, event.strategy_version, "EXPIRED", ["DAY_ORDER_EXPIRED"])
                    continue
                if run["decided_at"] is None:
                    self._decision(event.id, event.strategy_version, "REVIEW", ["DECISION_TIME_UNKNOWN"])
                    continue
                decision_at = datetime.fromisoformat(run["decided_at"])
                if day < event.trading_day or at <= max(event.cutoff, decision_at):
                    raise ValueError("Execution bar must strictly follow cutoff and decision time")
                if self._state()["halt"]:
                    self._decision(event.id, event.strategy_version, "REVIEW", self._state()["halt"])
                    continue
                if self._stale_symbols(at) or not self._coherent(at, "OPEN"):
                    # An old quote is missing data, not proof that the next simultaneous
                    # symbol's fresh bar is stale; keep the day order pending.
                    continue
                if bar.low > event.limit:
                    continue
                price = min(bar.open, event.limit)
                # A gap through the required stop invalidates the entry plan.
                if price <= event.stop:
                    self._decision(event.id, event.strategy_version, "REVIEW", ["ENTRY_AT_OR_BELOW_STOP"])
                    continue
                fill_cents = cents(price, ROUND_FLOOR)
                if fill_cents <= 0:
                    self._decision(event.id, event.strategy_version, "REJECTED", ["ZERO_SHARES"])
                    continue
                shares = self._size(event, cfg, fill_cents)
                if shares <= 0:
                    self._decision(event.id, event.strategy_version, "REJECTED", ["ZERO_SHARES"])
                    continue
                self._fill(event, cfg, "BUY", shares, fill_cents, bar.at, "LIMIT")
                self.db.execute("UPDATE runs SET status='ENTERED',shares=? WHERE event_id=? AND strategy=?",
                                (shares, event.id, event.strategy_version))
                entered.add((event.id, event.strategy_version))
                self._health(at, phase="OPEN")
            closing = list(self.db.execute("SELECT * FROM positions ORDER BY event_id,strategy"))
            # Mark the complete batch before any close/exit evaluation. Check drawdown
            # only after all exits; no mid-loop mixture of open and close equity.
            for p in closing:
                if p["symbol"] in fresh:
                    self._mark(p, json.loads(p["plan"]), fresh[p["symbol"]])
            for p in closing:
                if p["symbol"] not in fresh:
                    continue
                bar = fresh[p["symbol"]]
                plan = json.loads(p["plan"])
                event, cfg = Event.model_validate(plan["event"]), Config.model_validate(plan["config"])
                self._exit(p, event, cfg, bar, entry_bar=(event.id, event.strategy_version) in entered)
            self._health(at, phase="CLOSE")
            self.failpoint("before_commit")

    def _health_before_bar(self):
        if self.reconcile():
            self._halt("LEDGER_MISMATCH")
            return False
        return True

    def _mark(self, p, plan, bar, price=None):
        plan["mark_at"] = bar.at.isoformat()
        plan["mark_phase"] = "CLOSE" if price is None else "OPEN"
        self.db.execute("UPDATE positions SET mark_cents=?,plan=? WHERE event_id=? AND strategy=?",
                        (cents(bar.close if price is None else price, ROUND_FLOOR), canonical(plan), p["event_id"], p["strategy"]))

    def _exit(self, p, event, cfg, bar, entry_bar):
        price, reason = None, None
        # Stop is always first when an OHLC bar cannot establish the path.
        if bar.low <= event.stop:
            price = min(bar.open, event.stop) if not entry_bar else event.stop
            reason = "ENTRY_BAR_AMBIGUITY_STOP_FIRST" if entry_bar else ("GAP_STOP" if bar.open < event.stop else "STOP_FIRST")
        elif event.target is not None and bar.high >= event.target:
            if entry_bar and bar.open > event.limit:
                # A touch entry may occur after the high; never assume a profitable exit.
                reasons = json.loads(self._run(event.id, event.strategy_version)["reasons"])
                self._decision(event.id, event.strategy_version, "ENTERED", reasons + ["ENTRY_BAR_TARGET_ORDER_UNKNOWN"])
            else:
                price, reason = event.target, "TARGET"
        if price is None and event.max_holding_days is not None:
            opened = datetime.fromisoformat(p["opened_at"]).astimezone(HK).date()
            if (bar.at.astimezone(HK).date() - opened).days >= event.max_holding_days:
                price, reason = bar.close, "MAX_HOLDING_DAYS"
        if price is not None:
            exit_cents = cents(price * (1 - cfg.sell_slippage), ROUND_FLOOR)
            self._fill(event, cfg, "SELL", p["shares"], exit_cents, bar.at, reason)
            self._decision(event.id, event.strategy_version, "CLOSED", [reason])

    def expire_day(self, day):
        with self.store.atomic():
            if day > self._now().astimezone(HK).date():
                raise ValueError("Cannot expire a future day")
            for run in list(self.db.execute("SELECT * FROM runs WHERE status='APPROVED'")):
                event = Event.model_validate(json.loads(run["body"])["event"])
                if event.trading_day <= day:
                    self._decision(event.id, event.strategy_version, "EXPIRED", ["DAY_ORDER_EXPIRED"])

    def deposit(self, amount: Decimal, *, deposit_id: str | None = None):
        amount_cents = deposit_cents(amount)
        if deposit_id is not None and (not isinstance(deposit_id, str) or not deposit_id):
            raise ValueError("Deposit id must be a nonempty string")
        body = canonical({"at": self._now().astimezone(timezone.utc).isoformat(), "amount_cents": amount_cents})
        with self.store.atomic():
            if deposit_id is not None:
                previous = self.db.execute("SELECT body FROM deposits WHERE id=?", (deposit_id,)).fetchone()
                if previous:
                    if previous[0] != body:
                        raise ValueError("Deposit ID reused with changed data")
                    return True
            self._advance(self._now())
            if not self._health(self._now()):
                return False
            if self._stale_symbols(self._now()) or "STALE_PRICE" in self._state()["halt"]:
                return False  # never price newly issued units from stale valuations
            state = self._state()
            nav = D(self._equity()) / D(state["units"])
            if nav <= 0:
                raise ValueError("Cannot issue units at nonpositive NAV")
            new_units = D(amount_cents) / nav
            state["units"] = str(D(state["units"]) + new_units)
            state["cash"] += amount_cents
            self._save(state)
            cursor = self.db.execute("INSERT INTO ledger(kind,delta_cents,at,units_delta) VALUES('DEPOSIT',?,?,?)",
                                     (amount_cents, self._now().isoformat(), str(new_units)))
            if deposit_id is not None:
                self.db.execute("INSERT INTO deposits VALUES(?,?,?)", (deposit_id, body, cursor.lastrowid))
            self.failpoint("after_deposit")
            self._drawdown()
            return True

    def _run_report(self, row):
        votes = [json.loads(r[0]) for r in self.db.execute(
            "SELECT vote FROM seats WHERE event_id=? AND strategy=? AND vote IS NOT NULL ORDER BY seat",
            (row["event_id"], row["strategy"]))]
        try:
            config_version = json.loads(row["body"])["config"]["version"]
        except (ValueError, TypeError, KeyError):
            config_version = None
        return {"event_id": row["event_id"], "strategy_version": row["strategy"], "snapshot": row["snapshot"],
                "config_version": config_version,
                "status": row["status"], "reasons": json.loads(row["reasons"]), "shares": row["shares"], "decided_at": row["decided_at"],
                "buy_count": sum(v["choice"] == "BUY" for v in votes), "denominator": 10, "votes": votes}

    def report(self):
        with self.store.read():
            return self._report_snapshot()

    def _report_snapshot(self):
        state = self._state()
        if state["last_at"] and self._now() < datetime.fromisoformat(state["last_at"]):
            raise ValueError("Report clock predates saved account state")
        errors = self.reconcile()
        healthy = not errors
        stale = self._stale_symbols(self._now()) if healthy else []
        positions = [dict(p) for p in self.db.execute("SELECT * FROM positions ORDER BY event_id,strategy")]
        fills = [dict(f) for f in self.db.execute("SELECT * FROM fills ORDER BY id")]
        realized = 0
        for sell in (f for f in fills if f["side"] == "SELL"):
            buy = next((f for f in fills if f["side"] == "BUY" and f["event_id"] == sell["event_id"] and f["strategy"] == sell["strategy"]), None)
            if buy is not None:
                realized += sell["gross_cents"] - sell["fee_cents"] - buy["gross_cents"] - buy["fee_cents"]
        equity = self._equity()
        try:
            nav = D(equity) / D(state["units"])
            dd = max(D(0), 1 - nav / D(state["high_nav"]))
        except (ValueError, ArithmeticError):
            nav, dd = None, None
        observations = []
        if errors:
            observations.append("LEDGER_MISMATCH")
        if stale:
            observations.append("STALE_PRICE")
        if healthy and not stale and dd is not None and dd >= self._drawdown_limit():
            observations.append("DRAWDOWN")
        return {"offline_simulation": True, "accounting_trusted": healthy,
                "cash": str(dollars(state["cash"])), "equity": str(dollars(equity)),
                "realized_pnl": str(dollars(realized)),
                "unrealized_pnl": str(dollars(sum(p["shares"] * p["mark_cents"] - p["cost_cents"] for p in positions))),
                "fees": str(dollars(sum(f["fee_cents"] for f in fills))),
                "drawdown": str(dd) if dd is not None else None,
                "drawdown_limit": str(self._drawdown_limit()),
                "max_drawdown": state["max_drawdown"], "unit_nav": str(nav / 100) if nav is not None else None,
                "halt_reasons": list(dict.fromkeys(state["halt"] + observations)),
                "persisted_halt_reasons": state["halt"], "observation_reasons": observations,
                "stale_symbols": stale, "reconciliation_errors": errors,
                "valuation": "UNTRUSTED" if errors else ("STALE" if stale else "LAST_SUPPLIED_CLOSE"),
                "positions": positions, "fills": fills,
                "events": [self._run_report(r) for r in self.db.execute("SELECT * FROM runs ORDER BY event_id,strategy")]}
