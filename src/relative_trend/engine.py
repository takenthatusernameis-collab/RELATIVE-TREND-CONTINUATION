"""Deterministic paired paper portfolio lifecycle."""
from __future__ import annotations

import json
from decimal import Decimal
from math import sqrt
from statistics import covariance, variance
from typing import Any

from .bitget import BitgetPublicClient
from .execution import (
    risk_matched_inverse_vol_weights,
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


def _contract_row(db: PaperDatabase, symbol: str) -> dict[str, Any]:
    row = db.connection.execute(
        "SELECT eligible,raw_json,execution_metadata_complete FROM instruments WHERE symbol=?",
        (symbol,),
    ).fetchone()
    if row is None:
        raise ValueError(f"contract metadata unavailable for {symbol}")
    if not row["eligible"]:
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
    for prior_ts, current_ts in zip(common, common[1:]):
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
        """Attempt one all-or-none pair independently in each flat paper path."""
        pair_id = stable_id(
            "pair",
            pair.long_candidate.symbol,
            pair.long_candidate.event_timestamp_ms,
            pair.short_candidate.symbol,
            pair.short_candidate.event_timestamp_ms,
        )
        outcome: dict[str, str] = {}
        for path in PATHS:
            if self.db.open_positions(path):
                outcome[path] = "already_open"
        if all(path in outcome for path in PATHS):
            return outcome

        try:
            long_metadata = _contract_row(self.db, pair.long_candidate.symbol)
            short_metadata = _contract_row(self.db, pair.short_candidate.symbol)
            long_book = self.client.get_depth(pair.long_candidate.symbol)
            short_book = self.client.get_depth(pair.short_candidate.symbol)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            for path in PATHS:
                if path not in outcome:
                    self._record_attempt_block(
                        path=path, now_ms=now_ms, pair_id=pair_id, reason=reason
                    )
                    outcome[path] = "blocked"
            return outcome

        common_kwargs = {
            "long_book": long_book,
            "short_book": short_book,
            "now_ms": now_ms,
            **_target_kwargs(long_metadata, "long"),
            **_target_kwargs(short_metadata, "short"),
        }
        for path in PATHS:
            if path in outcome:
                continue
            nav = self.db.cash(path)
            if nav <= 0:
                self._record_attempt_block(
                    path=path, now_ms=now_ms, pair_id=pair_id,
                    reason="non_positive_paper_NAV",
                )
                outcome[path] = "blocked"
                continue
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
                try:
                    long_target, short_target, risk_details = _risk_matched_targets(
                        self.db,
                        long_symbol=pair.long_candidate.symbol,
                        short_symbol=pair.short_candidate.symbol,
                        nav=nav,
                    )
                except Exception as exc:
                    reason = f"inverse_vol_sizing_unavailable: {type(exc).__name__}: {exc}"
                    self._record_attempt_block(
                        path=path, now_ms=now_ms, pair_id=pair_id,
                        reason=reason,
                    )
                    outcome[path] = "blocked"
                    continue
                mismatch = None

            try:
                long_fill, short_fill = simulate_pair_entry_targets(
                    **common_kwargs,
                    long_target_notional_usdt=long_target,
                    short_target_notional_usdt=short_target,
                    max_notional_mismatch=mismatch,
                )
                self.db.open_pair(
                    path=path,
                    pair_id=pair_id,
                    event_ts=now_ms,
                    legs=[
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
                    details={
                        "long_event_ts": pair.long_candidate.event_timestamp_ms,
                        "short_event_ts": pair.short_candidate.event_timestamp_ms,
                        **risk_details,
                    },
                )
                if path == "inverse_volatility" and not risk_details["risk_matched"]:
                    self.db.append_event(
                        event_ts=now_ms,
                        path=path,
                        event_type="RISK_MATCHING_CAP_BINDING",
                        reference_id=pair_id,
                        details=risk_details,
                    )
                outcome[path] = "opened"
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                self._record_attempt_block(
                    path=path,
                    now_ms=now_ms,
                    pair_id=pair_id,
                    reason=reason,
                    details={
                        "long_target_notional_usdt": str(long_target),
                        "short_target_notional_usdt": str(short_target),
                        **risk_details,
                    },
                )
                outcome[path] = "blocked"

        # Both sizing paths reuse the same signal, but each must independently
        # open successfully before the pair's candidates are consumed.
        both_paths_opened = all(
            any(str(row["pair_id"]) == pair_id for row in self.db.open_positions(path))
            for path in PATHS
        )
        if both_paths_opened:
            self.signals.consume_pair(pair, pair_id)
        return outcome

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
        metadata = _contract_row(self.db, symbol)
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
                try:
                    price = Decimal(str(raw))
                except Exception:
                    price = None
                if price is None or not price.is_finite() or price <= 0:
                    marks[symbol] = None
                else:
                    marks[symbol] = price
            results[path] = self.db.record_equity(
                path=path, snapshot_ts=now_ms, exit_marks=marks,
                quality="CURRENT_EXECUTABLE_SIDE_TICKER",
            )
        return results
