"""Pure, causal trend and pullback calculations."""
from __future__ import annotations

from collections.abc import Sequence
from math import isfinite, log
from statistics import mean, stdev

from .models import (
    Candidate,
    Candle,
    DonchianModelState,
    PullbackEvent,
    TrendEnsemble,
)

TREND_LOOKBACKS_DAYS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
TREND_VOTE_THRESHOLD = 5
HOURLY_INTERVAL_MS = 60 * 60 * 1000
DAILY_INTERVAL_MS = 24 * HOURLY_INTERVAL_MS
PULLBACK_LOOKBACK_RETURNS = 2_160
PULLBACK_Z_THRESHOLD = 1.0
PULLBACK_CONFIRMATION_BARS = 4


def validate_candles(
    candles: Sequence[Candle],
    *,
    interval_ms: int,
    require_contiguous: bool = True,
) -> None:
    if interval_ms <= 0:
        raise ValueError("interval_ms must be positive")
    prior = None
    for candle in candles:
        if prior is not None:
            if candle.timestamp_ms <= prior:
                raise ValueError("candles must have unique, ascending timestamps")
            if require_contiguous and candle.timestamp_ms - prior != interval_ms:
                raise ValueError("candle series contains a missing or irregular interval")
        prior = candle.timestamp_ms


def replay_donchian_ensemble(
    daily_candles: Sequence[Candle],
    lookbacks: Sequence[int] = TREND_LOOKBACKS_DAYS,
) -> TrendEnsemble:
    """Replay independent long/short close-based Donchian state machines.

    Channel extremes use only the N completed closes preceding the current bar.
    The published reference is long-only; the short machine is the documented
    symmetric research adaptation.
    """
    if not lookbacks or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 2
        for value in lookbacks
    ):
        raise ValueError("lookbacks must contain integers of at least two days")
    validate_candles(
        daily_candles,
        interval_ms=DAILY_INTERVAL_MS,
        require_contiguous=True,
    )
    closes = [float(candle.close) for candle in daily_candles]
    final_timestamp = daily_candles[-1].timestamp_ms if daily_candles else None
    states: list[DonchianModelState] = []

    for lookback in lookbacks:
        direction = 0
        trailing_stop: float | None = None

        for index in range(lookback, len(daily_candles)):
            prior_closes = closes[index - lookback : index]
            upper = max(prior_closes)
            lower = min(prior_closes)
            # The stop update for the next day uses a window including today's close.
            # The stop tested today must remain the value known before today's close.
            current_window = closes[index - lookback + 1 : index + 1]
            current_midpoint = (max(current_window) + min(current_window)) / 2.0
            close = closes[index]

            if direction == 0:
                # A completely flat close channel is not a directional breakout.
                # This prevents stable-price/inactive contracts from alternating into
                # synthetic positions merely because close == upper == lower.
                has_price_range = upper > lower or max(current_window) > min(current_window)
                if has_price_range and close >= upper:
                    direction = 1
                    trailing_stop = current_midpoint
                elif has_price_range and close <= lower:
                    direction = -1
                    trailing_stop = current_midpoint
                continue

            if direction == 1:
                if trailing_stop is None:
                    raise RuntimeError("long Donchian state is missing its trailing stop")
                if close <= trailing_stop:
                    direction = 0
                    trailing_stop = None
                else:
                    # Ratchet only after surviving today's close; effective tomorrow.
                    trailing_stop = max(trailing_stop, current_midpoint)
                continue

            if direction == -1:
                if trailing_stop is None:
                    raise RuntimeError("short Donchian state is missing its trailing stop")
                if close >= trailing_stop:
                    direction = 0
                    trailing_stop = None
                else:
                    # Symmetric short-side adaptation: lower stop only after survival.
                    trailing_stop = min(trailing_stop, current_midpoint)
                continue

            raise RuntimeError("invalid Donchian direction state")

        states.append(
            DonchianModelState(
                lookback_days=lookback,
                direction=direction,
                trailing_stop=trailing_stop,
                last_candle_timestamp_ms=final_timestamp,
            )
        )

    long_votes = sum(state.direction == 1 for state in states)
    short_votes = sum(state.direction == -1 for state in states)
    neutral_votes = len(states) - long_votes - short_votes
    return TrendEnsemble(
        states=tuple(states),
        long_votes=long_votes,
        short_votes=short_votes,
        neutral_votes=neutral_votes,
        processed_through_ms=final_timestamp,
    )


def hourly_return_zscore(
    hourly_candles: Sequence[Candle],
    lookback_returns: int = PULLBACK_LOOKBACK_RETURNS,
) -> float | None:
    """Z-score the latest completed log return against prior completed returns.

    The latest return is excluded from its own mean and sample-standard-deviation
    baseline. Exactly lookback_returns prior returns are required.
    """
    if (
        isinstance(lookback_returns, bool)
        or not isinstance(lookback_returns, int)
        or lookback_returns < 2
    ):
        raise ValueError("lookback_returns must be an integer >= 2")
    validate_candles(
        hourly_candles,
        interval_ms=HOURLY_INTERVAL_MS,
        require_contiguous=True,
    )
    if len(hourly_candles) < lookback_returns + 2:
        return None

    baseline_start = len(hourly_candles) - lookback_returns - 2
    baseline_end = len(hourly_candles) - 1
    baseline = [
        log(
            hourly_candles[index].close
            / hourly_candles[index - 1].close
        )
        for index in range(baseline_start + 1, baseline_end)
    ]
    latest = log(
        hourly_candles[-1].close / hourly_candles[-2].close
    )
    if len(baseline) != lookback_returns:
        raise RuntimeError("hourly z-score baseline length invariant failed")
    average = mean(baseline)
    deviation = stdev(baseline)
    if not isfinite(deviation) or deviation <= 0:
        return None
    result = (latest - average) / deviation
    return result if isfinite(result) else None


def make_pullback_event(
    *,
    symbol: str,
    candle: Candle,
    current_z_score: float | None,
    previous_z_score: float | None,
    long_votes: int,
    short_votes: int,
    quote_turnover_24h_usdt: float | None,
) -> PullbackEvent | None:
    """Create one event on a threshold crossing, not on every extreme bar."""
    if not symbol.strip():
        raise ValueError("symbol is required")
    if current_z_score is None or previous_z_score is None:
        return None
    if not isfinite(current_z_score) or not isfinite(previous_z_score):
        return None
    if quote_turnover_24h_usdt is not None and (
        not isfinite(quote_turnover_24h_usdt) or quote_turnover_24h_usdt < 0
    ):
        raise ValueError("quote turnover must be finite and nonnegative")
    event_timestamp = candle.timestamp_ms + HOURLY_INTERVAL_MS
    expiry_timestamp = (
        event_timestamp + PULLBACK_CONFIRMATION_BARS * HOURLY_INTERVAL_MS
    )

    if (
        long_votes >= TREND_VOTE_THRESHOLD
        and current_z_score <= -PULLBACK_Z_THRESHOLD
        and previous_z_score > -PULLBACK_Z_THRESHOLD
    ):
        return PullbackEvent(
            symbol=symbol,
            direction="long",
            event_timestamp_ms=event_timestamp,
            expiry_timestamp_ms=expiry_timestamp,
            z_score=current_z_score,
            trend_votes=long_votes,
            quote_turnover_24h_usdt=quote_turnover_24h_usdt,
        )
    if (
        short_votes >= TREND_VOTE_THRESHOLD
        and current_z_score >= PULLBACK_Z_THRESHOLD
        and previous_z_score < PULLBACK_Z_THRESHOLD
    ):
        return PullbackEvent(
            symbol=symbol,
            direction="short",
            event_timestamp_ms=event_timestamp,
            expiry_timestamp_ms=expiry_timestamp,
            z_score=current_z_score,
            trend_votes=short_votes,
            quote_turnover_24h_usdt=quote_turnover_24h_usdt,
        )
    return None


def confirm_pullback_event(
    event: PullbackEvent,
    hourly_candles: Sequence[Candle],
    *,
    current_directional_votes: int,
) -> Candidate | None:
    """Confirm during the next four completed hourly bars.

    hourly_candles must include the event candle and every subsequent candle
    in the confirmation window. A confirmation never uses the event candle.
    """
    validate_candles(
        hourly_candles,
        interval_ms=HOURLY_INTERVAL_MS,
        require_contiguous=True,
    )
    if current_directional_votes < TREND_VOTE_THRESHOLD:
        return None
    event_index = next(
        (
            index
            for index, candle in enumerate(hourly_candles)
            if candle.timestamp_ms + HOURLY_INTERVAL_MS == event.event_timestamp_ms
        ),
        None,
    )
    if event_index is None:
        raise ValueError("event candle is missing from confirmation history")

    for index in range(event_index + 1, len(hourly_candles)):
        candle = hourly_candles[index]
        confirmation_timestamp = candle.timestamp_ms + HOURLY_INTERVAL_MS
        if confirmation_timestamp > event.expiry_timestamp_ms:
            break
        previous = hourly_candles[index - 1]
        confirmed = (
            candle.close > previous.high
            if event.direction == "long"
            else candle.close < previous.low
        )
        if confirmed:
            return Candidate(
                symbol=event.symbol,
                direction=event.direction,
                event_timestamp_ms=event.event_timestamp_ms,
                confirmation_timestamp_ms=confirmation_timestamp,
                expiry_timestamp_ms=event.expiry_timestamp_ms,
                z_score=event.z_score,
                trend_votes=current_directional_votes,
                quote_turnover_24h_usdt=event.quote_turnover_24h_usdt,
            )
    return None
