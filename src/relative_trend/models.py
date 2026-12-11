"""Validated, exchange-independent records used by the strategy core."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from typing import Literal

Direction = Literal["long", "short"]


@dataclass(frozen=True, slots=True)
class Candle:
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    base_volume: float = 0.0
    quote_volume: float = 0.0

    def __post_init__(self) -> None:
        if isinstance(self.timestamp_ms, bool) or self.timestamp_ms <= 0:
            raise ValueError("candle timestamp must be a positive millisecond value")
        values = (
            self.open,
            self.high,
            self.low,
            self.close,
            self.base_volume,
            self.quote_volume,
        )
        if any(not isfinite(float(value)) for value in values):
            raise ValueError("candle values must be finite")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("OHLC prices must be positive")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("candle high is inconsistent with OHLC")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("candle low is inconsistent with OHLC")
        if self.base_volume < 0 or self.quote_volume < 0:
            raise ValueError("candle volumes cannot be negative")


@dataclass(frozen=True, slots=True)
class DonchianModelState:
    lookback_days: int
    direction: int
    trailing_stop: float | None
    last_candle_timestamp_ms: int | None


@dataclass(frozen=True, slots=True)
class TrendEnsemble:
    states: tuple[DonchianModelState, ...]
    long_votes: int
    short_votes: int
    neutral_votes: int
    processed_through_ms: int | None

    @property
    def long_eligible(self) -> bool:
        return self.long_votes >= 5

    @property
    def short_eligible(self) -> bool:
        return self.short_votes >= 5


@dataclass(frozen=True, slots=True)
class PullbackEvent:
    symbol: str
    direction: Direction
    event_timestamp_ms: int
    expiry_timestamp_ms: int
    z_score: float
    trend_votes: int
    quote_turnover_24h_usdt: float | None


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    direction: Direction
    event_timestamp_ms: int
    confirmation_timestamp_ms: int
    expiry_timestamp_ms: int
    z_score: float
    trend_votes: int
    quote_turnover_24h_usdt: float | None

    def is_valid_at(self, timestamp_ms: int) -> bool:
        return (
            self.event_timestamp_ms <= timestamp_ms
            and self.confirmation_timestamp_ms <= timestamp_ms
            and timestamp_ms <= self.expiry_timestamp_ms
            and self.trend_votes >= 5
        )


@dataclass(frozen=True, slots=True)
class CandidatePair:
    long_candidate: Candidate
    short_candidate: Candidate
    selected_timestamp_ms: int

    @property
    def event_gap_ms(self) -> int:
        return abs(
            self.long_candidate.event_timestamp_ms
            - self.short_candidate.event_timestamp_ms
        )


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: Decimal
    base_quantity: Decimal


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    symbol: str
    timestamp_ms: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    quantity_unit: Literal["base_coin", "unverified"] = "unverified"
    received_timestamp_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Fill:
    side: Literal["buy", "sell"]
    base_quantity: Decimal
    vwap: Decimal
    notional_usdt: Decimal
    fee_usdt: Decimal
    slippage_bps: Decimal
    fully_filled: bool


@dataclass(frozen=True, slots=True)
class RiskMatchedWeights:
    long_fraction_of_nav: float
    short_fraction_of_nav: float
    target_variance: float
    achieved_variance: float
    gross_leverage: float
    risk_matched: bool
