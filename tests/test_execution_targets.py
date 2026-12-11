from decimal import Decimal

import pytest

from relative_trend.execution import simulate_pair_entry_targets
from relative_trend.models import BookLevel, BookSnapshot


def test_inverse_vol_sizing_accepts_different_leg_notionals():
    now_ms = 1_800_000_000_000
    long_book = BookSnapshot(
        symbol="AAAUSDT",
        timestamp_ms=now_ms - 100,
        bids=(BookLevel(Decimal("99.9"), Decimal("2")),),
        asks=(BookLevel(Decimal("100.1"), Decimal("2")),),
        quantity_unit="base_coin",
    )
    short_book = BookSnapshot(
        symbol="BBBUSDT",
        timestamp_ms=now_ms - 200,
        bids=(BookLevel(Decimal("9.9"), Decimal("100")),),
        asks=(BookLevel(Decimal("10.1"), Decimal("100")),),
        quantity_unit="base_coin",
    )
    long_fill, short_fill = simulate_pair_entry_targets(
        long_book,
        short_book,
        now_ms=now_ms,
        long_target_notional_usdt="100",
        short_target_notional_usdt="20",
        long_size_multiplier="0.001",
        short_size_multiplier="0.01",
        long_min_trade_num="0.001",
        short_min_trade_num="0.01",
        long_min_trade_usdt="5",
        short_min_trade_usdt="5",
        long_max_market_order_qty="100",
        short_max_market_order_qty="1000",
        long_taker_fee_rate="0.001",
        short_taker_fee_rate="0.001",
        max_notional_mismatch=None,
    )
    assert long_fill.fully_filled and short_fill.fully_filled
    assert long_fill.notional_usdt > short_fill.notional_usdt
    assert long_fill.fee_usdt == long_fill.notional_usdt * Decimal("0.001")


def test_pair_entry_refuses_unverified_depth_quantity_units():
    now_ms = 1_800_000_000_000
    long_book = BookSnapshot(
        symbol="AAAUSDT",
        timestamp_ms=now_ms - 100,
        bids=(BookLevel(Decimal("99.9"), Decimal("2")),),
        asks=(BookLevel(Decimal("100.1"), Decimal("2")),),
        quantity_unit="unverified",
    )
    short_book = BookSnapshot(
        symbol="BBBUSDT",
        timestamp_ms=now_ms - 100,
        bids=(BookLevel(Decimal("9.9"), Decimal("100")),),
        asks=(BookLevel(Decimal("10.1"), Decimal("100")),),
        quantity_unit="base_coin",
    )
    with pytest.raises(ValueError, match="quantity unit"):
        simulate_pair_entry_targets(
            long_book,
            short_book,
            now_ms=now_ms,
            long_target_notional_usdt="50",
            short_target_notional_usdt="50",
            long_size_multiplier="0.001",
            short_size_multiplier="0.01",
            long_min_trade_num="0.001",
            short_min_trade_num="0.01",
            long_min_trade_usdt="5",
            short_min_trade_usdt="5",
            long_max_market_order_qty="100",
            short_max_market_order_qty="1000",
            long_taker_fee_rate="0.001",
            short_taker_fee_rate="0.001",
        )
