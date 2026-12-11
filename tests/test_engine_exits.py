from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

from relative_trend.engine import PaperEngine
from relative_trend.models import BookLevel, BookSnapshot, TrendEnsemble
from relative_trend.paper import PATHS, PaperDatabase

NOW = 1_800_000_000_000
PAIR_ID = "pair-test"


def _metadata() -> dict[str, str]:
    return {
        "sizeMultiplier": "0.001",
        "minTradeNum": "0.001",
        "minTradeUSDT": "5",
        "maxMarketOrderQty": "100",
        "takerFeeRate": "0.001",
    }


def _open_pair(db: PaperDatabase) -> None:
    db.initialize_portfolios(NOW)
    for symbol in ("AAAUSDT", "BBBUSDT"):
        db.record_instrument(
            symbol=symbol,
            product_type="USDT-FUTURES",
            eligible=True,
            exclusion_reasons=[],
            execution_metadata_complete=True,
            raw=_metadata(),
            now_ts=NOW,
        )
    db.connection.commit()
    db.open_pairs_atomically(
        pair_id=PAIR_ID,
        event_ts=NOW + 1,
        paths={
            "equal_exposure": {
                "legs": [
                    {
                        "symbol": "AAAUSDT", "side": "long", "quantity": "1",
                        "price": "100", "fee": "0.10",
                    },
                    {
                        "symbol": "BBBUSDT", "side": "short", "quantity": "2",
                        "price": "50", "fee": "0.10",
                    },
                ],
                "details": {"sizing": "equal_dollar"},
            },
            "inverse_volatility": {
                "legs": [
                    {
                        "symbol": "AAAUSDT", "side": "long", "quantity": "0.5",
                        "price": "100", "fee": "0.05",
                    },
                    {
                        "symbol": "BBBUSDT", "side": "short", "quantity": "1",
                        "price": "50", "fee": "0.05",
                    },
                ],
                "details": {"sizing": "inverse_volatility"},
            },
        },
    )


def _books(timestamp_ms: int, *, long_bid_depth: str = "5") -> dict[str, BookSnapshot]:
    return {
        "AAAUSDT": BookSnapshot(
            symbol="AAAUSDT",
            timestamp_ms=timestamp_ms,
            bids=(BookLevel(Decimal("101"), Decimal(long_bid_depth)),),
            asks=(BookLevel(Decimal("102"), Decimal("5")),),
            quantity_unit="base_coin",
            received_timestamp_ms=timestamp_ms,
        ),
        "BBBUSDT": BookSnapshot(
            symbol="BBBUSDT",
            timestamp_ms=timestamp_ms,
            bids=(BookLevel(Decimal("49"), Decimal("5")),),
            asks=(BookLevel(Decimal("51"), Decimal("5")),),
            quantity_unit="base_coin",
            received_timestamp_ms=timestamp_ms,
        ),
    }


class FakeClient:
    def __init__(self, books: dict[str, BookSnapshot]) -> None:
        self.books = books

    def get_depth(self, symbol: str) -> BookSnapshot:
        return self.books[symbol]


def _engine(db: PaperDatabase, now_ms: int, *, long_bid_depth: str = "5") -> PaperEngine:
    return PaperEngine(
        db,
        FakeClient(_books(now_ms, long_bid_depth=long_bid_depth)),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
    )


def test_daily_trend_loss_creates_paired_exit_events_for_both_paths(
    tmp_path, monkeypatch
) -> None:
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        _open_pair(db)
        trends = {
            "AAAUSDT": TrendEnsemble((), 4, 5, 0, NOW),
            "BBBUSDT": TrendEnsemble((), 5, 4, 0, NOW),
        }
        monkeypatch.setattr(
            "relative_trend.engine.current_trend",
            lambda database, symbol: trends[symbol],
        )
        engine = _engine(db, NOW + 60_000)

        result = engine.request_daily_exits(NOW + 60_000)

        assert result == {path: "paired_exit_requested" for path in PATHS}
        for path in PATHS:
            pending = db.pending_exit(path)
            assert pending is not None
            assert pending["reason"] == "daily_trend_majority_lost"
            assert len([
                row for row in db.event_rows()
                if row["path"] == path and row["event_type"] == "EXIT_REQUESTED"
            ]) == 2

        # The same completed daily candle cannot create a second exit intent.
        retry = engine.request_daily_exits(NOW + 120_000)
        assert retry == {path: "exit_already_pending" for path in PATHS}
        assert len([
            row for row in db.event_rows()
            if row["event_type"] == "EXIT_REQUESTED"
        ]) == 4
    finally:
        db.close()


def test_fresh_executable_books_close_both_legs_of_both_paths_atomically(tmp_path) -> None:
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        _open_pair(db)
        for path in PATHS:
            db.request_pair_exit(
                path=path,
                event_ts=NOW + 60_000,
                reason="daily_trend_majority_lost",
            )
        engine = _engine(db, NOW + 65_000)

        result = engine.attempt_pending_exits(NOW + 65_000)

        assert result == {path: "closed_both_legs" for path in PATHS}
        assert db.open_positions() == []
        assert all(db.pending_exit(path) is None for path in PATHS)
        closed_events = [
            row for row in db.event_rows() if row["event_type"] == "PAIR_CLOSED"
        ]
        assert len(closed_events) == 4
        assert all(row["price"] is not None for row in closed_events)
        for event in closed_events:
            execution = json.loads(event["details_json"])["execution"]
            assert execution["book_timestamp_ms"] == NOW + 65_000
            assert execution["book_received_timestamp_ms"] == NOW + 65_000
            assert execution["book_age_ms_at_receive"] == 0
            assert execution["fully_filled"] is True
            assert execution["quantity_unit"] == "base_coin"
            assert "slippage_bps_vs_snapshot_mid" in execution
    finally:
        db.close()


def test_insufficient_depth_keeps_both_exit_legs_open_and_pending(tmp_path) -> None:
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        _open_pair(db)
        for path in PATHS:
            db.request_pair_exit(
                path=path,
                event_ts=NOW + 60_000,
                reason="daily_trend_majority_lost",
            )
        engine = _engine(db, NOW + 65_000, long_bid_depth="0.1")

        result = engine.attempt_pending_exits(NOW + 65_000)

        assert all(value.startswith("blocked:") for value in result.values())
        assert len(db.open_positions()) == 4
        assert all(db.pending_exit(path) is not None for path in PATHS)
        blocked = [
            row for row in db.event_rows() if row["event_type"] == "EXIT_BLOCKED"
        ]
        assert len(blocked) == 4
    finally:
        db.close()
