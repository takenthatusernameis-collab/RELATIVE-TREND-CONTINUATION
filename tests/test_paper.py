from decimal import Decimal

import pytest

from relative_trend.paper import PaperDatabase, PATHS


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
