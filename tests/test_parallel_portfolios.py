import json
from decimal import Decimal

import pytest

from relative_trend.paper import PATHS, PaperDatabase


def portfolio_payload(long_qty: str, short_qty: str, fee: str = "0.05"):
    return {
        "legs": [
            {
                "symbol": "AAAUSDT",
                "side": "long",
                "quantity": long_qty,
                "price": "100",
                "fee": fee,
            },
            {
                "symbol": "BBBUSDT",
                "side": "short",
                "quantity": short_qty,
                "price": "50",
                "fee": fee,
            },
        ],
        "details": {
            "same_signal": True,
            "execution": {
                "AAAUSDT": {
                    "book_timestamp_ms": 1_800_000_000_010,
                    "book_received_timestamp_ms": 1_800_000_000_020,
                    "slippage_bps_vs_snapshot_mid": "1.25",
                },
                "BBBUSDT": {
                    "book_timestamp_ms": 1_800_000_000_030,
                    "book_received_timestamp_ms": 1_800_000_000_040,
                    "slippage_bps_vs_snapshot_mid": "2.50",
                },
            },
        },
    }


def test_two_portfolio_paths_open_in_one_transaction(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        db.initialize_portfolios(1_800_000_000_000)
        db.open_pairs_atomically(
            pair_id="parallel-pair",
            event_ts=1_800_000_000_100,
            paths={
                "equal_exposure": portfolio_payload("0.5", "1.0"),
                "inverse_volatility": portfolio_payload("0.4", "1.2"),
            },
        )
        assert {row["path"] for row in db.open_positions()} == set(PATHS)
        assert len(db.open_positions("equal_exposure")) == 2
        assert len(db.open_positions("inverse_volatility")) == 2
        assert db.cash("equal_exposure") == Decimal("99.90")
        assert db.cash("inverse_volatility") == Decimal("99.90")
        assert {row["pair_id"] for row in db.open_positions()} == {"parallel-pair"}
        opened = [
            row for row in db.event_rows() if row["event_type"] == "PAIR_OPENED"
        ]
        assert len(opened) == 4
        for event in opened:
            execution = json.loads(event["details_json"])["execution"]
            assert event["symbol"] in execution
            assert "book_timestamp_ms" in execution[event["symbol"]]
            assert "slippage_bps_vs_snapshot_mid" in execution[event["symbol"]]
    finally:
        db.close()


def test_parallel_open_rejects_bad_second_path_without_any_positions(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        db.initialize_portfolios(1_800_000_000_000)
        invalid = portfolio_payload("0.4", "1.2")
        invalid["legs"][1]["side"] = "long"
        with pytest.raises(ValueError, match="one long and one short"):
            db.open_pairs_atomically(
                pair_id="atomic-fail",
                event_ts=1_800_000_000_100,
                paths={
                    "equal_exposure": portfolio_payload("0.5", "1.0"),
                    "inverse_volatility": invalid,
                },
            )
        assert db.open_positions() == []
        assert db.cash("equal_exposure") == Decimal("100")
        assert db.cash("inverse_volatility") == Decimal("100")
    finally:
        db.close()


def test_parallel_open_requires_exactly_both_named_paths(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        db.initialize_portfolios(1_800_000_000_000)
        with pytest.raises(ValueError, match="both equal-exposure"):
            db.open_pairs_atomically(
                pair_id="partial-path",
                event_ts=1_800_000_000_100,
                paths={"equal_exposure": portfolio_payload("0.5", "1.0")},
            )
    finally:
        db.close()



def test_rebalance_event_preserves_execution_book_audit(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        db.initialize_portfolios(1_800_000_000_000)
        db.open_pairs_atomically(
            pair_id="rebalance-audit",
            event_ts=1_800_000_000_100,
            paths={
                "equal_exposure": portfolio_payload("0.5", "1.0"),
                "inverse_volatility": portfolio_payload("0.4", "1.2"),
            },
        )
        db.rebalance_pair(
            path="equal_exposure",
            event_ts=1_800_000_300_000,
            reference_id="equal_exposure:daily-test",
            adjustments={
                "AAAUSDT": {
                    "new_quantity": "0.6",
                    "fill_price": "101",
                    "fee": "0.02",
                    "execution": {
                        "book_timestamp_ms": 1_800_000_299_900,
                        "book_received_timestamp_ms": 1_800_000_299_950,
                        "slippage_bps_vs_snapshot_mid": "1.5",
                    },
                },
                "BBBUSDT": {
                    "new_quantity": "0.9",
                    "fill_price": "49",
                    "fee": "0.02",
                    "execution": {
                        "book_timestamp_ms": 1_800_000_299_910,
                        "book_received_timestamp_ms": 1_800_000_299_960,
                        "slippage_bps_vs_snapshot_mid": "2.5",
                    },
                },
            },
        )

        events = [
            row for row in db.event_rows()
            if row["event_type"] == "POSITION_REBALANCED"
        ]
        assert len(events) == 2
        for event in events:
            execution = json.loads(event["details_json"])["execution"]
            assert execution["book_timestamp_ms"] > 0
            assert execution["book_received_timestamp_ms"] > execution["book_timestamp_ms"]
            assert execution["slippage_bps_vs_snapshot_mid"] in {"1.5", "2.5"}
    finally:
        db.close()
