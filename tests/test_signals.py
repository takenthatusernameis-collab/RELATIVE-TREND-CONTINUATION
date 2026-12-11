from __future__ import annotations

import math

import pytest

from relative_trend.models import Candle
from relative_trend.signals import (
    DAILY_INTERVAL_MS,
    HOURLY_INTERVAL_MS,
    TREND_LOOKBACKS_DAYS,
    confirm_pullback_event,
    hourly_return_zscore,
    make_pullback_event,
    replay_donchian_ensemble,
    validate_candles,
)
from tests.conftest import candles_from_closes


def test_default_trend_lookbacks_are_frozen() -> None:
    assert TREND_LOOKBACKS_DAYS == (5, 10, 20, 30, 60, 90, 150, 250, 360)


def test_donchian_long_state_enters_and_ratchets_stop() -> None:
    closes = [1, 2, 3, 4, 5, 6, 5.2, 4.1]
    result = replay_donchian_ensemble(
        candles_from_closes(closes, interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(5,),
    )
    state = result.states[0]
    assert state.direction == 0
    assert state.trailing_stop is None


def test_donchian_short_state_enters_and_ratchets_stop() -> None:
    closes = [6, 5, 4, 3, 2, 1, 1.8, 3.2]
    result = replay_donchian_ensemble(
        candles_from_closes(closes, interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(5,),
    )
    state = result.states[0]
    assert state.direction == 0
    assert state.trailing_stop is None



def test_long_stop_is_raised_only_after_surviving_the_current_close() -> None:
    closes = [10.0, 10.0, 12.0, 11.2]
    result = replay_donchian_ensemble(
        candles_from_closes(closes, interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    state = result.states[0]
    assert state.direction == 1
    assert state.trailing_stop == pytest.approx(11.6)

    next_result = replay_donchian_ensemble(
        candles_from_closes([*closes, 11.5], interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    assert next_result.states[0].direction == 0


def test_short_stop_is_lowered_only_after_surviving_the_current_close() -> None:
    closes = [12.0, 12.0, 10.0, 10.8]
    result = replay_donchian_ensemble(
        candles_from_closes(closes, interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    state = result.states[0]
    assert state.direction == -1
    assert state.trailing_stop == pytest.approx(10.4)

    next_result = replay_donchian_ensemble(
        candles_from_closes([*closes, 10.5], interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    assert next_result.states[0].direction == 0


def test_flat_close_channel_does_not_create_spurious_breakouts() -> None:
    result = replay_donchian_ensemble(
        candles_from_closes([10.0] * 20, interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(5,),
    )
    assert result.long_votes == 0
    assert result.short_votes == 0
    assert result.neutral_votes == 1



def test_price_breakout_after_flat_lookback_is_not_suppressed() -> None:
    result = replay_donchian_ensemble(
        candles_from_closes([10.0, 10.0, 11.0], interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    assert result.long_votes == 1

def test_touch_of_a_non_flat_prior_donchian_boundary_counts_as_breakout() -> None:
    long_result = replay_donchian_ensemble(
        candles_from_closes([10.0, 12.0, 11.0, 12.0], interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    assert long_result.long_votes == 1

    short_result = replay_donchian_ensemble(
        candles_from_closes([12.0, 10.0, 11.0, 10.0], interval_ms=DAILY_INTERVAL_MS),
        lookbacks=(2,),
    )
    assert short_result.short_votes == 1

def test_nine_trend_models_can_become_long() -> None:
    closes = [100.0 + index for index in range(400)]
    result = replay_donchian_ensemble(
        candles_from_closes(closes, interval_ms=DAILY_INTERVAL_MS)
    )
    assert result.long_votes == 9
    assert result.short_votes == 0
    assert result.long_eligible
    assert not result.short_eligible


def test_incomplete_history_models_remain_neutral_in_fixed_denominator() -> None:
    closes = [100.0 + index for index in range(100)]
    result = replay_donchian_ensemble(
        candles_from_closes(closes, interval_ms=DAILY_INTERVAL_MS)
    )
    assert len(result.states) == 9
    assert result.long_votes <= 6
    assert result.neutral_votes > 0


def test_daily_candle_gap_fails_closed() -> None:
    candles = candles_from_closes(
        [100, 101, 102, 103],
        interval_ms=DAILY_INTERVAL_MS,
    )
    broken = [candles[0], candles[1], candles[3]]
    with pytest.raises(ValueError, match="missing or irregular"):
        validate_candles(
            broken,
            interval_ms=DAILY_INTERVAL_MS,
            require_contiguous=True,
        )


def test_hourly_zscore_excludes_latest_return_from_baseline() -> None:
    returns = [0.001 if index % 2 == 0 else -0.001 for index in range(2160)]
    returns.append(-0.02)
    closes = [100.0]
    for value in returns:
        closes.append(closes[-1] * math.exp(value))
    candles = candles_from_closes(closes, interval_ms=HOURLY_INTERVAL_MS)
    z_score = hourly_return_zscore(candles, lookback_returns=2160)
    assert z_score is not None
    assert z_score < -5.0


def test_hourly_zscore_requires_full_lookback() -> None:
    candles = candles_from_closes(
        [100.0 + index * 0.01 for index in range(2161)],
        interval_ms=HOURLY_INTERVAL_MS,
    )
    assert hourly_return_zscore(candles, lookback_returns=2160) is None


def test_hourly_zscore_returns_none_for_zero_volatility() -> None:
    candles = candles_from_closes(
        [100.0] * 2162,
        interval_ms=HOURLY_INTERVAL_MS,
    )
    assert hourly_return_zscore(candles, lookback_returns=2160) is None


def test_pullback_event_is_a_threshold_crossing() -> None:
    candle = Candle(
        timestamp_ms=1_700_000_000_000,
        open=100,
        high=101,
        low=98,
        close=99,
    )
    event = make_pullback_event(
        symbol="AAAUSDT",
        candle=candle,
        current_z_score=-1.2,
        previous_z_score=-0.8,
        long_votes=6,
        short_votes=0,
        quote_turnover_24h_usdt=2_000_000,
    )
    assert event is not None
    assert event.direction == "long"
    assert event.expiry_timestamp_ms - event.event_timestamp_ms == 4 * HOURLY_INTERVAL_MS

    repeated_extreme = make_pullback_event(
        symbol="AAAUSDT",
        candle=candle,
        current_z_score=-1.5,
        previous_z_score=-1.2,
        long_votes=6,
        short_votes=0,
        quote_turnover_24h_usdt=2_000_000,
    )
    assert repeated_extreme is None


def test_confirmation_uses_a_later_completed_hourly_candle() -> None:
    event_candles = candles_from_closes(
        [100, 100],
        interval_ms=HOURLY_INTERVAL_MS,
    )
    event_candle = Candle(
        timestamp_ms=event_candles[0].timestamp_ms,
        open=100,
        high=101,
        low=98,
        close=99,
    )
    confirm_candle = Candle(
        timestamp_ms=event_candles[1].timestamp_ms,
        open=99,
        high=103,
        low=99,
        close=102,
    )
    event = make_pullback_event(
        symbol="AAAUSDT",
        candle=event_candle,
        current_z_score=-1.3,
        previous_z_score=-0.2,
        long_votes=7,
        short_votes=0,
        quote_turnover_24h_usdt=500_000,
    )
    assert event is not None
    candidate = confirm_pullback_event(
        event,
        [event_candle, confirm_candle],
        current_directional_votes=6,
    )
    assert candidate is not None
    assert candidate.confirmation_timestamp_ms == (
        confirm_candle.timestamp_ms + HOURLY_INTERVAL_MS
    )


def test_confirmation_after_expiry_is_rejected() -> None:
    start = 1_700_000_000_000
    event_candle = Candle(start, 100, 101, 98, 99)
    later = [
        Candle(start + offset * HOURLY_INTERVAL_MS, 100, 101, 99, 100)
        for offset in range(1, 6)
    ]
    later[-1] = Candle(
        later[-1].timestamp_ms,
        100,
        104,
        100,
        103,
    )
    event = make_pullback_event(
        symbol="AAAUSDT",
        candle=event_candle,
        current_z_score=-1.3,
        previous_z_score=-0.2,
        long_votes=7,
        short_votes=0,
        quote_turnover_24h_usdt=None,
    )
    assert event is not None
    assert confirm_pullback_event(
        event,
        [event_candle, *later],
        current_directional_votes=6,
    ) is None


def test_confirmation_is_cancelled_when_trend_majority_is_lost() -> None:
    start = 1_700_000_000_000
    event_candle = Candle(start, 100, 101, 98, 99)
    confirm_candle = Candle(start + HOURLY_INTERVAL_MS, 99, 103, 99, 102)
    event = make_pullback_event(
        symbol="AAAUSDT",
        candle=event_candle,
        current_z_score=-1.3,
        previous_z_score=0.0,
        long_votes=6,
        short_votes=0,
        quote_turnover_24h_usdt=None,
    )
    assert event is not None
    assert confirm_pullback_event(
        event,
        [event_candle, confirm_candle],
        current_directional_votes=4,
    ) is None
