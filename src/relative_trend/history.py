"""Resumable Bitget candle ingestion for the live paper simulator."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from collections.abc import Sequence
from typing import Any

from .bitget import BitgetPublicClient
from .models import Candle
from .paper import PaperDatabase

HOUR_MS = 60 * 60 * 1000
DAY_MS = 24 * HOUR_MS
HOURLY_REQUIRED = 2_163
DAILY_REQUIRED = 361
HOURLY_PAGE_CANDLES = 180
DAILY_PAGE_CANDLES = 80


@dataclass(frozen=True, slots=True)
class CollectionStats:
    symbols_seen: int
    symbols_processed: int
    pages_requested: int
    pages_skipped: int
    candles_written: int
    errors: int
    readiness: dict[str, int]


def latest_completed_open(now_ms: int, interval_ms: int) -> int:
    if now_ms <= 0 or interval_ms <= 0:
        raise ValueError("timestamps and intervals must be positive")
    return (now_ms // interval_ms) * interval_ms - interval_ms


def split_candle_ranges(
    start_ms: int,
    end_exclusive_ms: int,
    *,
    interval_ms: int,
    max_candles: int,
) -> list[tuple[int, int]]:
    """Build deterministic, non-overlapping, candle-aligned request ranges."""
    if (
        start_ms <= 0
        or end_exclusive_ms <= start_ms
        or interval_ms <= 0
        or max_candles <= 0
        or start_ms % interval_ms
        or end_exclusive_ms % interval_ms
    ):
        raise ValueError("history range must be positive and candle aligned")
    span = interval_ms * max_candles
    ranges: list[tuple[int, int]] = []
    cursor = start_ms
    while cursor < end_exclusive_ms:
        end = min(cursor + span, end_exclusive_ms)
        ranges.append((cursor, end))
        cursor = end
    return ranges


def extract_listing_timestamp_ms(raw: dict[str, Any]) -> int | None:
    """Read only an explicit exchange listing/first-trading timestamp."""
    for key in ("launchTime", "openTime", "openTimeMs", "listingTime", "createdTime"):
        value = raw.get(key)
        if value in (None, "") or isinstance(value, bool):
            continue
        try:
            number = int(str(value))
        except (TypeError, ValueError, OverflowError):
            continue
        if number <= 0:
            continue
        if number < 10**11:
            number *= 1000
        if number > 0:
            return number
    return None


def _canonical_hash(candles: Sequence[Candle]) -> str:
    payload = [
        [
            c.timestamp_ms, c.open, c.high, c.low, c.close,
            c.base_volume, c.quote_volume,
        ]
        for c in candles
    ]
    encoded = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _is_aligned(candle: Candle, interval_ms: int) -> bool:
    return candle.timestamp_ms % interval_ms == 0



def _group_missing(
    timestamps: Sequence[int], interval_ms: int, max_candles: int
) -> list[tuple[int, int]]:
    """Group missing candle opens into aligned, bounded inclusive ranges."""
    if interval_ms <= 0 or max_candles <= 0:
        raise ValueError("interval and page size must be positive")
    ordered = sorted(set(timestamps))
    if not ordered:
        return []
    groups: list[tuple[int, int]] = []
    first = prior = ordered[0]
    for timestamp in ordered[1:]:
        count = (prior - first) // interval_ms + 1
        if timestamp != prior + interval_ms or count >= max_candles:
            groups.append((first, prior))
            first = timestamp
        prior = timestamp
    groups.append((first, prior))
    return groups


class HistoryCollector:
    """One serialized writer; successful pages are durable checkpoints."""

    def __init__(
        self,
        client: BitgetPublicClient,
        database: PaperDatabase,
        *,
        product_type: str = "USDT-FUTURES",
    ) -> None:
        self.client = client
        self.db = database
        self.product_type = product_type

    def _page_is_complete(self, symbol: str, interval: str, start: int, end: int) -> bool:
        row = self.db.connection.execute(
            """SELECT status FROM history_pages
               WHERE symbol=? AND interval=? AND start_ms=? AND end_ms=?""",
            (symbol, interval, start, end),
        ).fetchone()
        return row is not None and row["status"] == "SUCCESS"

    def _collect_range(
        self,
        *,
        symbol: str,
        granularity: str,
        interval_ms: int,
        start_ms: int,
        end_exclusive_ms: int,
        max_candles: int,
        now_ms: int,
    ) -> tuple[int, int, int]:
        requested = skipped = written = 0
        ranges = split_candle_ranges(
            start_ms, end_exclusive_ms,
            interval_ms=interval_ms, max_candles=max_candles,
        )
        for start, end in ranges:
            if self._page_is_complete(symbol, granularity, start, end):
                skipped += 1
                continue
            requested += 1
            try:
                # The API's endTime boundary can include an adjacent older candle.
                # Filter locally to [start,end), then persist the aligned window.
                response = self.client.get_history_candles(
                    symbol=symbol,
                    product_type=self.product_type,
                    granularity=granularity,
                    start_time_ms=start,
                    end_time_ms=end,
                    limit=200,
                )
                unique: dict[int, Candle] = {}
                for candle in response:
                    if not _is_aligned(candle, interval_ms):
                        raise ValueError(
                            f"{granularity} candle timestamp is not interval aligned"
                        )
                    if start <= candle.timestamp_ms < end:
                        prior = unique.get(candle.timestamp_ms)
                        if prior is not None and prior != candle:
                            raise ValueError("conflicting duplicate candle timestamp in API page")
                        unique[candle.timestamp_ms] = candle
                candles = [unique[key] for key in sorted(unique)]
                # Detect source revisions at already-persisted timestamps. A corrected
                # candle is not silently allowed to rewrite a prior signal's inputs.
                for candle in candles:
                    existing = self.db.connection.execute(
                        """SELECT open,high,low,close,base_volume,quote_volume
                           FROM candles WHERE symbol=? AND interval=? AND timestamp_ms=?""",
                        (symbol, granularity, candle.timestamp_ms),
                    ).fetchone()
                    if existing is not None:
                        old = tuple(float(existing[key]) for key in (
                            "open", "high", "low", "close", "base_volume", "quote_volume"
                        ))
                        new = (
                            candle.open, candle.high, candle.low, candle.close,
                            candle.base_volume, candle.quote_volume,
                        )
                        if old != new:
                            raise ValueError(
                                f"source revision conflicts with stored {granularity} candle "
                                f"at {candle.timestamp_ms}"
                            )
                digest = _canonical_hash(candles)
                self.db.record_candle_page(
                    symbol=symbol, interval=granularity, start_ms=start,
                    end_ms=end, candles=candles, response_hash=digest, fetched_ts=now_ms,
                )
                expected = (end - start) // interval_ms
                if len(candles) != expected or any(
                    right.timestamp_ms - left.timestamp_ms != interval_ms
                    for left, right in zip(candles, candles[1:], strict=False)
                ):
                    self.db.connection.execute(
                        """UPDATE history_pages SET status='PARTIAL',
                           error=? WHERE symbol=? AND interval=? AND start_ms=? AND end_ms=?""",
                        (
                            f"coverage {len(candles)}/{expected}; missing or irregular bars",
                            symbol, granularity, start, end,
                        ),
                    )
                    self.db.connection.commit()
                written += len(candles)
            except Exception as exc:
                self.db.record_page_error(
                    symbol=symbol, interval=granularity,
                    start_ms=start, end_ms=end, fetched_ts=now_ms,
                    error=f"{type(exc).__name__}: {exc}",
                )
        return requested, skipped, written

    def _sync_symbol(self, symbol: str, now_ms: int) -> tuple[int, int, int, int]:
        instrument = self.db.connection.execute(
            "SELECT raw_json FROM instruments WHERE symbol=?", (symbol,)
        ).fetchone()
        if instrument is None:
            return 0, 0, 0, 1
        raw = json.loads(instrument["raw_json"])
        launch_ms = extract_listing_timestamp_ms(raw)
        latest_day = latest_completed_open(now_ms, DAY_MS)
        latest_hour = latest_completed_open(now_ms, HOUR_MS)
        requested = skipped = written = errors = 0

        # Daily Donchian states are path-dependent. Replay from the first full
        # post-listing UTC day. Recompute missing timestamps rather than assuming
        # a later candle proves earlier pages were complete.
        daily_rows = self.db.candles(symbol, "1Dutc")
        if launch_ms is not None:
            daily_start = ((launch_ms + DAY_MS - 1) // DAY_MS) * DAY_MS
            if daily_start <= latest_day:
                existing_daily = {c.timestamp_ms for c in daily_rows}
                missing_daily = [
                    ts for ts in range(daily_start, latest_day + 1, DAY_MS)
                    if ts not in existing_daily
                ]
                for hole_start, hole_end in _group_missing(
                    missing_daily, DAY_MS, DAILY_PAGE_CANDLES
                ):
                    a, b, c = self._collect_range(
                        symbol=symbol, granularity="1Dutc", interval_ms=DAY_MS,
                        start_ms=hole_start, end_exclusive_ms=hole_end + DAY_MS,
                        max_candles=DAILY_PAGE_CANDLES, now_ms=now_ms,
                    )
                    requested += a
                    skipped += b
                    written += c
        else:
            errors += 1
            self.db.connection.execute(
                "UPDATE instruments SET last_error=? WHERE symbol=?",
                ("explicit listing timestamp unavailable; full daily trend replay blocked", symbol),
            )
            self.db.connection.commit()

        # Pullback z-scores require the latest 2,163 completed hourly candles.
        # Repair holes in that rolling window and append newly completed bars.
        target_hour_start = latest_hour - (HOURLY_REQUIRED - 1) * HOUR_MS
        hourly_rows = self.db.candles(
            symbol, "1H", limit=HOURLY_REQUIRED + 2
        )
        existing_hourly = {c.timestamp_ms for c in hourly_rows}
        missing_hourly = [
            ts for ts in range(target_hour_start, latest_hour + 1, HOUR_MS)
            if ts not in existing_hourly
        ]
        for hole_start, hole_end in _group_missing(
            missing_hourly, HOUR_MS, HOURLY_PAGE_CANDLES
        ):
            a, b, c = self._collect_range(
                symbol=symbol, granularity="1H", interval_ms=HOUR_MS,
                start_ms=hole_start, end_exclusive_ms=hole_end + HOUR_MS,
                max_candles=HOURLY_PAGE_CANDLES, now_ms=now_ms,
            )
            requested += a
            skipped += b
            written += c

        daily_rows = self.db.candles(symbol, "1Dutc")
        hourly_rows = self.db.candles(
            symbol, "1H", limit=HOURLY_REQUIRED + 2
        )
        daily_start_expected = (
            ((launch_ms + DAY_MS - 1) // DAY_MS) * DAY_MS
            if launch_ms is not None else None
        )
        daily_ready = (
            daily_start_expected is not None
            and len(daily_rows) >= DAILY_REQUIRED
            and daily_rows[0].timestamp_ms == daily_start_expected
            and all(
                b.timestamp_ms - a.timestamp_ms == DAY_MS
                for a, b in zip(daily_rows, daily_rows[1:], strict=False)
            )
            and daily_rows[-1].timestamp_ms == latest_day
        )
        recent_hourly = hourly_rows[-HOURLY_REQUIRED:]
        hourly_ready = (
            len(recent_hourly) == HOURLY_REQUIRED
            and recent_hourly[0].timestamp_ms == target_hour_start
            and recent_hourly[-1].timestamp_ms == latest_hour
            and all(
                b.timestamp_ms - a.timestamp_ms == HOUR_MS
                for a, b in zip(recent_hourly, recent_hourly[1:], strict=False)
            )
        )
        metadata = self.db.connection.execute(
            "SELECT execution_metadata_complete FROM instruments WHERE symbol=?",
            (symbol,),
        ).fetchone()
        readiness = (
            "SIGNAL_READY" if daily_ready and hourly_ready
            else "HISTORY_PARTIAL" if daily_rows or hourly_rows
            else "HISTORY_PENDING"
        )
        if metadata is None or not metadata["execution_metadata_complete"]:
            if readiness == "SIGNAL_READY":
                readiness = "SIGNAL_READY"
        self.db.update_readiness(
            symbol, daily_count=len(daily_rows), hourly_count=len(hourly_rows),
            readiness=readiness,
            error=None if readiness == "SIGNAL_READY" else (
                self.db.connection.execute(
                    "SELECT last_error FROM instruments WHERE symbol=?", (symbol,)
                ).fetchone()["last_error"]
            ),
        )
        if not daily_ready or not hourly_ready:
            errors += 1
        return requested, skipped, written, errors

    def process_batch(self, now_ms: int, batch_size: int = 20) -> CollectionStats:
        if now_ms <= 0 or batch_size <= 0:
            raise ValueError("now_ms and batch_size must be positive")
        symbols = self.db.eligible_symbols()
        total = len(symbols)
        if not total:
            return CollectionStats(0, 0, 0, 0, 0, 0, self.db.instrument_counts())
        cursor = int(self.db.get_meta("history_symbol_cursor", "0") or "0") % total
        chosen = [symbols[(cursor + index) % total] for index in range(min(batch_size, total))]
        self.db.set_meta("history_symbol_cursor", (cursor + len(chosen)) % total)
        processed = pages = skipped = written = errors = 0
        for symbol in chosen:
            a, b, c, e = self._sync_symbol(symbol, now_ms)
            pages += a
            skipped += b
            written += c
            errors += e
            processed += 1
        return CollectionStats(
            symbols_seen=total, symbols_processed=processed,
            pages_requested=pages, pages_skipped=skipped,
            candles_written=written, errors=errors,
            readiness=self.db.instrument_counts(),
        )


    def process_ready_batch(self, now_ms: int, batch_size: int = 100) -> CollectionStats:
        """Refresh recent closed bars for signal-ready symbols on a rotating cursor."""
        if now_ms <= 0 or batch_size <= 0:
            raise ValueError("now_ms and batch_size must be positive")
        symbols = self.db.ready_symbols()
        total = len(symbols)
        if not total:
            return CollectionStats(0, 0, 0, 0, 0, 0, self.db.instrument_counts())
        cursor = int(self.db.get_meta("signal_refresh_cursor", "0") or "0") % total
        chosen = [symbols[(cursor + index) % total] for index in range(min(batch_size, total))]
        self.db.set_meta("signal_refresh_cursor", (cursor + len(chosen)) % total)
        processed = pages = skipped = written = errors = 0
        for symbol in chosen:
            a, b, c, e = self._sync_symbol(symbol, now_ms)
            pages += a
            skipped += b
            written += c
            errors += e
            processed += 1
        return CollectionStats(
            symbols_seen=total, symbols_processed=processed,
            pages_requested=pages, pages_skipped=skipped,
            candles_written=written, errors=errors,
            readiness=self.db.instrument_counts(),
        )

    def sync_symbols(self, symbols: list[str], now_ms: int) -> CollectionStats:
        """Refresh the latest closed bars for held positions before risk management."""
        if now_ms <= 0:
            raise ValueError("now_ms must be positive")
        pages = skipped = written = errors = processed = 0
        for symbol in sorted(set(symbols)):
            exists = self.db.connection.execute(
                "SELECT 1 FROM instruments WHERE symbol=?", (symbol,)
            ).fetchone()
            if exists is None:
                errors += 1
                continue
            # Held instruments continue to refresh for exit/risk management even
            # after they cease to qualify for new entries.
            a, b, c, e = self._sync_symbol(symbol, now_ms)
            pages += a
            skipped += b
            written += c
            errors += e
            processed += 1
        return CollectionStats(
            symbols_seen=len(set(symbols)), symbols_processed=processed,
            pages_requested=pages, pages_skipped=skipped,
            candles_written=written, errors=errors,
            readiness=self.db.instrument_counts(),
        )
