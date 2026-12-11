from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

from relative_trend.engine import PaperEngine
from relative_trend.models import Candle
from relative_trend.paper import PATHS, PaperDatabase

ENTRY_TS = 1_800_000_000_000
NOW = ENTRY_TS + 120 * 24 * 60 * 60 * 1000


def _database(path) -> PaperDatabase:
    db = PaperDatabase(path)
    db.initialize_portfolios(ENTRY_TS)
    legs = [
        {
            "symbol": "AAAUSDT",
            "side": "long",
            "quantity": "0.5",
            "price": "100",
            "fee": "0.03",
        },
        {
            "symbol": "BBBUSDT",
            "side": "short",
            "quantity": "1",
            "price": "50",
            "fee": "0.03",
        },
    ]
    db.open_pairs_atomically(
        pair_id="funding-test-pair",
        event_ts=ENTRY_TS,
        paths={
            "equal_exposure": {"legs": legs, "details": {}},
            "inverse_volatility": {"legs": legs, "details": {}},
        },
    )
    return db


class InvalidCursorClient:
    def __init__(self) -> None:
        self.requests: list[tuple[str, int, int]] = []

    def get_funding_history(
        self, *, category: str, symbol: str, cursor: int, limit: int
    ):
        assert category == "USDT-FUTURES"
        self.requests.append((symbol, cursor, limit))
        rows = [
            {
                "fundingRateTimestamp": str(NOW + 1_000 + index),
                "fundingRate": "0.0001",
            }
            for index in range(limit)
        ]
        return rows, "not-a-page-number"

    def get_history_mark_candles(self, **kwargs):
        raise AssertionError("future funding records must not request settlement marks")


class ExhaustedHistoryClient:
    def __init__(self) -> None:
        self.requests: list[tuple[str, int, int]] = []
        self.mark_requests: list[str] = []

    def get_funding_history(
        self, *, category: str, symbol: str, cursor: int, limit: int
    ):
        assert category == "USDT-FUTURES"
        self.requests.append((symbol, cursor, limit))
        return [
            {
                "fundingRateTimestamp": str(NOW - 60 * 60 * 1000),
                "fundingRate": "0.0001",
            }
        ], None

    def get_history_mark_candles(self, *, symbol: str, **kwargs):
        self.mark_requests.append(symbol)
        # No exact mark fixture: the funding record remains visible but unapplied.
        return []


def test_invalid_funding_cursor_does_not_advance_scan_watermark(tmp_path) -> None:
    db = _database(tmp_path / "paper.sqlite3")
    client = InvalidCursorClient()
    try:
        engine = PaperEngine(db, client, SimpleNamespace())
        stats = engine.settle_funding(NOW)

        assert stats == {
            "symbols": 2,
            "records": 200,
            "applied": 0,
            "missing_marks": 0,
            "gaps": 2,
        }
        assert {item[0] for item in client.requests} == {"AAAUSDT", "BBBUSDT"}
        assert all(cursor == 1 and limit == 100 for _, cursor, limit in client.requests)
        assert db.get_meta("funding_scanned_through:AAAUSDT") is None
        assert db.get_meta("funding_scanned_through:BBBUSDT") is None
        incomplete = [
            row for row in db.event_rows()
            if row["event_type"] == "FUNDING_HISTORY_SCAN_INCOMPLETE"
        ]
        assert len(incomplete) == 2
    finally:
        db.close()


def test_exhausted_funding_window_records_coverage_gap_before_advancing(
    tmp_path,
) -> None:
    db = _database(tmp_path / "paper.sqlite3")
    client = ExhaustedHistoryClient()
    try:
        engine = PaperEngine(db, client, SimpleNamespace())
        stats = engine.settle_funding(NOW)

        assert stats == {
            "symbols": 2,
            "records": 2,
            "applied": 0,
            "missing_marks": 4,
            "gaps": 2,
        }
        assert db.get_meta("funding_scanned_through:AAAUSDT") == str(NOW)
        assert db.get_meta("funding_scanned_through:BBBUSDT") == str(NOW)
        assert len(db.funding_records("AAAUSDT")) == 1
        assert len(db.funding_records("BBBUSDT")) == 1
        coverage_gaps = [
            row for row in db.event_rows()
            if row["event_type"] == "FUNDING_HISTORY_COVERAGE_GAP"
        ]
        assert len(coverage_gaps) == 2
        unavailable = [
            row for row in db.event_rows()
            if row["event_type"] == "FUNDING_MARK_UNAVAILABLE"
        ]
        assert len(unavailable) == 4
        assert all(
            row["details_json"].find('"funding_not_applied":true') >= 0
            for row in unavailable
        )
    finally:
        db.close()


class ClosedTradeFundingClient:
    def __init__(self) -> None:
        self.funding_requests: list[str] = []
        self.mark_requests: list[str] = []

    def get_funding_history(
        self, *, category: str, symbol: str, cursor: int, limit: int
    ):
        assert category == "USDT-FUTURES"
        self.funding_requests.append(symbol)
        return [
            {
                "fundingRateTimestamp": str(NOW - 2 * 60 * 60 * 1000),
                "fundingRate": "0.01",
            }
        ], None

    def get_history_mark_candles(
        self, *, symbol: str, **kwargs
    ) -> list[Candle]:
        self.mark_requests.append(symbol)
        price = 100.0 if symbol == "AAAUSDT" else 50.0
        timestamp = NOW - 2 * 60 * 60 * 1000
        return [
            Candle(
                timestamp_ms=timestamp,
                open=price,
                high=price,
                low=price,
                close=price,
            )
        ]


def test_funding_mark_unavailable_before_close_is_reconciled_after_close(
    tmp_path,
) -> None:
    db = _database(tmp_path / "paper.sqlite3")
    client = ClosedTradeFundingClient()
    exit_ts = NOW - 60 * 60 * 1000
    try:
        for path in PATHS:
            db.complete_pair_exit(
                path=path,
                event_ts=exit_ts,
                exit_prices={"AAAUSDT": "101", "BBBUSDT": "49"},
                exit_fees={"AAAUSDT": "0.03", "BBBUSDT": "0.03"},
                reason="test-exit",
                reference_id=f"{path}:test-exit",
            )

        cash_before_reconciliation = {
            path: db.cash(path) for path in PATHS
        }
        engine = PaperEngine(db, client, SimpleNamespace())

        stats = engine.settle_funding(NOW)

        assert stats == {
            "symbols": 2,
            "records": 2,
            "applied": 4,
            "missing_marks": 0,
            "gaps": 2,
        }
        assert sorted(client.funding_requests) == ["AAAUSDT", "BBBUSDT"]
        assert sorted(client.mark_requests) == [
            "AAAUSDT", "AAAUSDT", "BBBUSDT", "BBBUSDT"
        ]
        for path in PATHS:
            # The long and short settlement cash flows offset in this fixture.
            assert db.cash(path) == cash_before_reconciliation[path]

        settled = [
            event for event in db.event_rows()
            if event["event_type"] == "FUNDING_SETTLED"
        ]
        assert len(settled) == 4
        assert all(
            json.loads(event["details_json"])["position_was_closed_when_applied"]
            for event in settled
        )
        amounts = {
            (event["path"], event["symbol"]): event["pnl"]
            for event in settled
        }
        for path in PATHS:
            assert Decimal(amounts[(path, "AAAUSDT")]) == Decimal("-0.5")
            assert Decimal(amounts[(path, "BBBUSDT")]) == Decimal("0.5")
    finally:
        db.close()
