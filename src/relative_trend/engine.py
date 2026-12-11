"""Deterministic paired paper portfolio lifecycle."""
from __future__ import annotations

import json
from decimal import Decimal
from math import sqrt
from statistics import covariance, variance
from typing import Any

from .bitget import BitgetPublicClient
from .execution import (
    needs_rebalance,
    risk_matched_inverse_vol_weights,
    round_quantity_down,
    simulate_pair_entry_targets,
    validate_pair_books,
    walk_book,
)
from .models import CandidatePair, Fill
from .paper import PATHS, PaperDatabase, stable_id
from .signal_engine import SignalProcessor, current_trend

DAY_MS = 86_400_000
MAX_GROSS_LEVERAGE = 2.0


def _fee_rate(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{label} is missing or not numeric") from exc
    if not result.is_finite() or result < 0 or result >= 1:
        raise ValueError(f"{label} must be finite and in [0, 1)")
    return result


def _positive_decimal(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{label} is missing or not numeric") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return result


def _contract_row(
    db: PaperDatabase, symbol: str, *, require_eligible: bool = True
) -> dict[str, Any]:
    row = db.connection.execute(
        "SELECT eligible,raw_json,execution_metadata_complete FROM instruments WHERE symbol=?",
        (symbol,),
    ).fetchone()
    if row is None:
        raise ValueError(f"contract metadata unavailable for {symbol}")
    if require_eligible and not row["eligible"]:
        raise ValueError(f"{symbol} is not currently strategy-eligible")
    metadata = json.loads(row["raw_json"])
    required = (
        "sizeMultiplier", "minTradeNum", "minTradeUSDT",
        "maxMarketOrderQty", "takerFeeRate",
    )
    missing = [field for field in required if metadata.get(field) in (None, "")]
    if missing:
        raise ValueError(f"{symbol} missing execution metadata: {', '.join(missing)}")
    if not row["execution_metadata_complete"]:
        raise ValueError(f"{symbol} execution metadata is incomplete")
    return metadata


def _target_kwargs(metadata: dict[str, Any], prefix: str) -> dict[str, Any]:
    return {
        f"{prefix}_size_multiplier": metadata["sizeMultiplier"],
        f"{prefix}_min_trade_num": metadata["minTradeNum"],
        f"{prefix}_min_trade_usdt": metadata["minTradeUSDT"],
        f"{prefix}_max_market_order_qty": metadata["maxMarketOrderQty"],
        f"{prefix}_taker_fee_rate": metadata["takerFeeRate"],
    }


def _risk_matched_targets(
    db: PaperDatabase,
    *,
    long_symbol: str,
    short_symbol: str,
    nav: Decimal,
) -> tuple[Decimal, Decimal, dict[str, Any]]:
    long_rows = db.candles(long_symbol, "1Dutc", limit=91)
    short_rows = db.candles(short_symbol, "1Dutc", limit=91)
    long_by_ts = {c.timestamp_ms: c.close for c in long_rows}
    short_by_ts = {c.timestamp_ms: c.close for c in short_rows}
    common = sorted(set(long_by_ts) & set(short_by_ts))
    returns: list[tuple[float, float]] = []
    for prior_ts, current_ts in zip(common, common[1:], strict=False):
        if current_ts - prior_ts != DAY_MS:
            continue
        long_return = long_by_ts[current_ts] / long_by_ts[prior_ts] - 1.0
        short_return = short_by_ts[current_ts] / short_by_ts[prior_ts] - 1.0
        returns.append((long_return, short_return))
    returns = returns[-90:]
    if len(returns) != 90:
        raise ValueError("inverse-volatility sizing needs 90 aligned completed daily returns")
    long_returns = [item[0] for item in returns]
    short_returns = [item[1] for item in returns]
    long_vol = sqrt(variance(long_returns))
    short_vol = sqrt(variance(short_returns))
    cov = covariance(long_returns, short_returns)
    weights = risk_matched_inverse_vol_weights(
        long_volatility=long_vol,
        short_volatility=short_vol,
        covariance=cov,
        nav_usdt=float(nav),
        max_gross_leverage=MAX_GROSS_LEVERAGE,
    )
    long_target = nav * Decimal(str(weights.long_fraction_of_nav))
    short_target = nav * Decimal(str(weights.short_fraction_of_nav))
    details = {
        "target_variance": weights.target_variance,
        "achieved_variance": weights.achieved_variance,
        "gross_leverage": weights.gross_leverage,
        "risk_matched": weights.risk_matched,
        "max_gross_leverage": MAX_GROSS_LEVERAGE,
        "lookback_daily_returns": 90,
    }
    return long_target, short_target, details


def _book_fill_audit(book: Any, fill: Fill) -> dict[str, Any]:
    """Return exchange and local book provenance with the simulated fill."""
    received_ts = book.received_timestamp_ms
    return {
        "book_timestamp_ms": book.timestamp_ms,
        "book_received_timestamp_ms": received_ts,
        "book_age_ms_at_receive": (
            received_ts - book.timestamp_ms if received_ts is not None else None
        ),
        "best_bid": str(book.bids[0].price) if book.bids else None,
        "best_ask": str(book.asks[0].price) if book.asks else None,
        "bid_levels": len(book.bids),
        "ask_levels": len(book.asks),
        "quantity_unit": book.quantity_unit,
        "quantity_unit_basis": (
            "cross_endpoint_inference_for_usdt_futures"
            if book.quantity_unit == "base_coin" else "unresolved"
        ),
        "order_side": fill.side,
        "filled_quantity_base": str(fill.base_quantity),
        "fill_vwap": str(fill.vwap),
        "fill_notional_usdt": str(fill.notional_usdt),
        "taker_fee_usdt": str(fill.fee_usdt),
        "slippage_bps_vs_snapshot_mid": str(fill.slippage_bps),
        "fully_filled": fill.fully_filled,
    }


class PaperEngine:
    def __init__(
        self,
        database: PaperDatabase,
        client: BitgetPublicClient,
        signals: SignalProcessor,
    ) -> None:
        self.db = database
        self.client = client
        self.signals = signals

    def _record_attempt_block(
        self, *, path: str, now_ms: int, pair_id: str, reason: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        bucket = now_ms // 300_000
        self.db.append_event(
            event_ts=now_ms,
            path=path,
            event_type="ENTRY_BLOCKED",
            reference_id=f"{pair_id}:{bucket}:{reason}",
            details={"reason": reason, **(details or {})},
        )

    def attempt_pair_entry(self, pair: CandidatePair, now_ms: int) -> dict[str, str]:
        """Simulate both portfolio paths first; persist both or neither."""
        pair_id = stable_id(
            "pair",
            pair.long_candidate.symbol,
            pair.long_candidate.event_timestamp_ms,
            pair.short_candidate.symbol,
            pair.short_candidate.event_timestamp_ms,
        )
        open_by_path = {
            path: self.db.open_positions(path)
            for path in PATHS
        }
        active_paths = [path for path in PATHS if open_by_path[path]]
        if active_paths:
            pair_ids = {
                str(row["pair_id"])
                for path in active_paths
                for row in open_by_path[path]
            }
            if len(active_paths) == 2 and pair_ids == {pair_id}:
                self.signals.consume_pair(pair, pair_id)
                return {path: "already_open" for path in PATHS}
            for path in PATHS:
                self.db.append_event(
                    event_ts=now_ms,
                    path=path,
                    event_type="PORTFOLIO_PATH_SYNC_BLOCKED",
                    reference_id=f"{pair_id}:{now_ms // 300_000}",
                    details={
                        "open_paths": active_paths,
                        "existing_pair_ids": sorted(pair_ids),
                        "candidate_pair_id": pair_id,
                        "reason": "parallel_paths_must_follow_the_same_pair",
                    },
                )
            return {path: "blocked_path_mismatch" for path in PATHS}

        try:
            long_metadata = _contract_row(self.db, pair.long_candidate.symbol)
            short_metadata = _contract_row(self.db, pair.short_candidate.symbol)
            long_book = self.client.get_depth(pair.long_candidate.symbol)
            short_book = self.client.get_depth(pair.short_candidate.symbol)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            for path in PATHS:
                self._record_attempt_block(
                    path=path, now_ms=now_ms, pair_id=pair_id, reason=reason
                )
            return {path: "blocked" for path in PATHS}

        common_kwargs = {
            "long_book": long_book,
            "short_book": short_book,
            "now_ms": now_ms,
            **_target_kwargs(long_metadata, "long"),
            **_target_kwargs(short_metadata, "short"),
        }
        prepared: dict[str, dict[str, Any]] = {}
        outcomes: dict[str, str] = {}
        fills_by_path: dict[str, tuple[Fill, Fill]] = {}
        try:
            for path in PATHS:
                nav = self.db.cash(path)
                if nav <= 0:
                    raise ValueError(f"{path} has non-positive paper NAV")
                if path == "equal_exposure":
                    long_target = nav / Decimal("2")
                    short_target = nav / Decimal("2")
                    risk_details: dict[str, Any] = {
                        "sizing": "equal_dollar",
                        "gross_leverage": 1.0,
                        "risk_matched": True,
                    }
                    mismatch = Decimal("0.01")
                else:
                    long_target, short_target, risk_details = _risk_matched_targets(
                        self.db,
                        long_symbol=pair.long_candidate.symbol,
                        short_symbol=pair.short_candidate.symbol,
                        nav=nav,
                    )
                    mismatch = None
                long_fill, short_fill = simulate_pair_entry_targets(
                    **common_kwargs,
                    long_target_notional_usdt=long_target,
                    short_target_notional_usdt=short_target,
                    max_notional_mismatch=mismatch,
                )
                fills_by_path[path] = (long_fill, short_fill)
                prepared[path] = {
                    "legs": [
                        {
                            "symbol": pair.long_candidate.symbol,
                            "side": "long",
                            "quantity": long_fill.base_quantity,
                            "price": long_fill.vwap,
                            "fee": long_fill.fee_usdt,
                        },
                        {
                            "symbol": pair.short_candidate.symbol,
                            "side": "short",
                            "quantity": short_fill.base_quantity,
                            "price": short_fill.vwap,
                            "fee": short_fill.fee_usdt,
                        },
                    ],
                    "details": {
                        "long_event_ts": pair.long_candidate.event_timestamp_ms,
                        "short_event_ts": pair.short_candidate.event_timestamp_ms,
                        "execution": {
                            pair.long_candidate.symbol: _book_fill_audit(
                                long_book, long_fill
                            ),
                            pair.short_candidate.symbol: _book_fill_audit(
                                short_book, short_fill
                            ),
                        },
                        **risk_details,
                    },
                }
            self.db.open_pairs_atomically(
                pair_id=pair_id,
                event_ts=now_ms,
                paths=prepared,
            )
            for path in PATHS:
                risk = prepared[path]["details"]
                if path == "inverse_volatility" and not risk["risk_matched"]:
                    self.db.append_event(
                        event_ts=now_ms,
                        path=path,
                        event_type="RISK_MATCHING_CAP_BINDING",
                        reference_id=pair_id,
                        details=risk,
                    )
                outcomes[path] = "opened"
            self.signals.consume_pair(pair, pair_id)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            for path in PATHS:
                self._record_attempt_block(
                    path=path,
                    now_ms=now_ms,
                    pair_id=pair_id,
                    reason=reason,
                    details=prepared.get(path, {}).get("details", {}),
                )
                self.db.append_event(
                    event_ts=now_ms,
                    path=path,
                    event_type="PAIRED_ENTRY_ABORTED",
                    reference_id=f"{pair_id}:{now_ms // 300_000}",
                    details={
                        "reason": reason,
                        "both_paths_must_open": True,
                        "partial_entries_persisted": False,
                    },
                )
                outcomes[path] = "blocked"
        return outcomes

    def rebalance_daily(self, now_ms: int) -> dict[str, str]:
        """Apply the frozen 20% notional drift band on a new completed daily bar."""
        outcomes: dict[str, str] = {}
        for path in PATHS:
            positions = self.db.open_positions(path)
            if not positions:
                continue
            if self.db.pending_exit(path):
                outcomes[path] = "skipped_exit_pending"
                continue
            if len(positions) != 2:
                outcomes[path] = "blocked_invalid_pair_state"
                continue
            by_side = {str(row["side"]): row for row in positions}
            if set(by_side) != {"long", "short"}:
                outcomes[path] = "blocked_invalid_pair_sides"
                continue
            trends = {
                str(row["symbol"]): current_trend(self.db, str(row["symbol"]))
                for row in positions
            }
            if any(trend is None or trend.processed_through_ms is None
                   for trend in trends.values()):
                outcomes[path] = "blocked_daily_trend_unavailable"
                continue
            daily_timestamps = {
                int(trend.processed_through_ms) for trend in trends.values()
            }
            if len(daily_timestamps) != 1:
                outcomes[path] = "blocked_daily_candle_skew"
                continue
            daily_ts = next(iter(daily_timestamps))
            last_eval = int(
                self.db.get_meta(f"last_rebalance_eval:{path}", "0") or "0"
            )
            if daily_ts <= last_eval:
                outcomes[path] = "no_new_daily_candle"
                continue

            try:
                long_position = by_side["long"]
                short_position = by_side["short"]
                long_metadata = _contract_row(
                    self.db, str(long_position["symbol"])
                )
                short_metadata = _contract_row(
                    self.db, str(short_position["symbol"])
                )
                long_book = self.client.get_depth(str(long_position["symbol"]))
                short_book = self.client.get_depth(str(short_position["symbol"]))
                validate_pair_books(long_book, short_book, now_ms=now_ms)
                mid_prices = {
                    "long": (
                        long_book.bids[0].price + long_book.asks[0].price
                    ) / Decimal("2"),
                    "short": (
                        short_book.bids[0].price + short_book.asks[0].price
                    ) / Decimal("2"),
                }
                nav = self.db.cash(path)
                for side, position in by_side.items():
                    entry = Decimal(position["entry_price"])
                    quantity = Decimal(position["quantity"])
                    direction = Decimal(1) if side == "long" else Decimal(-1)
                    nav += direction * (
                        mid_prices[side] - entry
                    ) * quantity
                if nav <= 0:
                    raise ValueError("non-positive NAV prevents daily rebalance")

                if path == "equal_exposure":
                    target_notionals = {
                        "long": nav / Decimal("2"),
                        "short": nav / Decimal("2"),
                    }
                    risk_details: dict[str, Any] = {
                        "sizing": "equal_dollar",
                        "gross_leverage": 1.0,
                        "risk_matched": True,
                    }
                else:
                    long_target, short_target, risk_details = _risk_matched_targets(
                        self.db,
                        long_symbol=str(long_position["symbol"]),
                        short_symbol=str(short_position["symbol"]),
                        nav=nav,
                    )
                    target_notionals = {
                        "long": long_target,
                        "short": short_target,
                    }

                actual_notionals = {
                    side: Decimal(position["quantity"]) * mid_prices[side]
                    for side, position in by_side.items()
                }
                needs = any(
                    needs_rebalance(
                        actual_notionals[side],
                        target_notionals[side],
                        threshold=Decimal("0.20"),
                    )
                    for side in ("long", "short")
                )
                if not needs:
                    self.db.append_event(
                        event_ts=now_ms,
                        path=path,
                        event_type="DAILY_REBALANCE_NOT_NEEDED",
                        reference_id=f"{path}:{daily_ts}",
                        details={
                            "daily_candle_timestamp_ms": daily_ts,
                            "actual_notionals": {
                                side: str(value)
                                for side, value in actual_notionals.items()
                            },
                            "target_notionals": {
                                side: str(value)
                                for side, value in target_notionals.items()
                            },
                            "drift_threshold": "0.20",
                        },
                    )
                    self.db.set_meta(f"last_rebalance_eval:{path}", daily_ts)
                    outcomes[path] = "not_needed"
                    continue

                adjustments: dict[str, dict[str, Any]] = {}
                fill_details: dict[str, Any] = {}
                for side, position in by_side.items():
                    symbol = str(position["symbol"])
                    metadata = (
                        long_metadata if side == "long" else short_metadata
                    )
                    current_quantity = Decimal(position["quantity"])
                    target_quantity = round_quantity_down(
                        target_notionals[side] / mid_prices[side],
                        metadata["sizeMultiplier"],
                    )
                    delta = target_quantity - current_quantity
                    if target_quantity <= 0:
                        raise ValueError(f"{side} target is below the positive quantity floor")
                    if delta == 0:
                        adjustments[symbol] = {
                            "new_quantity": current_quantity,
                            "fee": Decimal("0"),
                        }
                        fill_details[side] = {"delta_quantity": "0", "fill": None}
                        continue
                    order_quantity = abs(delta)
                    minimum_quantity = _positive_decimal(
                        metadata["minTradeNum"], f"{symbol} minimum order quantity"
                    )
                    minimum_notional = _positive_decimal(
                        metadata["minTradeUSDT"], f"{symbol} minimum order notional"
                    )
                    maximum_quantity = Decimal(str(metadata["maxMarketOrderQty"]))
                    if order_quantity < minimum_quantity:
                        raise ValueError(
                            f"{symbol} rebalance order is below minimum quantity"
                        )
                    if maximum_quantity > 0 and order_quantity > maximum_quantity:
                        raise ValueError(
                            f"{symbol} rebalance order exceeds maximum market quantity"
                        )
                    expected_notional = order_quantity * mid_prices[side]
                    if expected_notional < minimum_notional:
                        raise ValueError(
                            f"{symbol} rebalance order is below minimum USDT notional"
                        )
                    if side == "long":
                        order_side = "buy" if delta > 0 else "sell"
                    else:
                        order_side = "sell" if delta > 0 else "buy"
                    book = long_book if side == "long" else short_book
                    fill = walk_book(
                        book,
                        side=order_side,
                        base_quantity=order_quantity,
                        taker_fee_rate=_fee_rate(
                            metadata["takerFeeRate"], f"{symbol} taker fee rate"
                        ),
                    )
                    if not fill.fully_filled or fill.notional_usdt < minimum_notional:
                        raise ValueError(
                            f"{symbol} rebalance quantity is not fully executable"
                        )
                    execution_audit = _book_fill_audit(book, fill)
                    adjustments[symbol] = {
                        "new_quantity": target_quantity,
                        "fill_price": fill.vwap,
                        "fee": fill.fee_usdt,
                        "execution": execution_audit,
                    }
                    fill_details[side] = {
                        "delta_quantity": str(delta),
                        **execution_audit,
                    }

                reference_id = f"{path}:{daily_ts}"
                self.db.rebalance_pair(
                    path=path,
                    event_ts=now_ms,
                    adjustments=adjustments,
                    reference_id=reference_id,
                )
                self.db.append_event(
                    event_ts=now_ms,
                    path=path,
                    event_type="DAILY_PAIR_REBALANCED",
                    reference_id=reference_id,
                    details={
                        "daily_candle_timestamp_ms": daily_ts,
                        "fill_details": fill_details,
                        "target_notionals": {
                            side: str(value)
                            for side, value in target_notionals.items()
                        },
                        "risk_sizing": risk_details,
                        "threshold": "0.20",
                        "original_pair_id": positions[0]["pair_id"],
                    },
                )
                self.db.set_meta(f"last_rebalance_eval:{path}", daily_ts)
                outcomes[path] = "rebalanced"
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                self.db.append_event(
                    event_ts=now_ms,
                    path=path,
                    event_type="DAILY_REBALANCE_BLOCKED",
                    reference_id=f"{path}:{daily_ts}:{now_ms // 300_000}",
                    details={
                        "daily_candle_timestamp_ms": daily_ts,
                        "reason": reason,
                        "pair_unchanged": True,
                    },
                )
                outcomes[path] = f"blocked: {reason}"
        return outcomes


    def request_daily_exits(self, now_ms: int) -> dict[str, str]:
        """Create a paired exit event only after a new completed daily candle."""
        outcomes: dict[str, str] = {}
        for path in PATHS:
            positions = self.db.open_positions(path)
            if not positions:
                continue
            if self.db.pending_exit(path):
                outcomes[path] = "exit_already_pending"
                continue

            trends = {}
            for position in positions:
                symbol = str(position["symbol"])
                trend = current_trend(self.db, symbol)
                if trend is None or trend.processed_through_ms is None:
                    outcomes[path] = "daily_trend_unavailable"
                    break
                trends[symbol] = trend
            if len(trends) != 2:
                continue
            timestamps = {trend.processed_through_ms for trend in trends.values()}
            if len(timestamps) != 1:
                outcomes[path] = "daily_candle_timestamps_not_aligned"
                continue
            daily_ts = int(next(iter(timestamps)))
            last_eval = int(
                self.db.get_meta(f"last_exit_eval:{path}", "0") or "0"
            )
            if daily_ts <= last_eval:
                outcomes[path] = "no_new_daily_candle"
                continue

            failures = []
            for position in positions:
                trend = trends[str(position["symbol"])]
                votes = (
                    trend.long_votes if position["side"] == "long"
                    else trend.short_votes
                )
                if votes < 5:
                    failures.append(
                        {
                            "symbol": position["symbol"],
                            "side": position["side"],
                            "votes": votes,
                        }
                    )
            if failures:
                self.db.request_pair_exit(
                    path=path,
                    event_ts=now_ms,
                    reason="daily_trend_majority_lost",
                    details={
                        "daily_candle_timestamp_ms": daily_ts,
                        "failed_legs": failures,
                        "both_legs_must_close": True,
                    },
                )
                outcomes[path] = "paired_exit_requested"
            else:
                by_side = {str(position["side"]): position for position in positions}
                self.db.append_event(
                    event_ts=now_ms,
                    path=path,
                    event_type="DAILY_TREND_RETAINED",
                    reference_id=f"{path}:{daily_ts}",
                    details={
                        "daily_candle_timestamp_ms": daily_ts,
                        "long_votes": trends[by_side["long"]["symbol"]].long_votes,
                        "short_votes": trends[by_side["short"]["symbol"]].short_votes,
                    },
                )
                outcomes[path] = "trend_retained"
            self.db.set_meta(f"last_exit_eval:{path}", daily_ts)

        return outcomes

    def _exit_fee_rate(self, symbol: str) -> Decimal:
        metadata = _contract_row(self.db, symbol, require_eligible=False)
        return _fee_rate(metadata["takerFeeRate"], f"{symbol} taker fee rate")

    def attempt_pending_exits(self, now_ms: int) -> dict[str, str]:
        """Retry pending paired exits on fresh executable books; never close one leg."""
        outcomes: dict[str, str] = {}
        for path in PATHS:
            pending = self.db.pending_exit(path)
            positions = self.db.open_positions(path)
            if pending is None or not positions:
                continue
            by_side = {str(row["side"]): row for row in positions}
            if set(by_side) != {"long", "short"} or len(positions) != 2:
                raise RuntimeError(f"{path} has an invalid paired-position state")
            try:
                long_position = by_side["long"]
                short_position = by_side["short"]
                self.db.append_event(
                    event_ts=now_ms,
                    path=path,
                    event_type="EXIT_RETRY",
                    reference_id=f"{pending['reference_id']}:{now_ms // 300_000}",
                    details={"reason": pending["reason"], "both_legs_required": True},
                )
                long_book = self.client.get_depth(long_position["symbol"])
                short_book = self.client.get_depth(short_position["symbol"])
                validate_pair_books(
                    long_book, short_book, now_ms=now_ms,
                )
                long_fill: Fill = walk_book(
                    long_book,
                    side="sell",
                    base_quantity=Decimal(long_position["quantity"]),
                    taker_fee_rate=self._exit_fee_rate(long_position["symbol"]),
                )
                short_fill: Fill = walk_book(
                    short_book,
                    side="buy",
                    base_quantity=Decimal(short_position["quantity"]),
                    taker_fee_rate=self._exit_fee_rate(short_position["symbol"]),
                )
                if not long_fill.fully_filled or not short_fill.fully_filled:
                    raise ValueError("both exit legs must be fully executable")
                self.db.complete_pair_exit(
                    path=path,
                    event_ts=now_ms,
                    exit_prices={
                        str(long_position["symbol"]): long_fill.vwap,
                        str(short_position["symbol"]): short_fill.vwap,
                    },
                    exit_fees={
                        str(long_position["symbol"]): long_fill.fee_usdt,
                        str(short_position["symbol"]): short_fill.fee_usdt,
                    },
                    execution_details={
                        str(long_position["symbol"]): _book_fill_audit(
                            long_book, long_fill
                        ),
                        str(short_position["symbol"]): _book_fill_audit(
                            short_book, short_fill
                        ),
                    },
                    reason=str(pending["reason"]),
                    reference_id=str(pending["reference_id"]),
                )
                outcomes[path] = "closed_both_legs"
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                self.db.record_exit_blocked(
                    path=path,
                    event_ts=now_ms,
                    reference_id=f"{pending['reference_id']}:{now_ms // 300_000}",
                    reason=reason,
                )
                outcomes[path] = f"blocked: {reason}"
        return outcomes


    def settle_funding(self, now_ms: int) -> dict[str, int]:
        """Sync actual settled rates and apply them only with exact settlement marks."""
        all_positions = [
            dict(row)
            for row in self.db.connection.execute(
                "SELECT * FROM positions ORDER BY symbol,path,entry_ts"
            ).fetchall()
        ]
        positions_by_symbol: dict[str, list[dict[str, Any]]] = {}
        for position in all_positions:
            positions_by_symbol.setdefault(str(position["symbol"]), []).append(position)
        symbols = sorted(positions_by_symbol)
        stats = {
            "symbols": 0, "records": 0, "applied": 0,
            "missing_marks": 0, "gaps": 0,
        }
        for symbol in symbols:
            positions = positions_by_symbol[symbol]
            earliest_entry = min(int(p["entry_ts"]) for p in positions)
            watermark_key = f"funding_scanned_through:{symbol}"
            prior_watermark = int(
                self.db.get_meta(watermark_key, str(earliest_entry)) or earliest_entry
            )
            latest_exit = max(
                (
                    int(position["exit_ts"])
                    for position in positions
                    if position["exit_ts"] is not None
                ),
                default=0,
            )
            has_open_position = any(bool(position["is_open"]) for position in positions)
            recent_closed_position = (
                latest_exit > 0
                and 0 <= now_ms - latest_exit <= 90 * 24 * 60 * 60 * 1000
            )
            closed_history_not_scanned = latest_exit > prior_watermark
            scan_history = (
                has_open_position
                or recent_closed_position
                or closed_history_not_scanned
            )
            if scan_history:
                cursor = 1
                oldest_seen: int | None = None
                pages = 0
                reached_watermark = False
                pagination_exhausted = False
                pagination_error: str | None = None
                while cursor <= 100:
                rows, next_cursor = self.client.get_funding_history(
                    category="USDT-FUTURES", symbol=symbol, cursor=cursor, limit=100,
                )
                pages += 1
                stats["records"] += len(rows)
                parsed_page: list[tuple[int, Decimal, dict[str, Any]]] = []
                for row in rows:
                    try:
                        funding_ts = int(row["fundingRateTimestamp"])
                        rate = Decimal(str(row["fundingRate"]))
                    except (KeyError, TypeError, ValueError, ArithmeticError):
                        self.db.append_shared_event(
                            event_ts=now_ms,
                            event_type="FUNDING_RECORD_INVALID",
                            reference_id=f"{symbol}:{cursor}:{json.dumps(row, sort_keys=True)}",
                            symbol=symbol,
                            details={"row": row},
                        )
                        continue
                    if funding_ts <= 0 or not rate.is_finite():
                        continue
                    parsed_page.append((funding_ts, rate, row))
                for funding_ts, rate, row in parsed_page:
                    if funding_ts > now_ms:
                        continue
                    self.db.record_funding_rate(
                        symbol=symbol, funding_ts=funding_ts, rate=rate,
                        raw=row, retrieved_ts=now_ms,
                    )
                    oldest_seen = (
                        funding_ts if oldest_seen is None
                        else min(oldest_seen, funding_ts)
                    )
                    if parsed_page and min(x[0] for x in parsed_page) <= prior_watermark:
                        reached_watermark = True
                        break
                    if len(rows) < 100 or not next_cursor:
                        pagination_exhausted = True
                        break
                    try:
                        next_number = int(next_cursor)
                    except (TypeError, ValueError):
                        pagination_error = f"non_numeric_next_cursor:{next_cursor!r}"
                        break
                    if next_number <= cursor or next_number > 100:
                        pagination_error = (
                            f"invalid_next_cursor:{next_number};current_cursor:{cursor}"
                        )
                        break
                    cursor = next_number

                if reached_watermark:
                self.db.set_meta(watermark_key, now_ms)
            elif pagination_exhausted:
                # The endpoint has no older pages available. If its oldest
                # returned settlement is newer than our previous watermark,
                # retain an explicit coverage-gap event before advancing to
                # capture future settlements on subsequent cycles.
                coverage_window_start = now_ms - 90 * 24 * 60 * 60 * 1000
                if prior_watermark < coverage_window_start:
                    stats["gaps"] += 1
                    self.db.append_shared_event(
                        event_ts=now_ms,
                        event_type="FUNDING_HISTORY_COVERAGE_GAP",
                        reference_id=f"{symbol}:{prior_watermark}:{coverage_window_start}",
                        symbol=symbol,
                        details={
                            "oldest_available_settlement_ms": oldest_seen,
                            "prior_watermark_ms": prior_watermark,
                            "exchange_history_window_start_ms": coverage_window_start,
                            "gap_start_exclusive_ms": prior_watermark,
                            "gap_end_inclusive_ms": coverage_window_start,
                            "likely_cause": "exchange_historical_funding_window_exhausted",
                            "historical_funding_not_fabricated": True,
                        },
                    )
                self.db.set_meta(watermark_key, now_ms)
            else:
                # A malformed cursor, a non-increasing cursor or the page
                # ceiling is not evidence that the previous watermark was
                # reached. Keep the prior watermark so a later cycle retries
                # the same interval instead of silently losing settlements.
                stats["gaps"] += 1
                self.db.append_shared_event(
                    event_ts=now_ms,
                    event_type="FUNDING_HISTORY_SCAN_INCOMPLETE",
                    reference_id=f"{symbol}:{prior_watermark}:{now_ms // 3_600_000}",
                    symbol=symbol,
                    details={
                        "pages": pages,
                        "oldest_timestamp_seen": oldest_seen,
                        "prior_watermark_ms": prior_watermark,
                        "pagination_error": pagination_error,
                        "page_ceiling_reached": pages >= 100,
                        "watermark_advanced": False,
                        "retry_required": True,
                    },
                )
                stats["symbols"] += 1

            # Reconcile stored settlements for both open and recently closed
            # trades. Closed positions remain eligible until their exit has
            # been fully scanned and for the exchange's 90-day late-arrival
            # window; unresolved stored marks are retried even after that.
            for position in positions:
                position_id = str(position["position_id"])
                entry_ts = int(position["entry_ts"])
                position_end_ts = (
                    min(now_ms, int(position["exit_ts"]))
                    if position["exit_ts"] is not None else now_ms
                )
                records = self.db.funding_records(
                    symbol, start_ts=entry_ts, end_ts=position_end_ts,
                )
                for record in records:
                    funding_ts = int(record["funding_ts"])
                    if self.db.funding_already_applied(
                        path=str(position["path"]),
                        position_id=position_id,
                        funding_ts=funding_ts,
                    ):
                        continue
                    # The 1m mark candle must open at the exact exchange settlement
                    # timestamp; using a neighboring candle would fabricate notional.
                    try:
                        mark_candles = self.client.get_history_mark_candles(
                            symbol=symbol,
                            product_type="USDT-FUTURES",
                            granularity="1m",
                            start_time_ms=max(0, funding_ts - 60_000),
                            end_time_ms=funding_ts + 60_000,
                            limit=5,
                        )
                        exact = [
                            candle for candle in mark_candles
                            if candle.timestamp_ms == funding_ts
                        ]
                        if len(exact) != 1:
                            raise ValueError(
                                "no unique mark-price candle starts at funding settlement"
                            )
                        mark_price = Decimal(str(exact[0].open))
                        self.db.apply_funding(
                            path=str(position["path"]),
                            position_id=position_id,
                            event_ts=funding_ts,
                            rate=record["rate"],
                            mark_price=mark_price,
                            mark_timestamp_ms=exact[0].timestamp_ms,
                        )
                        stats["applied"] += 1
                    except Exception as exc:
                        stats["missing_marks"] += 1
                        self.db.append_event(
                            event_ts=now_ms,
                            path=str(position["path"]),
                            event_type="FUNDING_MARK_UNAVAILABLE",
                            reference_id=f"{position_id}:{funding_ts}",
                            symbol=symbol,
                            side=str(position["side"]),
                            details={
                                "settlement_timestamp_ms": funding_ts,
                                "rate": record["rate"],
                                "reason": f"{type(exc).__name__}: {exc}",
                                "funding_not_applied": True,
                            },
                        )
        return stats

    def mark_to_market(
        self, *, now_ms: int, tickers: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Use current executable-side ticker marks; missing marks stay missing."""
        results = {}
        for path in PATHS:
            positions = self.db.open_positions(path)
            marks: dict[str, Decimal | None] = {}
            for position in positions:
                symbol = str(position["symbol"])
                ticker = tickers.get(symbol, {})
                field = "bidPr" if position["side"] == "long" else "askPr"
                raw = ticker.get(field)
                timestamp_raw = ticker.get("ts", ticker.get("__request_time_ms"))
                try:
                    price = Decimal(str(raw))
                    source_ts = int(timestamp_raw)
                except (TypeError, ValueError, ArithmeticError):
                    price = None
                    source_ts = 0
                if (
                    price is None or not price.is_finite() or price <= 0
                    or source_ts <= 0 or now_ms - source_ts < 0
                    or now_ms - source_ts > 300_000
                ):
                    marks[symbol] = None
                else:
                    marks[symbol] = price
            results[path] = self.db.record_equity(
                path=path, snapshot_ts=now_ms, exit_marks=marks,
                quality="CURRENT_EXECUTABLE_SIDE_TICKER",
            )
        return results
