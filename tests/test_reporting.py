from __future__ import annotations

import csv

from relative_trend.paper import PaperDatabase
from relative_trend.reporting import export_reports

NOW = 1_800_000_000_000


def test_status_report_describes_live_v3_book_health_and_exports_coverage(
    tmp_path, monkeypatch
) -> None:
    report_dir = tmp_path / "reports"
    monkeypatch.setattr("relative_trend.reporting.REPORT_DIR", report_dir)
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        db.initialize_portfolios(NOW)
        db.open_pairs_atomically(
            pair_id="reporting-pair",
            event_ts=NOW + 1_000,
            paths={
                "equal_exposure": {
                    "legs": [
                        {"symbol": "AAAUSDT", "side": "long", "quantity": "0.5",
                         "price": "100", "fee": "0.03"},
                        {"symbol": "BBBUSDT", "side": "short", "quantity": "1",
                         "price": "50", "fee": "0.03"},
                    ],
                    "details": {
                        "execution": {
                            "AAAUSDT": {
                                "book_timestamp_ms": NOW + 900,
                                "book_received_timestamp_ms": NOW + 950,
                                "slippage_bps_vs_snapshot_mid": "1.25",
                            },
                            "BBBUSDT": {
                                "book_timestamp_ms": NOW + 910,
                                "book_received_timestamp_ms": NOW + 960,
                                "slippage_bps_vs_snapshot_mid": "2.5",
                            },
                        }
                    },
                },
                "inverse_volatility": {
                    "legs": [
                        {"symbol": "AAAUSDT", "side": "long", "quantity": "0.4",
                         "price": "100", "fee": "0.02"},
                        {"symbol": "BBBUSDT", "side": "short", "quantity": "1.2",
                         "price": "50", "fee": "0.02"},
                    ],
                    "details": {
                        "execution": {
                            "AAAUSDT": {
                                "book_timestamp_ms": NOW + 900,
                                "book_received_timestamp_ms": NOW + 950,
                                "slippage_bps_vs_snapshot_mid": "1.25",
                            },
                            "BBBUSDT": {
                                "book_timestamp_ms": NOW + 910,
                                "book_received_timestamp_ms": NOW + 960,
                                "slippage_bps_vs_snapshot_mid": "2.5",
                            },
                        }
                    },
                },
            },
        )
        exit_audit = {
            "AAAUSDT": {
                "book_timestamp_ms": NOW + 1_900,
                "book_received_timestamp_ms": NOW + 1_950,
                "slippage_bps_vs_snapshot_mid": "1.75",
            },
            "BBBUSDT": {
                "book_timestamp_ms": NOW + 1_910,
                "book_received_timestamp_ms": NOW + 1_960,
                "slippage_bps_vs_snapshot_mid": "2.75",
            },
        }
        for path in ("equal_exposure", "inverse_volatility"):
            db.complete_pair_exit(
                path=path,
                event_ts=NOW + 2_000,
                exit_prices={"AAAUSDT": "101", "BBBUSDT": "49"},
                exit_fees={"AAAUSDT": "0.03", "BBBUSDT": "0.03"},
                execution_details=exit_audit,
                reason="test_close",
                reference_id=f"{path}:test_close",
            )

        db.append_shared_event(
            event_ts=NOW,
            event_type="ORDERBOOK_HEALTH_CHECK",
            reference_id="orderbook-health:test",
            details={
                "eligible_universe_count": 926,
                "sample_method": "low_median_high_24h_usdt_turnover",
                "all_samples_valid": True,
                "quantity_unit_basis": (
                    "V3 order-book quantity mapped to base coin for USDT-FUTURES"
                ),
                "freshness_basis": (
                    "local receive timestamp; up to 5s clock lead and 10s old"
                ),
                "samples": [
                    {
                        "symbol": "AAAUSDT",
                        "age_ms_at_receive": -500,
                        "bid_levels": 20,
                        "ask_levels": 20,
                        "result": "CONDITIONAL_VALID",
                    }
                ],
            },
        )

        db.record_funding_rate(
            symbol="BBBUSDT",
            funding_ts=NOW + 1_500,
            rate="0",
            raw={"fundingRateTimestamp": str(NOW + 1_500), "fundingRate": "0"},
            retrieved_ts=NOW + 2_100,
        )
        db.connection.commit()
        for path in ("equal_exposure", "inverse_volatility"):
            short_position = db.connection.execute(
                "SELECT position_id FROM positions WHERE path=? AND symbol=?",
                (path, "BBBUSDT"),
            ).fetchone()
            db.apply_funding(
                path=path,
                position_id=str(short_position["position_id"]),
                event_ts=NOW + 1_500,
                rate="0",
                mark_price="50",
                mark_timestamp_ms=NOW + 1_500,
            )

        db.set_meta("funding_scanned_through:AAAUSDT", NOW + 3_000)
        db.set_meta("funding_scanned_through:BBBUSDT", NOW + 3_000)
        db.append_shared_event(
            event_ts=NOW + 2_200,
            event_type="FUNDING_HISTORY_SCAN_INCOMPLETE",
            reference_id="funding-scan-recovered:BBBUSDT:test",
            symbol="BBBUSDT",
            details={
                "prior_watermark_ms": NOW + 1_000,
                "watermark_advanced": False,
                "retry_required": True,
            },
        )
        db.upsert_candidate(
            candidate_id="report-long-pending",
            symbol="CCCUSDT",
            side="long",
            event_ts=NOW + 1_000,
            expiry_ts=NOW + 14_400_000,
            z_score=-1.2,
            event_votes=6,
            turnover_24h="10000",
        )
        db.upsert_candidate(
            candidate_id="report-short-confirmed",
            symbol="DDDUSDT",
            side="short",
            event_ts=NOW + 1_000,
            expiry_ts=NOW + 14_400_000,
            z_score=1.3,
            event_votes=7,
            turnover_24h="12000",
        )
        db.confirm_candidate(
            "report-short-confirmed",
            confirmation_ts=NOW + 2_000,
            trend_votes=6,
        )

        db.append_shared_event(
            event_ts=NOW + 2_100,
            event_type="FUNDING_HISTORY_COVERAGE_GAP",
            reference_id="funding-gap:AAAUSDT:test",
            symbol="AAAUSDT",
            details={
                "prior_watermark_ms": NOW + 1_000,
                "gap_start_exclusive_ms": NOW + 1_000,
                "gap_end_inclusive_ms": NOW + 1_500,
                "historical_funding_not_fabricated": True,
            },
        )

        paths = export_reports(
            db, now_ms=NOW + 3_000, workflow_run="test-run"
        )

        status = (report_dir / "STATUS.md").read_text(encoding="utf-8")
        assert "Recent order-book health" in status
        assert "All sampled books valid: True" in status
        assert "AAAUSDT" in status
        assert "-0.50s" in status
        assert "cross-endpoint inference" in status
        assert "merge-depth quantities are still marked UNVERIFIED" not in status
        assert (report_dir / "market_universe.csv").exists()
        assert (report_dir / "candidate_queue.csv").exists()
        assert paths["universe"].endswith("market_universe.csv")
        assert paths["candidates"].endswith("candidate_queue.csv")
        assert "Entry slip (bps)" in status
        assert "Exit slip (bps)" in status
        assert "Funding valuation" in status
        assert (
            "- Unconsumed candidate queue by side: long pending=1, confirmed=0; "
            "short pending=0, confirmed=1"
        ) in status
        assert "Pairing readiness: blocked: no confirmed long candidate" in status
        assert "Pair entry requires one confirmed long and one confirmed short" in status
        assert "Closed position rows with complete funding valuation: 2" in status
        assert "Closed position rows with incomplete funding valuation: 2" in status
        assert "INCOMPLETE:historical_funding_outside_exchange_coverage" in status
        with (report_dir / "trade_history.csv").open(
            newline="", encoding="utf-8"
        ) as handle:
            trades = list(csv.DictReader(handle))
        assert len(trades) == 4
        for trade in trades:
            assert trade["entry_book_timestamp_ms"] == str(
                NOW + (900 if trade["symbol"] == "AAAUSDT" else 910)
            )
            assert trade["exit_book_timestamp_ms"] == str(
                NOW + (1_900 if trade["symbol"] == "AAAUSDT" else 1_910)
            )
            assert trade["entry_book_received_timestamp_ms"] == str(
                NOW + (950 if trade["symbol"] == "AAAUSDT" else 960)
            )
            assert trade["entry_slippage_bps"] in {"1.25", "2.5"}
            assert trade["exit_slippage_bps"] in {"1.75", "2.75"}
            if trade["symbol"] == "AAAUSDT":
                assert trade["funding_valuation_status"] == (
                    "INCOMPLETE:historical_funding_outside_exchange_coverage"
                )
                assert trade["net_realized_pnl"] == ""
            else:
                assert trade["funding_valuation_status"] == "COMPLETE"
                assert trade["unapplied_funding_settlements"] == "0"
                assert trade["net_realized_pnl"] != ""
    finally:
        db.close()
