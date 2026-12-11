from __future__ import annotations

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

        paths = export_reports(db, now_ms=NOW, workflow_run="test-run")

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
    finally:
        db.close()
