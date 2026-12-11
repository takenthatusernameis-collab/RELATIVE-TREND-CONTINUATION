"""Deterministic hourly signal event processor and asynchronous pair selector."""
from __future__ import annotations

from dataclasses import dataclass

from .models import Candidate, CandidatePair, PullbackEvent
from .pairing import select_candidate_pair
from .paper import PaperDatabase, stable_id
from .signals import (
    DAILY_INTERVAL_MS,
    HOURLY_INTERVAL_MS,
    hourly_return_zscore,
    make_pullback_event,
    replay_donchian_ensemble,
)


@dataclass(frozen=True, slots=True)
class SignalStats:
    symbols_processed: int
    new_events: int
    confirmations: int
    expirations: int
    rejections: int
    candidates_pending: int
    candidates_confirmed: int


def current_trend(db: PaperDatabase, symbol: str):
    daily = db.candles(symbol, "1Dutc")
    if len(daily) < 361:
        return None
    try:
        return replay_donchian_ensemble(daily)
    except ValueError:
        return None


def current_directional_votes(db: PaperDatabase, symbol: str) -> tuple[int, int] | None:
    ensemble = current_trend(db, symbol)
    if ensemble is None:
        return None
    return ensemble.long_votes, ensemble.short_votes


def _turnover_at(db: PaperDatabase, symbol: str, event_ts: int) -> float | None:
    row = db.connection.execute(
        """SELECT quote_turnover_24h FROM snapshots
           WHERE symbol=? AND snapshot_ts<=? AND quote_turnover_24h IS NOT NULL
           ORDER BY snapshot_ts DESC LIMIT 1""",
        (symbol, event_ts),
    ).fetchone()
    if row is None:
        return None
    try:
        value = float(row["quote_turnover_24h"])
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


class SignalProcessor:
    """Process new completed hours exactly once, then confirm pending events."""

    def __init__(self, database: PaperDatabase) -> None:
        self.db = database


    def _confirm_with_historical_trend(
        self,
        event: PullbackEvent,
        hourly: list,
        daily: list,
    ) -> Candidate | None:
        """Use the trend state known at each completed confirmation candle."""
        event_index = next(
            (
                index
                for index, candle in enumerate(hourly)
                if candle.timestamp_ms + HOURLY_INTERVAL_MS == event.event_timestamp_ms
            ),
            None,
        )
        if event_index is None:
            return None
        for index in range(event_index + 1, len(hourly)):
            candle = hourly[index]
            confirmation_ts = candle.timestamp_ms + HOURLY_INTERVAL_MS
            if confirmation_ts > event.expiry_timestamp_ms:
                break
            previous = hourly[index - 1]
            price_confirmed = (
                candle.close > previous.high
                if event.direction == "long"
                else candle.close < previous.low
            )
            if not price_confirmed:
                continue
            daily_at_confirmation = [
                bar for bar in daily
                if bar.timestamp_ms + DAILY_INTERVAL_MS <= confirmation_ts
            ]
            if len(daily_at_confirmation) < 361:
                continue
            try:
                trend_at_confirmation = replay_donchian_ensemble(
                    daily_at_confirmation
                )
            except ValueError:
                continue
            votes = (
                trend_at_confirmation.long_votes
                if event.direction == "long"
                else trend_at_confirmation.short_votes
            )
            if votes < 5:
                continue
            return Candidate(
                symbol=event.symbol,
                direction=event.direction,
                event_timestamp_ms=event.event_timestamp_ms,
                confirmation_timestamp_ms=confirmation_ts,
                expiry_timestamp_ms=event.expiry_timestamp_ms,
                z_score=event.z_score,
                trend_votes=votes,
                quote_turnover_24h_usdt=event.quote_turnover_24h_usdt,
            )
        return None

    def process_symbol(self, symbol: str, now_ms: int) -> tuple[int, int, int, int]:
        daily = self.db.candles(symbol, "1Dutc")
        hourly = self.db.candles(symbol, "1H")
        if len(daily) < 361 or len(hourly) < 2_163:
            return 0, 0, 0, 0
        try:
            ensemble = replay_donchian_ensemble(daily)
        except ValueError as exc:
            self.db.set_meta(f"signal_error:{symbol}", str(exc))
            return 0, 0, 0, 0
        cursor_key = f"last_signal_hour:{symbol}"
        last_processed = int(self.db.get_meta(cursor_key, "0") or "0")

        new_events = confirmations = expirations = rejections = 0
        latest_hourly_ts = hourly[-1].timestamp_ms
        if last_processed == 0:
            # Warm-up candles are not retrospectively traded. The simulator begins
            # generating events only from the first candle processed after startup.
            self.db.set_meta(cursor_key, latest_hourly_ts)
        elif latest_hourly_ts > last_processed:
            start_index = next(
                (
                    i for i, candle in enumerate(hourly)
                    if candle.timestamp_ms > last_processed
                ),
                len(hourly),
            )
            for index in range(start_index, len(hourly)):
                if index + 1 < 2_162 or index < 2_161:
                    continue
                current_z = hourly_return_zscore(hourly[: index + 1])
                previous_z = hourly_return_zscore(hourly[:index])
                event_candle = hourly[index]
                event_ts = event_candle.timestamp_ms + HOURLY_INTERVAL_MS
                daily_at_event = [
                    candle for candle in daily
                    if candle.timestamp_ms + DAILY_INTERVAL_MS <= event_ts
                ]
                if len(daily_at_event) >= 361:
                    try:
                        event_trend = replay_donchian_ensemble(daily_at_event)
                    except ValueError:
                        event_trend = None
                else:
                    event_trend = None
                long_votes = event_trend.long_votes if event_trend else 0
                short_votes = event_trend.short_votes if event_trend else 0
                event = make_pullback_event(
                    symbol=symbol,
                    candle=event_candle,
                    current_z_score=current_z,
                    previous_z_score=previous_z,
                    long_votes=long_votes,
                    short_votes=short_votes,
                    quote_turnover_24h_usdt=_turnover_at(self.db, symbol, event_ts),
                )
                if event is not None:
                    candidate_id = stable_id(
                        "pullback", symbol, event.direction, event.event_timestamp_ms
                    )
                    if self.db.upsert_candidate(
                        candidate_id=candidate_id,
                        symbol=symbol,
                        side=event.direction,
                        event_ts=event.event_timestamp_ms,
                        expiry_ts=event.expiry_timestamp_ms,
                        z_score=event.z_score,
                        event_votes=event.trend_votes,
                        turnover_24h=event.quote_turnover_24h_usdt,
                    ):
                        new_events += 1
            self.db.set_meta(cursor_key, latest_hourly_ts)

        current_long_votes = ensemble.long_votes
        current_short_votes = ensemble.short_votes
        pending = self.db.connection.execute(
            """SELECT * FROM candidates
               WHERE symbol=? AND status='PENDING'
               ORDER BY event_ts,candidate_id""",
            (symbol,),
        ).fetchall()
        for row in pending:
            event = PullbackEvent(
                symbol=symbol,
                direction=row["side"],
                event_timestamp_ms=int(row["event_ts"]),
                expiry_timestamp_ms=int(row["expiry_ts"]),
                z_score=float(row["z_score"]),
                trend_votes=int(row["event_votes"]),
                quote_turnover_24h_usdt=(
                    float(row["turnover_24h"])
                    if row["turnover_24h"] is not None else None
                ),
            )
            votes = current_long_votes if event.direction == "long" else current_short_votes
            if votes < 5:
                self.db.terminal_candidate(
                    row["candidate_id"], event_ts=now_ms, status="REJECTED",
                    reason="directional_daily_trend_majority_lost_before_pairing",
                )
                rejections += 1
                continue
            confirmed = self._confirm_with_historical_trend(
                event, hourly, daily
            )
            if confirmed is not None:
                self.db.confirm_candidate(
                    row["candidate_id"],
                    confirmation_ts=confirmed.confirmation_timestamp_ms,
                    trend_votes=confirmed.trend_votes,
                )
                confirmations += 1
                if now_ms > event.expiry_timestamp_ms:
                    self.db.terminal_candidate(
                        row["candidate_id"], event_ts=now_ms, status="EXPIRED",
                        reason="confirmation_window_elapsed_before_live_pairing",
                    )
                    expirations += 1
                continue
            if now_ms > event.expiry_timestamp_ms:
                self.db.terminal_candidate(
                    row["candidate_id"], event_ts=now_ms, status="EXPIRED",
                    reason="no_confirmation_within_four_completed_hours",
                )
                expirations += 1

        return new_events, confirmations, expirations, rejections

    def process_symbols(self, symbols: list[str], now_ms: int) -> SignalStats:
        new_events = confirmations = expirations = rejections = 0
        for symbol in symbols:
            a, b, c, d = self.process_symbol(symbol, now_ms)
            new_events += a
            confirmations += b
            expirations += c
            rejections += d
        counts = self.db.candidate_counts()
        return SignalStats(
            symbols_processed=len(symbols),
            new_events=new_events,
            confirmations=confirmations,
            expirations=expirations,
            rejections=rejections,
            candidates_pending=counts.get("PENDING", 0),
            candidates_confirmed=counts.get("CONFIRMED", 0),
        )

    def select_pair(self, now_ms: int) -> CandidatePair | None:
        rows = self.db.connection.execute(
            """SELECT * FROM candidates
               WHERE status='CONFIRMED' AND consumed_pair_id IS NULL
               ORDER BY event_ts,symbol""",
        ).fetchall()
        longs: list[Candidate] = []
        shorts: list[Candidate] = []
        long_votes: dict[str, int] = {}
        short_votes: dict[str, int] = {}
        for row in rows:
            symbol = str(row["symbol"])
            if symbol not in long_votes:
                votes = current_directional_votes(self.db, symbol)
                if votes is None:
                    long_votes[symbol] = 0
                    short_votes[symbol] = 0
                else:
                    long_votes[symbol], short_votes[symbol] = votes
            candidate = Candidate(
                symbol=symbol,
                direction=row["side"],
                event_timestamp_ms=int(row["event_ts"]),
                confirmation_timestamp_ms=int(row["confirmation_ts"]),
                expiry_timestamp_ms=int(row["expiry_ts"]),
                z_score=float(row["z_score"]),
                trend_votes=int(row["confirmation_votes"] or 0),
                quote_turnover_24h_usdt=(
                    float(row["turnover_24h"])
                    if row["turnover_24h"] is not None else None
                ),
            )
            votes = (
                long_votes[symbol] if candidate.direction == "long"
                else short_votes[symbol]
            )
            if now_ms > candidate.expiry_timestamp_ms:
                self.db.terminal_candidate(
                    row["candidate_id"], event_ts=now_ms, status="EXPIRED",
                    reason="candidate_expired_before_pair_selection",
                )
            elif votes < 5:
                self.db.terminal_candidate(
                    row["candidate_id"], event_ts=now_ms, status="REJECTED",
                    reason="daily_trend_majority_lost_before_pair_selection",
                )
            elif candidate.direction == "long":
                longs.append(candidate)
            else:
                shorts.append(candidate)
        return select_candidate_pair(
            longs, shorts, now_ms=now_ms,
            current_long_votes=long_votes,
            current_short_votes=short_votes,
        )

    def consume_pair(self, pair: CandidatePair, pair_id: str) -> None:
        """Consume the exact two candidate signals after the path entries succeed."""
        candidate_ids = [
            stable_id(
                "pullback", pair.long_candidate.symbol, "long",
                pair.long_candidate.event_timestamp_ms,
            ),
            stable_id(
                "pullback", pair.short_candidate.symbol, "short",
                pair.short_candidate.event_timestamp_ms,
            ),
        ]
        with self.db.transaction() as connection:
            for candidate_id in candidate_ids:
                connection.execute(
                    """UPDATE candidates SET status='CONSUMED',consumed_pair_id=?
                       WHERE candidate_id=? AND status='CONFIRMED'""",
                    (pair_id, candidate_id),
                )
                self.db.append_event(
                    event_ts=pair.selected_timestamp_ms,
                    path="shared",
                    event_type="CANDIDATE_CONSUMED",
                    reference_id=f"{pair_id}:{candidate_id}",
                    details={"candidate_id": candidate_id, "pair_id": pair_id},
                )
