"""Five-minute deterministic Bitget USDT-perpetual paper cycle."""
from __future__ import annotations

import json
import os
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .bitget import BitgetPublicClient
from .engine import PaperEngine
from .history import HistoryCollector
from .models import BookSnapshot
from .paper import PATHS, PaperDatabase, stable_id
from .reporting import export_reports
from .signal_engine import SignalProcessor
from .universe import PRODUCT_TYPES, classify_contract, inventory_contracts


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _rotation(db: PaperDatabase, key: str, values: list[str], limit: int) -> list[str]:
    if not values:
        return []
    cursor = int(db.get_meta(key, "0") or "0") % len(values)
    chosen = [values[(cursor + index) % len(values)] for index in range(min(limit, len(values)))]
    db.set_meta(key, (cursor + len(chosen)) % len(values))
    return chosen


def _record_universe(db: PaperDatabase, client: BitgetPublicClient, now_ms: int) -> dict[str, int]:
    catalogues = {
        product_type: client.get_contracts(product_type)
        for product_type in PRODUCT_TYPES
    }
    active_usdt_symbols: list[str] = []
    inventory_contracts(catalogues)
    counts: dict[str, int] = {}
    for product_type, rows in catalogues.items():
        counts[product_type] = len(rows)
        for raw in rows:
            classification = classify_contract(raw, product_type=product_type)
            symbol = classification.symbol or (
                f"__missing_symbol_{stable_id(product_type, raw)[:16]}"
            )
            db.record_catalogue_row(
                product_type=product_type,
                symbol=symbol,
                raw=raw,
                eligible=classification.eligible_for_initial_portfolio,
                exclusion_reasons=classification.exclusion_reasons,
                now_ts=now_ms,
            )
            if product_type != "USDT-FUTURES" or not classification.symbol:
                continue
            active_usdt_symbols.append(classification.symbol)
            db.record_instrument(
                symbol=classification.symbol,
                product_type=product_type,
                eligible=classification.eligible_for_initial_portfolio,
                exclusion_reasons=classification.exclusion_reasons,
                execution_metadata_complete=classification.execution_metadata_complete,
                raw=raw,
                now_ts=now_ms,
            )
    db.mark_missing_catalogue_instruments(
        product_type="USDT-FUTURES",
        active_symbols=active_usdt_symbols,
        now_ts=now_ms,
    )
    db.connection.commit()
    return counts


def _record_tickers(
    db: PaperDatabase,
    client: BitgetPublicClient,
    now_ms: int,
) -> dict[str, dict[str, Any]]:
    rows = client.get_all_tickers("USDT-FUTURES")
    result: dict[str, dict[str, Any]] = {}
    bucket = (now_ms // 300_000) * 300_000
    for row in rows:
        symbol = str(row.get("symbol", "")).strip()
        if not symbol:
            continue
        result[symbol] = row
        raw_ts = row.get("ts", row.get("__request_time_ms"))
        try:
            snapshot_ts = int(raw_ts)
        except (TypeError, ValueError):
            snapshot_ts = 0
        if snapshot_ts <= 0 or snapshot_ts > now_ms:
            snapshot_ts = 0
        db.record_snapshot(
            symbol=symbol,
            bucket_ts=bucket,
            snapshot_ts=snapshot_ts,
            last_price=row.get("lastPr"),
            best_bid=row.get("bidPr"),
            best_ask=row.get("askPr"),
            quote_turnover_24h=row.get("usdtVolume"),
            raw=row,
        )
    db.connection.commit()
    return result


def _depth_health_check(
    db: PaperDatabase,
    client: BitgetPublicClient,
    tickers: dict[str, dict[str, Any]],
    eligible_symbols: list[str],
    now_ms: int,
) -> dict[str, Any]:
    """Sample executable-depth schema at low, median and high turnover each cycle."""
    eligible = set(eligible_symbols)
    ranked: list[tuple[Decimal, str]] = []
    for symbol, row in tickers.items():
        if symbol not in eligible:
            continue
        raw_turnover = row.get("usdtVolume", row.get("quoteVolume"))
        try:
            turnover = Decimal(str(raw_turnover))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if turnover.is_finite() and turnover >= 0:
            ranked.append((turnover, symbol))
    ranked.sort(key=lambda item: (item[0], item[1]))
    indices = sorted({0, len(ranked) // 2, len(ranked) - 1}) if ranked else []
    selected = [ranked[index][1] for index in indices]
    samples: list[dict[str, Any]] = []

    for symbol in selected:
        try:
            book: BookSnapshot = client.get_depth(symbol, "USDT-FUTURES")
            bids = list(book.bids)
            asks = list(book.asks)
            bid_prices = [level.price for level in bids]
            ask_prices = [level.price for level in asks]
            ordered = (
                bool(bids and asks)
                and bid_prices == sorted(bid_prices, reverse=True)
                and ask_prices == sorted(ask_prices)
            )
            positive_levels = all(
                level.price.is_finite()
                and level.price > 0
                and level.base_quantity.is_finite()
                and level.base_quantity > 0
                for level in (*bids, *asks)
            )
            non_crossed = bool(
                bids and asks and bids[0].price < asks[0].price
            )
            received_at = (
                book.received_timestamp_ms
                if book.received_timestamp_ms is not None
                else now_ms
            )
            age_ms = received_at - book.timestamp_ms
            max_age_ms = 10_000
            max_future_skew_ms = 5_000
            fresh = -max_future_skew_ms <= age_ms <= max_age_ms
            samples.append(
                {
                    "symbol": symbol,
                    "timestamp_ms": book.timestamp_ms,
                    "received_timestamp_ms": received_at,
                    "age_ms_at_receive": age_ms,
                    "clock_skew_ahead_ms": max(0, -age_ms),
                    "bid_levels": len(bids),
                    "ask_levels": len(asks),
                    "best_bid": str(bids[0].price) if bids else None,
                    "best_ask": str(asks[0].price) if asks else None,
                    "quantity_unit": book.quantity_unit,
                    "quantity_unit_basis": (
                        "cross_endpoint_inference_for_usdt_futures"
                        if book.quantity_unit == "base_coin"
                        else "unresolved"
                    ),
                    "ordered": ordered,
                    "positive_levels": positive_levels,
                    "non_crossed": non_crossed,
                    "fresh": fresh,
                    "result": (
                        "CONDITIONAL_VALID"
                        if (
                            ordered and positive_levels and non_crossed and fresh
                            and book.quantity_unit == "base_coin"
                        )
                        else "BLOCKED"
                    ),
                }
            )
        except Exception as exc:
            samples.append(
                {
                    "symbol": symbol,
                    "result": "ERROR",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    result = {
        "sample_method": "low_median_high_24h_usdt_turnover",
        "eligible_universe_count": len(eligible_symbols),
        "sampled_symbols": selected,
        "quantity_unit_basis": (
            "V3 order-book quantity mapped to base coin for USDT-FUTURES; "
            "inferred from official futures order-qty and public-fill-size units"
        ),
        "freshness_basis": (
            "local receive timestamp; accept exchange timestamp up to 5s ahead "
            "for bounded clock skew and no more than 10s old"
        ),
        "samples": samples,
        "all_samples_valid": bool(samples) and all(
            item["result"] == "CONDITIONAL_VALID" for item in samples
        ),
    }
    db.append_shared_event(
        event_ts=now_ms,
        event_type="ORDERBOOK_HEALTH_CHECK",
        reference_id=f"orderbook-health:{now_ms // 300_000}",
        details=result,
    )
    return result


def _initialize(db: PaperDatabase, now_ms: int) -> None:
    was_initialized = db.get_meta("paper_account_initialized") == "true"
    db.initialize_portfolios(now_ms)
    if not was_initialized:
        for path in PATHS:
            db.append_event(
                event_ts=now_ms,
                path=path,
                event_type="PAPER_ACCOUNT_INITIALIZED",
                reference_id=f"{path}:initial-100-usdt",
                details={
                    "initial_equity_usdt": "100",
                    "strategy_version": "0.1",
                    "venue": "Bitget USDT-FUTURES",
                    "mode": "public-data-only",
                },
            )
        db.set_meta("paper_account_initialized", "true")


def run_cycle() -> dict[str, Any]:
    """Run one serialized, restart-safe paper cycle; this code never places orders."""
    db_path = Path(os.environ.get(
        "PAPER_DB_PATH", "state/relative_trend.sqlite3"
    ))
    history_batch = int(os.environ.get("PAPER_HISTORY_BATCH", "20"))
    signal_batch = int(os.environ.get("PAPER_SIGNAL_BATCH", "100"))
    now_ms = _now_ms()
    workflow_run = os.environ.get("GITHUB_RUN_ID", "local")
    db = PaperDatabase(db_path)
    client = BitgetPublicClient()
    stats: dict[str, Any] = {
        "timestamp_ms": now_ms,
        "workflow_run": workflow_run,
        "database": str(db_path),
        "status": "RUNNING",
    }
    try:
        _initialize(db, now_ms)
        db.append_shared_event(
            event_ts=now_ms,
            event_type="PAPER_CYCLE_STARTED",
            reference_id=f"{workflow_run}:{now_ms // 300_000}",
            details={"scheduled_cadence_seconds": 300},
        )

        catalogue_counts = _record_universe(db, client, now_ms)
        tickers = _record_tickers(db, client, now_ms)
        stats["catalogue_counts"] = catalogue_counts
        stats["ticker_rows"] = len(tickers)
        stats["order_book_health"] = _depth_health_check(
            db, client, tickers, db.eligible_symbols(), now_ms
        )

        collector = HistoryCollector(client, db)
        bootstrap = collector.process_batch(now_ms, batch_size=history_batch)
        stats["history_bootstrap"] = {
            "symbols_seen": bootstrap.symbols_seen,
            "symbols_processed": bootstrap.symbols_processed,
            "pages_requested": bootstrap.pages_requested,
            "pages_skipped": bootstrap.pages_skipped,
            "candles_written": bootstrap.candles_written,
            "errors": bootstrap.errors,
            "readiness": bootstrap.readiness,
        }

        signal_processor = SignalProcessor(db)
        engine = PaperEngine(db, client, signal_processor)

        held_symbols = sorted({
            str(position["symbol"]) for position in db.open_positions()
        })
        if held_symbols:
            held_history = collector.sync_symbols(held_symbols, now_ms)
            stats["held_history"] = {
                "symbols_processed": held_history.symbols_processed,
                "pages_requested": held_history.pages_requested,
                "candles_written": held_history.candles_written,
                "errors": held_history.errors,
            }

        ready_symbols = db.ready_symbols()
        selected_symbols = _rotation(
            db, "signal_cycle_cursor", ready_symbols, signal_batch
        )
        refreshed = collector.sync_symbols(selected_symbols, now_ms)
        stats["signal_history_refresh"] = {
            "symbols_available": len(ready_symbols),
            "symbols_processed": refreshed.symbols_processed,
            "pages_requested": refreshed.pages_requested,
            "pages_skipped": refreshed.pages_skipped,
            "candles_written": refreshed.candles_written,
            "errors": refreshed.errors,
        }
        signal_stats = signal_processor.process_symbols(selected_symbols, now_ms)
        stats["signals"] = {
            "symbols_processed": signal_stats.symbols_processed,
            "new_events": signal_stats.new_events,
            "confirmations": signal_stats.confirmations,
            "expirations": signal_stats.expirations,
            "rejections": signal_stats.rejections,
            "pending": signal_stats.candidates_pending,
            "confirmed": signal_stats.candidates_confirmed,
        }

        # Funding is processed before exit decisions so settlements occurring
        # while a pair was open are reflected in both path ledgers.
        try:
            stats["funding"] = engine.settle_funding(now_ms)
        except Exception as exc:
            stats["funding_error"] = f"{type(exc).__name__}: {exc}"
            db.append_shared_event(
                event_ts=now_ms,
                event_type="FUNDING_SYNC_ERROR",
                reference_id=f"{workflow_run}:{now_ms // 300_000}",
                details={"error": stats["funding_error"]},
            )

        stats["daily_exit_checks"] = engine.request_daily_exits(now_ms)
        stats["pending_exit_attempts"] = engine.attempt_pending_exits(now_ms)
        stats["daily_rebalances"] = engine.rebalance_daily(now_ms)

        # A pair may be attempted only when both portfolio paths are flat. If
        # one path is open and the other blocked, the same candidates remain
        # available and only the flat path is retried in later cycles.
        pair = signal_processor.select_pair(now_ms)
        if pair is not None:
            stats["entry_attempts"] = engine.attempt_pair_entry(pair, now_ms)
        else:
            stats["entry_attempts"] = {}

        stats["equity"] = engine.mark_to_market(now_ms=now_ms, tickers=tickers)
        stats["open_positions"] = {
            path: db.open_positions(path) for path in PATHS
        }
        stats["readiness"] = db.instrument_counts()
        stats["event_count"] = len(db.event_rows())
        stats["candidate_counts"] = db.candidate_counts()
        stats["status"] = "COMPLETED"
        db.append_shared_event(
            event_ts=now_ms,
            event_type="PAPER_CYCLE_COMPLETED",
            reference_id=f"{workflow_run}:{now_ms // 300_000}",
            details=stats,
        )
        db.set_meta("last_successful_cycle_ms", now_ms)
        db.set_meta("last_successful_workflow_run", workflow_run)
        db.set_meta("last_cycle_summary", json.dumps(stats, sort_keys=True, default=str))
        export_reports(db, now_ms=now_ms, workflow_run=workflow_run)
        return stats
    except Exception as exc:
        stats["status"] = "FAILED"
        stats["error"] = f"{type(exc).__name__}: {exc}"
        try:
            db.append_shared_event(
                event_ts=now_ms,
                event_type="PAPER_CYCLE_FAILED",
                reference_id=f"{workflow_run}:{now_ms // 300_000}",
                details=stats,
            )
            export_reports(db, now_ms=now_ms, workflow_run=workflow_run)
        except Exception:
            pass
        raise
    finally:
        db.close()
