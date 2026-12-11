from __future__ import annotations

from types import SimpleNamespace

from relative_trend.engine import PaperEngine
from relative_trend.paper import PaperDatabase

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
