import json
from decimal import Decimal

import pytest

from relative_trend.paper import PATHS, PaperDatabase


def make_db(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    db.initialize_portfolios(1_800_000_000_000)
    return db


def open_test_pair(db):
    db.open_pair(
        path="equal_exposure",
        pair_id="pair-1",
        event_ts=1_800_000_000_300,
        legs=[
            {
                "symbol": "AAAUSDT",
                "side": "long",
                "quantity": "1",
                "price": "100",
                "fee": "0.10",
            },
            {
                "symbol": "BBBUSDT",
                "side": "short",
                "quantity": "2",
                "price": "50",
                "fee": "0.10",
            },
        ],
        details={"strategy_version": "v0.1"},
    )


def test_initializes_independent_one_hundred_usdt_paths(tmp_path):
    db = make_db(tmp_path)
    try:
        assert set(PATHS) == {"equal_exposure", "inverse_volatility"}
        assert db.cash("equal_exposure") == Decimal("100")
        assert db.cash("inverse_volatility") == Decimal("100")
        db.initialize_portfolios(1_800_000_000_500)
        assert db.cash("equal_exposure") == Decimal("100")
    finally:
        db.close()


def test_pair_open_is_atomic_and_deducts_both_entry_fees(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        assert len(db.open_positions("equal_exposure")) == 2
        assert db.cash("equal_exposure") == Decimal("99.80")
        events = db.event_rows()
        assert len([event for event in events if event["event_type"] == "PAIR_OPENED"]) == 2
        with pytest.raises(ValueError, match="already open"):
            open_test_pair(db)
    finally:
        db.close()


def test_pair_exit_intent_is_persistent_and_idempotent(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        first = db.request_pair_exit(
            path="equal_exposure",
            event_ts=1_800_000_060_000,
            reason="daily_trend_majority_lost",
            details={"long_votes": 4, "short_votes": 7},
        )
        second = db.request_pair_exit(
            path="equal_exposure",
            event_ts=1_800_000_065_000,
            reason="different_retry_reason",
        )
        assert first == second
        assert db.pending_exit("equal_exposure")["reason"] == "daily_trend_majority_lost"
        assert len([e for e in db.event_rows() if e["event_type"] == "EXIT_REQUESTED"]) == 2
    finally:
        db.close()


def test_missing_one_exit_price_closes_neither_leg(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        with pytest.raises(ValueError, match="missing executable exit"):
            db.close_pair(
                path="equal_exposure",
                event_ts=1_800_000_120_000,
                exit_prices={"AAAUSDT": "110"},
                exit_fees={"AAAUSDT": "0.05", "BBBUSDT": "0.05"},
                reason="test",
                reference_id="exit-1",
            )
        assert len(db.open_positions("equal_exposure")) == 2
        assert db.cash("equal_exposure") == Decimal("99.80")
    finally:
        db.close()


def test_successful_exit_closes_both_legs_and_realizes_pnl(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        db.request_pair_exit(
            path="equal_exposure",
            event_ts=1_800_000_060_000,
            reason="daily_trend_majority_lost",
        )
        db.complete_pair_exit(
            path="equal_exposure",
            event_ts=1_800_000_120_000,
            exit_prices={"AAAUSDT": "110", "BBBUSDT": "45"},
            exit_fees={"AAAUSDT": "0.05", "BBBUSDT": "0.05"},
            reason="daily_trend_majority_lost",
            reference_id=db.pending_exit("equal_exposure")["reference_id"],
        )
        assert db.open_positions("equal_exposure") == []
        assert db.pending_exit("equal_exposure") is None
        # Starting cash - entry fees + (10 + 10) gross P&L - exit fees.
        assert db.cash("equal_exposure") == Decimal("119.70")
        closed = db.connection.execute(
            "SELECT COUNT(*) AS n FROM positions WHERE is_open=0"
        ).fetchone()["n"]
        assert closed == 2
    finally:
        db.close()


def test_settled_funding_is_applied_once_per_position(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        positions = db.open_positions("equal_exposure")
        by_side = {p["side"]: p for p in positions}
        long_cashflow = db.apply_funding(
            path="equal_exposure",
            position_id=by_side["long"]["position_id"],
            event_ts=1_800_000_360_000,
            rate="0.01",
            mark_price="100",
            mark_timestamp_ms=1_800_000_360_000,
        )
        repeated = db.apply_funding(
            path="equal_exposure",
            position_id=by_side["long"]["position_id"],
            event_ts=1_800_000_360_000,
            rate="0.01",
            mark_price="100",
            mark_timestamp_ms=1_800_000_360_000,
        )
        short_cashflow = db.apply_funding(
            path="equal_exposure",
            position_id=by_side["short"]["position_id"],
            event_ts=1_800_000_360_000,
            rate="0.01",
            mark_price="50",
            mark_timestamp_ms=1_800_000_360_000,
        )
        assert long_cashflow == Decimal("-1.00")
        assert short_cashflow == Decimal("1.00")
        assert repeated == Decimal("0")
        assert db.cash("equal_exposure") == Decimal("99.80")
        assert len([e for e in db.event_rows() if e["event_type"] == "FUNDING_SETTLED"]) == 2
    finally:
        db.close()


def test_missing_executable_mark_never_fabricates_equity(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        result = db.record_equity(
            path="equal_exposure",
            snapshot_ts=1_800_000_300_000,
            exit_marks={"AAAUSDT": "105"},
        )
        assert result["equity"] is None
        assert result["quality"] == "INCOMPLETE_MISSING_EXECUTABLE_MARK"
        assert result["missing_marks"] == ["BBBUSDT"]
        row = db.equity_rows("equal_exposure")[-1]
        assert row["equity"] is None
    finally:
        db.close()


def test_event_ids_are_stable_across_duplicate_writes(tmp_path):
    db = make_db(tmp_path)
    try:
        first = db.append_event(
            event_ts=1_800_000_100_000,
            path="equal_exposure",
            event_type="NO_TRADE",
            reference_id="cycle-1",
            details={"reason": "no_pair"},
        )
        second = db.append_event(
            event_ts=1_800_000_100_000,
            path="equal_exposure",
            event_type="NO_TRADE",
            reference_id="cycle-1",
            details={"reason": "no_pair"},
        )
        assert first == second
        assert len(db.event_rows()) == 1
    finally:
        db.close()


def test_position_quantity_at_reconstructs_size_before_and_after_rebalances(tmp_path):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        entry_ts = 1_800_000_000_300
        first_rebalance_ts = entry_ts + 60_000
        second_rebalance_ts = entry_ts + 120_000
        db.rebalance_pair(
            path="equal_exposure",
            event_ts=first_rebalance_ts,
            reference_id="rebalance-one",
            adjustments={
                "AAAUSDT": {
                    "new_quantity": "0.5",
                    "fill_price": "100",
                    "fee": "0.01",
                },
                "BBBUSDT": {
                    "new_quantity": "1",
                    "fill_price": "50",
                    "fee": "0.01",
                },
            },
        )
        db.rebalance_pair(
            path="equal_exposure",
            event_ts=second_rebalance_ts,
            reference_id="rebalance-two",
            adjustments={
                "AAAUSDT": {
                    "new_quantity": "1.5",
                    "fill_price": "101",
                    "fee": "0.01",
                },
                "BBBUSDT": {
                    "new_quantity": "3",
                    "fill_price": "49",
                    "fee": "0.01",
                },
            },
        )
        positions = db.open_positions("equal_exposure")
        by_side = {position["side"]: position for position in positions}

        assert db.position_quantity_at(
            position_id=by_side["long"]["position_id"],
            timestamp_ms=entry_ts + 30_000,
        ) == Decimal("1")
        assert db.position_quantity_at(
            position_id=by_side["long"]["position_id"],
            timestamp_ms=entry_ts + 90_000,
        ) == Decimal("0.5")
        assert db.position_quantity_at(
            position_id=by_side["long"]["position_id"],
            timestamp_ms=entry_ts + 150_000,
        ) == Decimal("1.5")
        assert db.position_quantity_at(
            position_id=by_side["short"]["position_id"],
            timestamp_ms=entry_ts + 90_000,
        ) == Decimal("1")
        assert db.position_quantity_at(
            position_id=by_side["short"]["position_id"],
            timestamp_ms=entry_ts + 150_000,
        ) == Decimal("3")
    finally:
        db.close()


def test_delayed_funding_can_be_applied_after_close_using_settlement_quantity(
    tmp_path,
):
    db = make_db(tmp_path)
    try:
        open_test_pair(db)
        entry_ts = 1_800_000_000_300
        first_rebalance_ts = entry_ts + 60_000
        settlement_ts = entry_ts + 90_000
        second_rebalance_ts = entry_ts + 120_000
        exit_ts = entry_ts + 180_000

        db.rebalance_pair(
            path="equal_exposure",
            event_ts=first_rebalance_ts,
            reference_id="rebalance-before-settlement",
            adjustments={
                "AAAUSDT": {
                    "new_quantity": "0.5",
                    "fill_price": "100",
                    "fee": "0.01",
                },
                "BBBUSDT": {
                    "new_quantity": "1",
                    "fill_price": "50",
                    "fee": "0.01",
                },
            },
        )
        db.rebalance_pair(
            path="equal_exposure",
            event_ts=second_rebalance_ts,
            reference_id="rebalance-after-settlement",
            adjustments={
                "AAAUSDT": {
                    "new_quantity": "1.5",
                    "fill_price": "101",
                    "fee": "0.01",
                },
                "BBBUSDT": {
                    "new_quantity": "3",
                    "fill_price": "49",
                    "fee": "0.01",
                },
            },
        )
        db.close_pair(
            path="equal_exposure",
            event_ts=exit_ts,
            exit_prices={"AAAUSDT": "101", "BBBUSDT": "49"},
            exit_fees={"AAAUSDT": "0.01", "BBBUSDT": "0.01"},
            reason="test-close",
            reference_id="test-close",
        )

        positions = db.connection.execute(
            "SELECT * FROM positions WHERE path='equal_exposure'"
        ).fetchall()
        by_side = {row["side"]: row for row in positions}
        cash_before_delayed_funding = db.cash("equal_exposure")

        long_amount = db.apply_funding(
            path="equal_exposure",
            position_id=by_side["long"]["position_id"],
            event_ts=settlement_ts,
            rate="0.01",
            mark_price="100",
            mark_timestamp_ms=settlement_ts,
        )
        short_amount = db.apply_funding(
            path="equal_exposure",
            position_id=by_side["short"]["position_id"],
            event_ts=settlement_ts,
            rate="0.01",
            mark_price="50",
            mark_timestamp_ms=settlement_ts,
        )

        assert long_amount == Decimal("-0.50")
        assert short_amount == Decimal("0.50")
        assert db.cash("equal_exposure") == cash_before_delayed_funding
        settled = [
            event for event in db.event_rows()
            if event["event_type"] == "FUNDING_SETTLED"
        ]
        assert len(settled) == 2
        quantities = {
            event["side"]: json.loads(event["details_json"])[
                "position_quantity_at_settlement"
            ]
            for event in settled
        }
        assert quantities == {"long": "0.5", "short": "1"}
        assert all(
            json.loads(event["details_json"])["position_was_closed_when_applied"]
            for event in settled
        )
        assert db.apply_funding(
            path="equal_exposure",
            position_id=by_side["long"]["position_id"],
            event_ts=exit_ts + 1,
            rate="0.01",
            mark_price="100",
            mark_timestamp_ms=exit_ts + 1,
        ) == Decimal("0")
    finally:
        db.close()
