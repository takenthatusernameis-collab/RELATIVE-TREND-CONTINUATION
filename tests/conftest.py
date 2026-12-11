# ruff: noqa: I001 -- pytest fixture imports remain a single isolated block.
from __future__ import annotations

from relative_trend.models import Candle


DAY_MS = 86_400_000
HOUR_MS = 3_600_000


def candles_from_closes(
    closes: list[float],
    *,
    interval_ms: int,
    start_ms: int = 1_700_000_000_000,
) -> list[Candle]:
    candles: list[Candle] = []
    previous = closes[0]
    for index, close in enumerate(closes):
        open_price = previous
        high = max(open_price, close) * 1.001
        low = min(open_price, close) * 0.999
        candles.append(
            Candle(
                timestamp_ms=start_ms + index * interval_ms,
                open=open_price,
                high=high,
                low=low,
                close=close,
                base_volume=10.0,
                quote_volume=1_000.0,
            )
        )
        previous = close
    return candles
