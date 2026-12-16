from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from hashlib import sha256
import json
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


HK = timezone(timedelta(hours=8), "Asia/Hong_Kong")
D = Decimal


def utc_instant(at: datetime) -> str:
    """Exact offset-independent identity, without floating-point epoch conversion."""
    if at.utcoffset() is None:
        raise ValueError("Timestamp must have an explicit UTC offset")
    return at.astimezone(timezone.utc).isoformat(timespec="microseconds")


def decimal_input(value):
    if isinstance(value, (float, bool)):
        raise ValueError("Use decimal strings or integers, never binary floats/bools")
    try:
        result = D(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Invalid decimal money") from exc
    if not result.is_finite():
        raise ValueError("Money must be finite")
    return result


Money = Annotated[Decimal, BeforeValidator(decimal_input)]


def deposit_cents(value):
    amount = decimal_input(value)
    # SQLite INTEGER bounds and cent rounding are validated before stream mutation.
    if amount <= 0 or amount > D(2**63 - 1) / 100:
        raise ValueError("Deposit must be positive and fit SQLite integer cents")
    result = int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if result <= 0:
        raise ValueError("Deposit rounds to zero cents")
    return result


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="after")
    def aware_timestamps(self):
        for value in self.__dict__.values():
            if isinstance(value, datetime) and value.utcoffset() is None:
                raise ValueError("Timestamps must have an explicit UTC offset")
        return self


class Config(Frozen):
    version: str = Field(default="test-v1", min_length=1)
    initial_cash: Money = Field(default=D("100000"), gt=0)
    risk_fraction: Money = Field(default=D("0.01"), gt=0, le=1)
    position_fraction: Money = Field(default=D("0.10"), gt=0, le=1)
    max_drawdown: Money = Field(default=D("0.10"), gt=0, le=1)
    fee: Money = Field(default=D("1"), ge=0)
    sell_slippage: Money = Field(default=D("0.001"), ge=0, lt=1)
    max_quote_age_seconds: int = Field(default=3600, gt=0)


class Evidence(Frozen):
    id: str = Field(min_length=1)
    published_at: datetime
    verified: bool = True
    critical: bool = True
    independent: bool = False


class Event(Frozen):
    id: str = Field(min_length=1)
    strategy_version: str = Field(default="fake-strategy-v1", min_length=1)
    symbol: str = Field(min_length=1)
    trading_day: date
    limit: Money = Field(gt=0)
    stop: Money = Field(gt=0)
    target: Money | None = Field(default=None, gt=0)
    max_holding_days: int | None = Field(default=None, gt=0)
    quote_at: datetime
    evidence: tuple[Evidence, ...]
    risk_veto: bool = False

    @property
    def cutoff(self):
        return datetime.combine(self.trading_day, time(5, 30), HK)

    @model_validator(mode="after")
    def valid_plan(self):
        if any(p is not None and p * 100 != (p * 100).to_integral_value()
               for p in (self.limit, self.stop, self.target)):
            raise ValueError("USD prices must have cent precision")
        if self.stop >= self.limit:
            raise ValueError("Stop must be below limit")
        if self.target is not None and self.target <= self.limit:
            raise ValueError("Target must exceed limit")
        if len({e.id for e in self.evidence}) != len(self.evidence):
            raise ValueError("Evidence IDs must be unique")
        return self


class Choice(str, Enum):
    BUY = "BUY"
    NO_BUY = "NO_BUY"
    ABSTAIN = "ABSTAIN"


class Vote(Frozen):
    seat: int = Field(ge=1, le=10, strict=True)
    choice: Choice
    evidence_ids: tuple[str, ...] = ()
    reason: str = "synthetic fixture"
    timeout: bool = False

    @model_validator(mode="after")
    def unique_support(self):
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("Repeated evidence in one vote")
        return self


class Bar(Frozen):
    id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    at: datetime
    open: Money = Field(gt=0)
    high: Money = Field(gt=0)
    low: Money = Field(gt=0)
    close: Money = Field(gt=0)
    stale: bool = False

    @model_validator(mode="after")
    def ohlc(self):
        if any(p * 100 != (p * 100).to_integral_value() for p in (self.open, self.high, self.low, self.close)):
            raise ValueError("USD prices must have cent precision")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("Invalid OHLC bounds")
        return self


def canonical(value):
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def commitment(vote: Vote, nonce: str):
    return digest({"vote": vote.model_dump(mode="json"), "nonce": nonce})
