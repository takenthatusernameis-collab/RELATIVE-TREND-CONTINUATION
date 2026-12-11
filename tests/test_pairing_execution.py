from __future__ import annotations

from decimal import Decimal

import pytest

from relative_trend.execution import (
    funding_cashflow_usdt,
    needs_rebalance,
    risk_matched_inverse_vol_weights,
    simulate_pair_entry,
    walk_book,
)
from relative_trend.models import (
    BookLevel,
    BookSnapshot,
    Candidate,
)
from relative_trend.pairing import (
    discard_expired_candidates,
    select_candidate_pair,
)


def candidate(
    symbol: str,
    direction: str,
    event_ms: int,
    votes: int,
    *,
    expiry_ms: int | None = None,
    turnover: float | None = 1_000_000,
) -> Candidate:
    return Candidate(
        symbol=symbol,
        direction=direction,
        event_timestamp_ms=event_ms,
        confirmation_timestamp_ms=event_ms + 60_000,
        expiry_timestamp_ms=expiry_ms or event_ms + 4 * 3_600_000,
        z_score=-1.1 if direction == "long" else 1.1,
        trend_votes=votes,
        quote_turnover_24h_usdt=turnover,
    )


def test_pairing_does_not_require_synchronised_events() -> None:
    now = 1_700_000_000_000
    long = candidate("AAAUSDT", "long", now - 3 * 3_600_000, 7)
    short = candidate("BBBUSDT", "short", now - 3_600_000, 6)
    pair = select_candidate_pair(
        [long], [short], now_ms=now,
        current_long_votes={"AAAUSDT": 7},
        current_short_votes={"BBBUSDT": 6},
    )
    assert pair is not None
    assert pair.event_gap_ms == 2 * 3_600_000


def test_pairing_rejects_same_symbol_and_expired_candidate() -> None:
    now = 1_700_000_000_000
    long = candidate("AAAUSDT", "long", now - 6 * 3_600_000, 7)
    same_symbol_short = candidate("AAAUSDT", "short", now - 5 * 3_600_000, 7)
    fresh_short = candidate("BBBUSDT", "short", now - 5 * 3_600_000, 7)
    votes = {"AAAUSDT": 7, "BBBUSDT": 7}
    assert select_candidate_pair(
        [long], [same_symbol_short], now_ms=now,
        current_long_votes=votes, current_short_votes=votes,
    ) is None
    assert select_candidate_pair(
        [long], [fresh_short], now_ms=now,
        current_long_votes=votes, current_short_votes=votes,
    ) is None


def test_pair_ranking_prefers_stronger_weaker_leg_then_smallest_gap() -> None:
    now = 1_700_000_000_000
    longs = [
        candidate("AAAUSDT", "long", now - 3_600_000, 8),
        candidate("CCCUSDT", "long", now - 3_600_000, 6),
    ]
    shorts = [
        candidate("BBBUSDT", "short", now - 1_800_000, 7),
        candidate("DDDUSDT", "short", now - 1_800_000, 5),
    ]
    pair = select_candidate_pair(
        longs, shorts, now_ms=now,
        current_long_votes={"AAAUSDT": 8, "CCCUSDT": 6},
        current_short_votes={"BBBUSDT": 7, "DDDUSDT": 5},
    )
    assert pair is not None
    assert pair.long_candidate.symbol == "AAAUSDT"
    assert pair.short_candidate.symbol == "BBBUSDT"


def test_current_trend_votes_can_invalidate_candidate() -> None:
    now = 1_700_000_000_000
    long = candidate("AAAUSDT", "long", now - 1_000_000, 8)
    short = candidate("BBBUSDT", "short", now - 900_000, 8)
    pair = select_candidate_pair(
        [long],
        [short],
        now_ms=now,
        current_long_votes={"AAAUSDT": 4},
        current_short_votes={"BBBUSDT": 8},
    )
    assert pair is None


def test_candidate_expiry_boundary_is_inclusive() -> None:
    now = 1_700_000_000_000
    expires = now + 10_000
    item = candidate("AAAUSDT", "long", now, 6, expiry_ms=expires)
    active, expired = discard_expired_candidates([item], now_ms=expires)
    assert active == [item]
    assert expired == []
    active, expired = discard_expired_candidates([item], now_ms=expires + 1)
    assert active == []
    assert expired == [item]


def book(
    symbol: str,
    *,
    timestamp_ms: int,
    bid: str,
    ask: str,
    quantity: str = "10",
    received_timestamp_ms: int | None = None,
) -> BookSnapshot:
    return BookSnapshot(
        symbol=symbol,
        timestamp_ms=timestamp_ms,
        bids=(BookLevel(Decimal(bid), Decimal(quantity)),),
        asks=(BookLevel(Decimal(ask), Decimal(quantity)),),
        quantity_unit="base_coin",
        received_timestamp_ms=received_timestamp_ms,
    )


def pair_fill(
    long_book: BookSnapshot,
    short_book: BookSnapshot,
    now: int,
):
    return simulate_pair_entry(
        long_book,
        short_book,
        now_ms=now,
        target_notional_usdt=Decimal("50"),
        long_size_multiplier=Decimal("0.001"),
        short_size_multiplier=Decimal("0.001"),
        long_min_trade_num=Decimal("0.001"),
        short_min_trade_num=Decimal("0.001"),
        long_min_trade_usdt=Decimal("5"),
        short_min_trade_usdt=Decimal("5"),
        long_max_market_order_qty=Decimal("100"),
        short_max_market_order_qty=Decimal("100"),
        long_taker_fee_rate=Decimal("0.0006"),
        short_taker_fee_rate=Decimal("0.0006"),
    )


def test_pair_entry_walks_both_books_and_charges_taker_fees() -> None:
    now = 1_700_000_000_000
    long_book = book("AAAUSDT", timestamp_ms=now - 500, bid="100.0", ask="100.1")
    short_book = book("BBBUSDT", timestamp_ms=now - 1_000, bid="49.9", ask="50.0")
    long_fill, short_fill = pair_fill(long_book, short_book, now)
    assert long_fill.fully_filled and short_fill.fully_filled
    assert long_fill.side == "buy"
    assert short_fill.side == "sell"
    assert long_fill.fee_usdt > 0
    assert short_fill.fee_usdt > 0
    assert abs(long_fill.notional_usdt - short_fill.notional_usdt) / max(
        long_fill.notional_usdt, short_fill.notional_usdt
    ) <= Decimal("0.01")


def test_pair_entry_rejects_stale_or_skewed_books() -> None:
    now = 1_700_000_000_000
    long_book = book("AAAUSDT", timestamp_ms=now - 11_000, bid="100", ask="100.1")
    short_book = book("BBBUSDT", timestamp_ms=now - 1_000, bid="49.9", ask="50")
    with pytest.raises(ValueError, match="stale or future"):
        pair_fill(long_book, short_book, now)


def test_pair_entry_accepts_small_exchange_clock_lead_at_local_receipt() -> None:
    local_now = 1_700_000_000_000
    long_book = book(
        "AAAUSDT",
        timestamp_ms=local_now + 1_500,
        received_timestamp_ms=local_now + 1_000,
        bid="100",
        ask="100.1",
    )
    short_book = book(
        "BBBUSDT",
        timestamp_ms=local_now + 500,
        received_timestamp_ms=local_now + 1_000,
        bid="49.9",
        ask="50",
    )

    long_fill, short_fill = pair_fill(long_book, short_book, local_now)

    assert long_fill.fully_filled and short_fill.fully_filled


def test_pair_entry_rejects_exchange_clock_lead_beyond_tolerance() -> None:
    local_now = 1_700_000_000_000
    long_book = book(
        "AAAUSDT",
        timestamp_ms=local_now + 6_000,
        received_timestamp_ms=local_now + 500,
        bid="100",
        ask="100.1",
    )
    short_book = book(
        "BBBUSDT",
        timestamp_ms=local_now + 5_500,
        received_timestamp_ms=local_now + 500,
        bid="49.9",
        ask="50",
    )

    with pytest.raises(ValueError, match="clock-skew tolerance"):
        pair_fill(long_book, short_book, local_now)


def test_pair_entry_rejects_insufficient_depth_on_either_leg() -> None:
    now = 1_700_000_000_000
    long_book = book("AAAUSDT", timestamp_ms=now - 500, bid="100", ask="100.1", quantity="0.1")
    short_book = book("BBBUSDT", timestamp_ms=now - 500, bid="49.9", ask="50")
    with pytest.raises(ValueError, match="both legs must be fully fillable"):
        pair_fill(long_book, short_book, now)


def test_walk_book_rejects_unsorted_depth() -> None:
    now = 1_700_000_000_000
    bad = BookSnapshot(
        symbol="AAAUSDT",
        timestamp_ms=now,
        bids=(
            BookLevel(Decimal("99"), Decimal("1")),
            BookLevel(Decimal("100"), Decimal("1")),
        ),
        asks=(BookLevel(Decimal("101"), Decimal("1")),),
    )
    with pytest.raises(ValueError, match="sorted from highest"):
        walk_book(
            bad,
            side="sell",
            base_quantity=Decimal("0.1"),
            taker_fee_rate=Decimal("0.001"),
        )


def test_funding_cashflow_sign_is_symmetric() -> None:
    long_cash = funding_cashflow_usdt(
        direction="long",
        position_notional_usdt="50",
        settled_funding_rate="0.001",
    )
    short_cash = funding_cashflow_usdt(
        direction="short",
        position_notional_usdt="50",
        settled_funding_rate="0.001",
    )
    assert long_cash == Decimal("-0.050")
    assert short_cash == Decimal("0.050")


def test_twenty_percent_rebalance_band_is_relative_to_target() -> None:
    assert not needs_rebalance("119.99", "100")
    assert needs_rebalance("120", "100")
    assert needs_rebalance("80", "100")
    assert not needs_rebalance("100", "100")


def test_inverse_vol_weights_match_equal_path_variance_without_cap() -> None:
    result = risk_matched_inverse_vol_weights(
        long_volatility=0.02,
        short_volatility=0.03,
        covariance=0.0002,
        nav_usdt=100,
        max_gross_leverage=2,
    )
    assert result.risk_matched
    assert abs(result.achieved_variance - result.target_variance) < 1e-12
    assert result.gross_leverage <= 2


def test_inverse_vol_cap_reports_unmatched_risk() -> None:
    result = risk_matched_inverse_vol_weights(
        long_volatility=0.02,
        short_volatility=0.03,
        covariance=0.0002,
        nav_usdt=100,
        max_gross_leverage=1.0,
    )
    assert not result.risk_matched
    assert result.gross_leverage == pytest.approx(1.0)
    assert result.achieved_variance < result.target_variance
