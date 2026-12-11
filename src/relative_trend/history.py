"""Resumable Bitget candle ingestion for the live paper simulator."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Sequence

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
                    for left, right in zip(candles, candles[1:])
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
        # post-listing UTC day instead of warm-starting a model at an arbitrary
        # rolling window. If Bitget exposes no listing time, retain the symbol
        # but do not claim its trend state is complete.
        daily_rows = self.db.candles(symbol, "1Dutc")
        if launch_ms is not None:
            daily_start = ((launch_ms + DAY_MS - 1) // DAY_MS) * DAY_MS
            daily_next = daily_rows[-1].timestamp_ms + DAY_MS if daily_rows else daily_start
            daily_start = max(daily_start, daily_next)
            if daily_start <= latest_day:
                a, b, c = self._collect_range(
                    symbol=symbol, granularity="1Dutc", interval_ms=DAY_MS,
                    start_ms=daily_start, end_exclusive_ms=latest_day + DAY_MS,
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

        # The pullback engine needs the latest 2,163 completed hourly candles.
        # Keep older records for audit, but only backfill the exact warm-up window
        # on first use and then append new completed bars incrementally.
        hourly_rows = self.db.candles(symbol, "1H")
        target_hour_start = latest_hour - (HOURLY_REQUIRED - 1) * HOUR_MS
        if hourly_rows:
            hourly_start = max(
                target_hour_start, hourly_rows[-1].timestamp_ms + HOUR_MS
            )
        else:
            hourly_start = target_hour_start
        if hourly_start <= latest_hour:
            a, b, c = self._collect_range(
                symbol=symbol, granularity="1H", interval_ms=HOUR_MS,
                start_ms=hourly_start, end_exclusive_ms=latest_hour + HOUR_MS,
                max_candles=HOURLY_PAGE_CANDLES, now_ms=now_ms,
            )
            requested += a
            skipped += b
            written += c

        daily_rows = self.db.candles(symbol, "1Dutc")
        hourly_rows = self.db.candles(
            symbol, "1H", limit=HOURLY_REQUIRED + 2
        )
        daily_ready = (
            launch_ms is not None
            and len(daily_rows) >= DAILY_REQUIRED
            and all(
                b.timestamp_ms - a.timestamp_ms == DAY_MS
                for a, b in zip(daily_rows, daily_rows[1:])
            )
            and daily_rows[-1].timestamp_ms == latest_day
        )
        hourly_ready = (
            len(hourly_rows) >= HOURLY_REQUIRED
            and all(
                b.timestamp_ms - a.timestamp_ms == HOUR_MS
                for a, b in zip(hourly_rows[-HOURLY_REQUIRED:], hourly_rows[-HOURLY_REQUIRED+1:])
            )
            and hourly_rows[-1].timestamp_ms == latest_hour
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
