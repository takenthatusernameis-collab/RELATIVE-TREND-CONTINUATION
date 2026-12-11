"""Public-read-only Bitget futures market-data adapter.

This module intentionally has no authentication or private/order endpoints.
"""
from __future__ import annotations

import json
import random
import threading
import time
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .models import BookLevel, BookSnapshot, Candle


class BitgetAPIError(RuntimeError):
    """Raised for HTTP, transport, or Bitget application errors."""


class BitgetPublicClient:
    BASE_URL = "https://api.bitget.com"
    SUCCESS_CODE = "00000"

    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        requests_per_second: float = 8.0,
        max_retries: int = 5,
        user_agent: str = "relative-trend-continuation-paper/0.1",
    ) -> None:
        if timeout_seconds <= 0 or requests_per_second <= 0 or max_retries < 0:
            raise ValueError("invalid Bitget client configuration")
        self.timeout_seconds = timeout_seconds
        self.minimum_request_interval = 1.0 / requests_per_second
        self.max_retries = max_retries
        self.user_agent = user_agent
        self._lock = threading.Lock()
        self._last_request_started = 0.0

    def _pace_request(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait_seconds = (
                self.minimum_request_interval - (now - self._last_request_started)
            )
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            self._last_request_started = time.monotonic()

    @staticmethod
    def _retry_after_seconds(error: HTTPError) -> float | None:
        value = error.headers.get("Retry-After") if error.headers else None
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value).timestamp()
                return max(0.0, retry_at - time.time())
            except (TypeError, ValueError, OverflowError):
                return None

    def get_json(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
    ) -> dict[str, Any]:
        if not path.startswith("/"):
            raise ValueError("Bitget endpoint path must begin with /")
        query = urlencode(
            {key: value for key, value in (params or {}).items() if value is not None}
        )
        url = f"{self.BASE_URL}{path}" + (f"?{query}" if query else "")
        request = Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": self.user_agent,
            },
            method="GET",
        )

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._pace_request()
            try:
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    status = int(response.status)
                    raw = response.read()
                if status < 200 or status >= 300:
                    raise BitgetAPIError(f"Bitget HTTP status {status} for {path}")
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise BitgetAPIError(f"Bitget returned a non-object payload for {path}")
                code = str(payload.get("code", ""))
                if code != self.SUCCESS_CODE:
                    raise BitgetAPIError(
                        f"Bitget application error for {path}: "
                        f"code={code!r}, msg={payload.get('msg')!r}"
                    )
                return payload
            except HTTPError as exc:
                last_error = exc
                retryable = exc.code == 429 or 500 <= exc.code <= 599
                if not retryable or attempt >= self.max_retries:
                    raise BitgetAPIError(
                        f"Bitget HTTP {exc.code} for {path}"
                    ) from exc
                delay = self._retry_after_seconds(exc)
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    raise BitgetAPIError(
                        f"Bitget transport/JSON failure for {path}: {exc}"
                    ) from exc
                delay = None

            if delay is None:
                delay = min(20.0, 0.5 * (2**attempt))
                delay += random.uniform(0.0, min(0.5, delay * 0.1))
            time.sleep(delay)

        raise BitgetAPIError(f"Bitget request failed: {last_error}")

    def get_contracts(self, product_type: str) -> list[dict[str, Any]]:
        payload = self.get_json(
            "/api/v2/mix/market/contracts",
            {"productType": product_type},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise BitgetAPIError("contract response must be a list of objects")
        return rows

    def get_all_tickers(self, product_type: str) -> list[dict[str, Any]]:
        payload = self.get_json(
            "/api/v2/mix/market/tickers",
            {"productType": product_type},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise BitgetAPIError("ticker response must be a list of objects")
        request_time = payload.get("requestTime")
        for row in rows:
            if "ts" not in row and request_time not in (None, ""):
                row["__request_time_ms"] = str(request_time)
        return rows

    def get_depth(
        self,
        symbol: str,
        product_type: str = "USDT-FUTURES",
    ) -> BookSnapshot:
        """Fetch current V3 futures depth using the USDT-FUTURES base-coin convention.

        Bitget's V3 order-book schema calls the level size only "quantity".
        Its USDT/USDC-Futures order quantity and non-COIN public fill size are
        documented in base coin; this adapter maps USDT-FUTURES depth sizes to
        base coin on that cross-endpoint consistency basis. This is an explicit
        inference, not a unit label emitted by the order-book response.
        """
        if product_type != "USDT-FUTURES":
            raise ValueError(
                "base-coin depth mapping is enabled only for USDT-FUTURES"
            )
        payload = self.get_json(
            "/api/v3/market/orderbook",
            {
                "category": product_type,
                "symbol": symbol,
                "limit": "1000",
            },
        )
        received_timestamp_ms = time.time_ns() // 1_000_000
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BitgetAPIError("V3 order-book response data is not an object")
        try:
            bids = tuple(
                BookLevel(
                    price=Decimal(str(row[0])),
                    base_quantity=Decimal(str(row[1])),
                )
                for row in data["b"]
            )
            asks = tuple(
                BookLevel(
                    price=Decimal(str(row[0])),
                    base_quantity=Decimal(str(row[1])),
                )
                for row in data["a"]
            )
            timestamp = int(data["ts"])
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise BitgetAPIError(f"invalid V3 order-book schema for {symbol}") from exc
        return BookSnapshot(
            symbol=symbol,
            timestamp_ms=timestamp,
            bids=bids,
            asks=asks,
            quantity_unit="base_coin",
            received_timestamp_ms=received_timestamp_ms,
        )

    def get_history_candles(
        self,
        *,
        symbol: str,
        product_type: str,
        granularity: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 200,
    ) -> list[Candle]:
        if start_time_ms < 0 or end_time_ms <= start_time_ms:
            raise ValueError("invalid candle history time range")
        if not 1 <= limit <= 200:
            raise ValueError("Bitget V2 history candle limit must be in [1, 200]")
        payload = self.get_json(
            "/api/v2/mix/market/history-candles",
            {
                "symbol": symbol,
                "productType": product_type,
                "granularity": granularity,
                "startTime": start_time_ms,
                "endTime": end_time_ms,
                "limit": limit,
            },
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetAPIError(f"candle response data is not a list for {symbol}")
        candles: list[Candle] = []
        for row in rows:
            if not isinstance(row, list) or len(row) < 5:
                raise BitgetAPIError(f"invalid candle row for {symbol}: {row!r}")
            try:
                candles.append(
                    Candle(
                        timestamp_ms=int(row[0]),
                        open=float(row[1]),
                        high=float(row[2]),
                        low=float(row[3]),
                        close=float(row[4]),
                        base_volume=float(row[5]) if len(row) > 5 else 0.0,
                        quote_volume=float(row[6]) if len(row) > 6 else 0.0,
                    )
                )
            except (TypeError, ValueError, OverflowError) as exc:
                raise BitgetAPIError(f"invalid candle values for {symbol}") from exc
        return sorted(candles, key=lambda candle: candle.timestamp_ms)

    def get_current_funding(
        self,
        *,
        category: str = "USDT-FUTURES",
        symbol: str,
    ) -> dict[str, Any]:
        payload = self.get_json(
            "/api/v3/market/current-fund-rate",
            {"category": category, "symbol": symbol},
        )
        data = payload.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise BitgetAPIError(f"current funding response is empty or invalid for {symbol}")
        return data[0]

    def get_funding_history(
        self,
        *,
        category: str = "USDT-FUTURES",
        symbol: str,
        cursor: int = 1,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], str | None]:
        if cursor < 1 or not 1 <= limit <= 100:
            raise ValueError("invalid Bitget funding history cursor or page limit")
        payload = self.get_json(
            "/api/v3/market/history-fund-rate",
            {
                "category": category,
                "symbol": symbol,
                "cursor": cursor,
                "limit": limit,
            },
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BitgetAPIError(f"funding history response is invalid for {symbol}")
        rows = data.get("resultList")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise BitgetAPIError(f"funding history resultList is invalid for {symbol}")
        next_cursor = data.get("nextCursor")
        if next_cursor in (None, "") and len(rows) == limit and cursor < 100:
            # Bitget documents cursor as a page number; older responses omit nextCursor.
            next_cursor = cursor + 1
        return (
            rows,
            None if next_cursor in (None, "") else str(next_cursor),
        )


    def get_history_mark_candles(
        self,
        *,
        symbol: str,
        product_type: str = "USDT-FUTURES",
        granularity: str = "1m",
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 200,
    ) -> list[Candle]:
        """Get historical mark-price candles; caller validates exact settlement alignment."""
        if start_time_ms < 0 or end_time_ms <= start_time_ms:
            raise ValueError("invalid mark candle history range")
        if not 1 <= limit <= 200:
            raise ValueError("Bitget V2 mark candle limit must be in [1, 200]")
        payload = self.get_json(
            "/api/v2/mix/market/history-mark-candles",
            {
                "symbol": symbol,
                "productType": product_type,
                "granularity": granularity,
                "startTime": start_time_ms,
                "endTime": end_time_ms,
                "limit": limit,
            },
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetAPIError(f"mark candle response data is not a list for {symbol}")
        candles: list[Candle] = []
        for row in rows:
            if not isinstance(row, list) or len(row) < 5:
                raise BitgetAPIError(f"invalid mark candle row for {symbol}: {row!r}")
            try:
                candles.append(
                    Candle(
                        timestamp_ms=int(row[0]),
                        open=float(row[1]),
                        high=float(row[2]),
                        low=float(row[3]),
                        close=float(row[4]),
                        base_volume=float(row[5]) if len(row) > 5 else 0.0,
                        quote_volume=float(row[6]) if len(row) > 6 else 0.0,
                    )
                )
            except (TypeError, ValueError, OverflowError) as exc:
                raise BitgetAPIError(f"invalid mark candle values for {symbol}") from exc
        return sorted(candles, key=lambda candle: candle.timestamp_ms)
