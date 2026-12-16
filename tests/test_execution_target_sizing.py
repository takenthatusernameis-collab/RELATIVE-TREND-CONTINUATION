"""Regression tests for sizing fills against actual executable book depth."""

from decimal import Decimal

import pytest

from relative_trend.execution import (
    simulate_pair_entry,
    simulate_pair_entry_targets,
)
from relative_trend.models import BookLevel, BookSnapshot

NOW_MS = 1_000_000
TARGET = Decimal("50")


def _book(
    symbol: str,
    *,
    bids: tuple[tuple[str, str], ...],
    asks: tuple[tuple[str, str], ...],
) -> BookSnapshot:
    return BookSnapshot(
        symbol=symbol,
        timestamp_ms=NOW_MS,
        bids=tuple(
            BookLevel(Decimal(price), Decimal(quantity))
            for price, quantity in bids
        ),
        asks=tuple(
            BookLevel(Decimal(price), Decimal(quantity))
            for price, quantity in asks
        ),
        quantity_unit="base_coin",
        received_timestamp_ms=NOW_MS,
    )


def _wide_spread_pair() -> tuple[BookSnapshot, BookSnapshot]:
    # The midpoint-based sizing previously bought above its target and sold
    # below its target, producing more than 1% pair-notional mismatch.
    long_book = _book(
        "LONGUSDT",
        bids=(("99", "2"),),
        asks=(("101", "2"),),
    )
    short_book = _book(
        "SHORTUSDT",
        bids=(("98.5", "2"),),
        asks=(("99.5", "2"),),
    )
    return long_book, short_book


def _simulate_targets(
    long_book: BookSnapshot,
    short_book: BookSnapshot,
    *,
    long_step: str = "0.001",
    short_step: str = "0.001",
) -> tuple:
    return simulate_pair_entry_targets(
        long_book,
        short_book,
        now_ms=NOW_MS,
        long_target_notional_usdt=TARGET,
        short_target_notional_usdt=TARGET,
        long_size_multiplier=long_step,
        short_size_multiplier=short_step,
        long_min_trade_num=long_step,
        short_min_trade_num=short_step,
        long_min_trade_usdt="5",
        short_min_trade_usdt="5",
        long_max_market_order_qty="1000",
        short_max_market_order_qty="1000",
        long_taker_fee_rate="0.0006",
        short_taker_fee_rate="0.0006",
        max_notional_mismatch=Decimal("0.01"),
    )


def test_equal_exposure_targets_use_executable_side_notional() -> None:
    long_book, short_book = _wide_spread_pair()

    long_fill, short_fill = _simulate_targets(long_book, short_book)

    mismatch = abs(long_fill.notional_usdt - short_fill.notional_usdt) / max(
        long_fill.notional_usdt, short_fill.notional_usdt
    )
    assert long_fill.fully_filled
    assert short_fill.fully_filled
    assert long_fill.notional_usdt <= TARGET
    assert short_fill.notional_usdt <= TARGET
    assert mismatch <= Decimal("0.01")
    assert abs(long_fill.notional_usdt - TARGET) < Decimal("0.1")
    assert abs(short_fill.notional_usdt - TARGET) < Decimal("0.1")


def test_sizing_accounts_for_multiple_executable_depth_levels() -> None:
    long_book = _book(
        "LONGUSDT",
        bids=(("100", "3"),),
        asks=(("101", "0.2"), ("102", "2")),
    )
    short_book = _book(
        "SHORTUSDT",
        bids=(("99", "0.3"), ("98", "2")),
        asks=(("100", "3"),),
    )

    long_fill, short_fill = _simulate_targets(long_book, short_book)

    assert long_fill.base_quantity == Decimal("0.492")
    assert short_fill.base_quantity == Decimal("0.507")
    assert long_fill.notional_usdt == Decimal("49.984")
    assert short_fill.notional_usdt == Decimal("49.986")


def test_insufficient_book_depth_still_blocks_pair_entry() -> None:
    long_book = _book(
        "LONGUSDT",
        bids=(("100", "2"),),
        asks=(("101", "0.1"),),
    )
    _, short_book = _wide_spread_pair()

    with pytest.raises(ValueError, match="insufficient executable depth"):
        _simulate_targets(long_book, short_book)


def test_coarse_contract_increment_does_not_bypass_mismatch_guard() -> None:
    long_book, short_book = _wide_spread_pair()

    with pytest.raises(ValueError, match="exceed mismatch tolerance"):
        _simulate_targets(
            long_book,
            short_book,
            long_step="0.1",
            short_step="0.1",
        )


def test_legacy_equal_target_entry_uses_same_execution_aware_sizing() -> None:
    long_book, short_book = _wide_spread_pair()

    long_fill, short_fill = simulate_pair_entry(
        long_book,
        short_book,
        now_ms=NOW_MS,
        target_notional_usdt=TARGET,
        long_size_multiplier="0.001",
        short_size_multiplier="0.001",
        long_min_trade_num="0.001",
        short_min_trade_num="0.001",
        long_min_trade_usdt="5",
        short_min_trade_usdt="5",
        long_max_market_order_qty="1000",
        short_max_market_order_qty="1000",
        long_taker_fee_rate="0.0006",
        short_taker_fee_rate="0.0006",
    )

    mismatch = abs(long_fill.notional_usdt - short_fill.notional_usdt) / max(
        long_fill.notional_usdt, short_fill.notional_usdt
    )
    assert mismatch <= Decimal("0.01")
