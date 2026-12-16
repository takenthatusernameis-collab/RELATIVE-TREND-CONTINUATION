"""Deterministic paper execution, portfolio sizing and cash-flow calculations."""
from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from math import isfinite, sqrt
from typing import Literal

from .models import (
    BookSnapshot,
    Fill,
    RiskMatchedWeights,
)

ZERO = Decimal("0")
ONE = Decimal("1")
BPS = Decimal("10000")


def _decimal(value: Decimal | str | int | float) -> Decimal:
    result = value if isinstance(value, Decimal) else Decimal(str(value))
    if not result.is_finite():
        raise ValueError("numeric input must be finite")
    return result


def round_quantity_down(
    quantity: Decimal | str | float,
    size_multiplier: Decimal | str | float,
) -> Decimal:
    amount = _decimal(quantity)
    step = _decimal(size_multiplier)
    if amount <= ZERO or step <= ZERO:
        raise ValueError("quantity and size multiplier must be positive")
    return (amount / step).to_integral_value(rounding=ROUND_DOWN) * step


def _quantity_for_target_notional(
    book: BookSnapshot,
    *,
    side: Literal["buy", "sell"],
    target_notional_usdt: Decimal | str | float,
    size_multiplier: Decimal | str | float,
) -> Decimal:
    """Size a marketable quantity against the executable side of the book.

    The returned quantity is rounded down to the contract increment. Unlike
    sizing from the mid-price, this accounts for the spread and every visible
    depth level that the simulated market order will actually consume.
    """
    target = _decimal(target_notional_usdt)
    if target <= ZERO:
        raise ValueError("target notional must be positive")
    if side not in ("buy", "sell"):
        raise ValueError("side must be buy or sell")

    levels = book.asks if side == "buy" else book.bids
    remaining_notional = target
    raw_quantity = ZERO
    for level in levels:
        level_notional = level.price * level.base_quantity
        take_notional = min(remaining_notional, level_notional)
        raw_quantity += take_notional / level.price
        remaining_notional -= take_notional
        if remaining_notional <= ZERO:
            break

    if remaining_notional > ZERO:
        available = target - remaining_notional
        raise ValueError(
            f"{side} order book has insufficient executable depth for target notional "
            f"(requested={target} USDT, available={available} USDT)"
        )

    quantity = round_quantity_down(raw_quantity, size_multiplier)
    if quantity <= ZERO:
        raise ValueError(
            f"{side} target notional rounds below one contract quantity increment"
        )
    return quantity


def _validate_book(book: BookSnapshot) -> None:
    if book.timestamp_ms <= 0 or not book.symbol.strip():
        raise ValueError("book symbol and timestamp are required")
    if not book.bids or not book.asks:
        raise ValueError("both sides of the order book are required")
    for levels, side in ((book.bids, "bids"), (book.asks, "asks")):
        for level in levels:
            if level.price <= ZERO or level.base_quantity <= ZERO:
                raise ValueError(f"{side} levels must have positive price and quantity")
        prices = [level.price for level in levels]
        if side == "bids" and prices != sorted(prices, reverse=True):
            raise ValueError("bid levels must be sorted from highest to lowest")
        if side == "asks" and prices != sorted(prices):
            raise ValueError("ask levels must be sorted from lowest to highest")
    if book.bids[0].price >= book.asks[0].price:
        raise ValueError("order book is crossed or locked")


def walk_book(
    book: BookSnapshot,
    *,
    side: Literal["buy", "sell"],
    base_quantity: Decimal | str | float,
    taker_fee_rate: Decimal | str | float,
) -> Fill:
    """Walk visible base-quantity depth and calculate taker VWAP and fee."""
    _validate_book(book)
    requested = _decimal(base_quantity)
    fee_rate = _decimal(taker_fee_rate)
    if requested <= ZERO:
        raise ValueError("requested base quantity must be positive")
    if fee_rate < ZERO or fee_rate >= ONE:
        raise ValueError("taker fee rate must be in [0, 1)")
    if side not in ("buy", "sell"):
        raise ValueError("side must be buy or sell")

    levels = book.asks if side == "buy" else book.bids
    remaining = requested
    total_quantity = ZERO
    total_notional = ZERO
    for level in levels:
        take = min(remaining, level.base_quantity)
        if take <= ZERO:
            continue
        total_quantity += take
        total_notional += take * level.price
        remaining -= take
        if remaining == ZERO:
            break

    fully_filled = remaining == ZERO
    if total_quantity == ZERO:
        raise ValueError("order book has no executable quantity")
    vwap = total_notional / total_quantity
    fee = total_notional * fee_rate
    mid = (book.bids[0].price + book.asks[0].price) / Decimal("2")
    slippage = (
        (vwap - mid) / mid
        if side == "buy"
        else (mid - vwap) / mid
    )
    return Fill(
        side=side,
        base_quantity=total_quantity,
        vwap=vwap,
        notional_usdt=total_notional,
        fee_usdt=fee,
        slippage_bps=slippage * BPS,
        fully_filled=fully_filled,
    )


def validate_pair_books(
    long_book: BookSnapshot,
    short_book: BookSnapshot,
    *,
    now_ms: int,
    max_age_ms: int = 10_000,
    max_skew_ms: int = 5_000,
    max_future_skew_ms: int = 5_000,
) -> None:
    _validate_book(long_book)
    _validate_book(short_book)
    if long_book.quantity_unit != "base_coin" or short_book.quantity_unit != "base_coin":
        raise ValueError(
            "Bitget USDT-FUTURES depth quantity unit is not mapped to base coin"
        )
    if long_book.symbol == short_book.symbol:
        raise ValueError("long and short instruments must differ")
    for book in (long_book, short_book):
        received_at = (
            book.received_timestamp_ms
            if book.received_timestamp_ms is not None
            else now_ms
        )
        age = received_at - book.timestamp_ms
        if age < -max_future_skew_ms or age > max_age_ms:
            raise ValueError(
                "order book is stale or future-dated beyond the allowed "
                f"clock-skew tolerance (age_ms={age})"
            )
    if abs(long_book.timestamp_ms - short_book.timestamp_ms) > max_skew_ms:
        raise ValueError("cross-leg order-book timestamp skew exceeds limit")


def simulate_pair_entry(
    long_book: BookSnapshot,
    short_book: BookSnapshot,
    *,
    now_ms: int,
    target_notional_usdt: Decimal | str | float,
    long_size_multiplier: Decimal | str | float,
    short_size_multiplier: Decimal | str | float,
    long_min_trade_num: Decimal | str | float,
    short_min_trade_num: Decimal | str | float,
    long_min_trade_usdt: Decimal | str | float,
    short_min_trade_usdt: Decimal | str | float,
    long_max_market_order_qty: Decimal | str | float,
    short_max_market_order_qty: Decimal | str | float,
    long_taker_fee_rate: Decimal | str | float,
    short_taker_fee_rate: Decimal | str | float,
    max_notional_mismatch: Decimal | str | float = Decimal("0.01"),
) -> tuple[Fill, Fill]:
    """Simulate both legs or raise; no one-legged or partial pair is booked."""
    validate_pair_books(long_book, short_book, now_ms=now_ms)
    target = _decimal(target_notional_usdt)
    mismatch_limit = _decimal(max_notional_mismatch)
    if target <= ZERO or mismatch_limit < ZERO or mismatch_limit >= ONE:
        raise ValueError("invalid target notional or mismatch tolerance")

    long_qty = _quantity_for_target_notional(
        long_book,
        side="buy",
        target_notional_usdt=target,
        size_multiplier=long_size_multiplier,
    )
    short_qty = _quantity_for_target_notional(
        short_book,
        side="sell",
        target_notional_usdt=target,
        size_multiplier=short_size_multiplier,
    )

    long_min_qty = _decimal(long_min_trade_num)
    short_min_qty = _decimal(short_min_trade_num)
    long_min_usdt = _decimal(long_min_trade_usdt)
    short_min_usdt = _decimal(short_min_trade_usdt)
    long_max_qty = _decimal(long_max_market_order_qty)
    short_max_qty = _decimal(short_max_market_order_qty)
    if long_qty < long_min_qty:
        raise ValueError("long leg is below Bitget's minimum quantity")
    if short_qty < short_min_qty:
        raise ValueError("short leg is below Bitget's minimum quantity")
    if long_max_qty > ZERO and long_qty > long_max_qty:
        raise ValueError("long leg exceeds Bitget's maximum market-order quantity")
    if short_max_qty > ZERO and short_qty > short_max_qty:
        raise ValueError("short leg exceeds Bitget's maximum market-order quantity")

    long_fill = walk_book(
        long_book,
        side="buy",
        base_quantity=long_qty,
        taker_fee_rate=long_taker_fee_rate,
    )
    short_fill = walk_book(
        short_book,
        side="sell",
        base_quantity=short_qty,
        taker_fee_rate=short_taker_fee_rate,
    )
    if not long_fill.fully_filled or not short_fill.fully_filled:
        raise ValueError("both legs must be fully fillable; pair entry rejected")
    if long_fill.notional_usdt < long_min_usdt:
        raise ValueError("long leg's executable notional is below Bitget's minimum")
    if short_fill.notional_usdt < short_min_usdt:
        raise ValueError("short leg's executable notional is below Bitget's minimum")
    maximum = max(long_fill.notional_usdt, short_fill.notional_usdt)
    mismatch = abs(long_fill.notional_usdt - short_fill.notional_usdt) / maximum
    if mismatch > mismatch_limit:
        raise ValueError(
            "executable pair notionals exceed mismatch tolerance "
            f"(long={long_fill.notional_usdt} USDT, "
            f"short={short_fill.notional_usdt} USDT, "
            f"mismatch={mismatch:.4%}, limit={mismatch_limit:.4%})"
        )
    return long_fill, short_fill


def needs_rebalance(
    actual_notional: Decimal | str | float,
    target_notional: Decimal | str | float,
    *,
    threshold: Decimal | str | float = Decimal("0.20"),
) -> bool:
    actual = abs(_decimal(actual_notional))
    target = abs(_decimal(target_notional))
    band = _decimal(threshold)
    if target <= ZERO or band < ZERO:
        raise ValueError("target notional must be positive and threshold nonnegative")
    return abs(actual - target) / target >= band


def funding_cashflow_usdt(
    *,
    direction: Literal["long", "short"],
    position_notional_usdt: Decimal | str | float,
    settled_funding_rate: Decimal | str | float,
) -> Decimal:
    """Positive funding convention: longs pay, shorts receive."""
    notional = _decimal(position_notional_usdt)
    rate = _decimal(settled_funding_rate)
    if notional < ZERO:
        raise ValueError("position notional cannot be negative")
    sign = Decimal("1") if direction == "long" else Decimal("-1")
    return -sign * notional * rate


def _portfolio_variance(
    long_weight: float,
    short_weight: float,
    long_variance: float,
    covariance: float,
    short_variance: float,
) -> float:
    return (
        long_weight * long_weight * long_variance
        + short_weight * short_weight * short_variance
        + 2.0 * long_weight * short_weight * covariance
    )


def risk_matched_inverse_vol_weights(
    *,
    long_volatility: float,
    short_volatility: float,
    covariance: float,
    nav_usdt: float,
    max_gross_leverage: float = 2.0,
) -> RiskMatchedWeights:
    """Inverse-volatility weights scaled to equal-notional pair variance.

    Covariance and variances must be estimated from the same aligned daily
    return window. Weights are fractions of NAV; short exposure is returned
    as a positive notional fraction, not a signed portfolio weight.
    """
    values = (long_volatility, short_volatility, covariance, nav_usdt, max_gross_leverage)
    if any(not isfinite(value) for value in values):
        raise ValueError("risk inputs must be finite")
    if (
        long_volatility <= 0
        or short_volatility <= 0
        or nav_usdt <= 0
        or max_gross_leverage <= 0
    ):
        raise ValueError("volatilities, NAV and gross cap must be positive")

    long_variance = long_volatility * long_volatility
    short_variance = short_volatility * short_volatility
    determinant = long_variance * short_variance - covariance * covariance
    if determinant < -1e-12:
        raise ValueError("covariance matrix is not positive semidefinite")

    equal_long, equal_short = 0.5, -0.5
    target_variance = _portfolio_variance(
        equal_long, equal_short, long_variance, covariance, short_variance
    )
    raw_long = 1.0 / long_volatility
    raw_short = -1.0 / short_volatility
    gross_raw = abs(raw_long) + abs(raw_short)
    raw_long /= gross_raw
    raw_short /= gross_raw
    inverse_variance = _portfolio_variance(
        raw_long, raw_short, long_variance, covariance, short_variance
    )
    if target_variance <= 0 or inverse_variance <= 0:
        raise ValueError("pair forecast variance must be positive")
    desired_leverage = sqrt(target_variance / inverse_variance)
    applied_leverage = min(desired_leverage, max_gross_leverage)
    achieved_variance = inverse_variance * applied_leverage * applied_leverage

    return RiskMatchedWeights(
        long_fraction_of_nav=raw_long * applied_leverage,
        short_fraction_of_nav=abs(raw_short) * applied_leverage,
        target_variance=target_variance,
        achieved_variance=achieved_variance,
        gross_leverage=applied_leverage,
        risk_matched=desired_leverage <= max_gross_leverage + 1e-12,
    )


def simulate_pair_entry_targets(
    long_book: BookSnapshot,
    short_book: BookSnapshot,
    *,
    now_ms: int,
    long_target_notional_usdt: Decimal | str | float,
    short_target_notional_usdt: Decimal | str | float,
    long_size_multiplier: Decimal | str | float,
    short_size_multiplier: Decimal | str | float,
    long_min_trade_num: Decimal | str | float,
    short_min_trade_num: Decimal | str | float,
    long_min_trade_usdt: Decimal | str | float,
    short_min_trade_usdt: Decimal | str | float,
    long_max_market_order_qty: Decimal | str | float,
    short_max_market_order_qty: Decimal | str | float,
    long_taker_fee_rate: Decimal | str | float,
    short_taker_fee_rate: Decimal | str | float,
    max_notional_mismatch: Decimal | str | float | None = None,
) -> tuple[Fill, Fill]:
    """Fill independently sized long/short legs as one all-or-none pair.

    A mismatch tolerance is used by equal-dollar sizing. Inverse-volatility
    sizing intentionally permits unequal notionals and passes None.
    """
    validate_pair_books(long_book, short_book, now_ms=now_ms)
    targets = (
        _decimal(long_target_notional_usdt),
        _decimal(short_target_notional_usdt),
    )
    if any(value <= ZERO for value in targets):
        raise ValueError("both leg target notionals must be positive")
    if max_notional_mismatch is not None:
        mismatch_limit = _decimal(max_notional_mismatch)
        if mismatch_limit < ZERO or mismatch_limit >= ONE:
            raise ValueError("notional mismatch tolerance must be in [0,1)")

    steps = (
        _decimal(long_size_multiplier), _decimal(short_size_multiplier)
    )
    quantities = (
        _quantity_for_target_notional(
            long_book,
            side="buy",
            target_notional_usdt=targets[0],
            size_multiplier=steps[0],
        ),
        _quantity_for_target_notional(
            short_book,
            side="sell",
            target_notional_usdt=targets[1],
            size_multiplier=steps[1],
        ),
    )
    minimum_quantities = (
        _decimal(long_min_trade_num), _decimal(short_min_trade_num)
    )
    minimum_notionals = (
        _decimal(long_min_trade_usdt), _decimal(short_min_trade_usdt)
    )
    maximum_quantities = (
        _decimal(long_max_market_order_qty), _decimal(short_max_market_order_qty)
    )
    fees = (
        _decimal(long_taker_fee_rate), _decimal(short_taker_fee_rate)
    )
    for index, label in enumerate(("long", "short")):
        quantity = quantities[index]
        if quantity < minimum_quantities[index]:
            raise ValueError(f"{label} leg is below Bitget's minimum quantity")
        if maximum_quantities[index] > ZERO and quantity > maximum_quantities[index]:
            raise ValueError(f"{label} leg exceeds Bitget's maximum market-order quantity")

    long_fill = walk_book(
        long_book, side="buy", base_quantity=quantities[0],
        taker_fee_rate=fees[0],
    )
    short_fill = walk_book(
        short_book, side="sell", base_quantity=quantities[1],
        taker_fee_rate=fees[1],
    )
    if not long_fill.fully_filled or not short_fill.fully_filled:
        raise ValueError("both legs must be fully fillable; pair entry rejected")
    if (
        long_fill.notional_usdt < minimum_notionals[0]
        or short_fill.notional_usdt < minimum_notionals[1]
    ):
        raise ValueError("an executable leg is below Bitget's minimum notional")
    if max_notional_mismatch is not None:
        maximum = max(long_fill.notional_usdt, short_fill.notional_usdt)
        mismatch = abs(long_fill.notional_usdt - short_fill.notional_usdt) / maximum
        if mismatch > mismatch_limit:
            raise ValueError(
                "executable equal-exposure pair notionals exceed mismatch tolerance "
                f"(long={long_fill.notional_usdt} USDT, "
                f"short={short_fill.notional_usdt} USDT, "
                f"mismatch={mismatch:.4%}, limit={mismatch_limit:.4%}, "
                f"targets={targets[0]}/{targets[1]} USDT)"
            )
    return long_fill, short_fill
