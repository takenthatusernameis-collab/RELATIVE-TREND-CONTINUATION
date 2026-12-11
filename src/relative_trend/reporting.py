"""Human-readable status, event/trade ledgers and equity/drawdown charts."""
from __future__ import annotations

import csv
import html
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .paper import PATHS, PaperDatabase

REPORT_DIR = Path("reports")


def _utc(ts_ms: int | None) -> str:
    if ts_ms is None:
        return ""
    return datetime.fromtimestamp(ts_ms / 1000, tz=UTC).isoformat()


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _fmt(value: Any, decimals: int = 6) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):,.{decimals}f}"
    except (TypeError, ValueError):
        return str(value)


def _valid_curve(rows: list[dict[str, Any]]) -> list[tuple[int, float]]:
    result: list[tuple[int, float]] = []
    for row in rows:
        try:
            equity = float(row["equity"])
            timestamp = int(row["snapshot_ts"])
        except (TypeError, ValueError, KeyError):
            continue
        if timestamp > 0 and equity > 0:
            result.append((timestamp, equity))
    return result


def _svg_chart(
    title: str,
    series: dict[str, list[tuple[int, float]]],
) -> str:
    width, height = 1000, 520
    left, right, top, bottom = 90, 35, 75, 90
    plot_w, plot_h = width - left - right, height - top - bottom
    values = [value for points in series.values() for _, value in points]
    if not values:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}"><rect width="100%" height="100%" fill="white"/>'
            f'<text x="50%" y="50%" text-anchor="middle" font-size="24">'
            f'{html.escape(title)} — awaiting valid marks</text></svg>'
        )
    low, high = min(values), max(values)
    if high == low:
        pad = max(abs(high) * 0.02, 0.01)
        low -= pad
        high += pad
    else:
        pad = (high - low) * 0.08
        low -= pad
        high += pad
    all_ts = [ts for points in series.values() for ts, _ in points]
    min_ts, max_ts = min(all_ts), max(all_ts)
    span = max(max_ts - min_ts, 1)
    palette = {"equal_exposure": "#185abd", "inverse_volatility": "#0b8043"}
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{width/2}" y="38" text-anchor="middle" font-size="24" '
        f'font-family="Arial">{html.escape(title)}</text>',
    ]
    for step in range(5):
        y_value = high - step * (high - low) / 4
        y = top + step * plot_h / 4
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" '
            'stroke="#e5e7eb"/>'
        )
        parts.append(
            f'<text x="{left-12}" y="{y+5:.1f}" text-anchor="end" font-size="13" '
            f'font-family="Arial">{y_value:.4f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+plot_h}" stroke="#333"/>'
    )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_h}" x2="{left+plot_w}" '
        f'y2="{top+plot_h}" stroke="#333"/>'
    )
    for name, points in series.items():
        if not points:
            continue
        coords = []
        for ts, value in points:
            x = left + (ts - min_ts) / span * plot_w
            y = top + (high - value) / (high - low) * plot_h
            coords.append(f"{x:.2f},{y:.2f}")
        color = palette.get(name, "#555")
        parts.append(
            f'<polyline points="{" ".join(coords)}" fill="none" stroke="{color}" '
            'stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>'
        )
        legend_y = top + 25 + list(series).index(name) * 24
        parts.append(
            f'<line x1="{left+plot_w-235}" y1="{legend_y}" '
            f'x2="{left+plot_w-200}" y2="{legend_y}" stroke="{color}" stroke-width="3"/>'
        )
        parts.append(
            f'<text x="{left+plot_w-190}" y="{legend_y+5}" font-size="14" '
            f'font-family="Arial">{html.escape(name.replace("_", " ").title())}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _drawdowns(points: list[tuple[int, float]]) -> list[tuple[int, float]]:
    peak = 0.0
    result = []
    for ts, equity in points:
        peak = max(peak, equity)
        result.append((ts, (equity / peak - 1.0) * 100.0))
    return result


def export_reports(db: PaperDatabase, *, now_ms: int, workflow_run: str = "") -> dict[str, str]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    events = db.event_rows()
    entry_execution: dict[tuple[str, str, str], dict[str, Any]] = {}
    exit_execution: dict[tuple[str, str, str], dict[str, Any]] = {}
    for event in events:
        try:
            details = json.loads(event["details_json"])
        except (TypeError, json.JSONDecodeError):
            details = {}
        if event["event_type"] == "PAIR_OPENED":
            execution = details.get("execution", {})
            entry_execution[(
                str(event["path"]), str(event["reference_id"]),
                str(event["symbol"] or ""),
            )] = dict(execution.get(str(event["symbol"]), {}))
        elif event["event_type"] == "PAIR_CLOSED":
            exit_execution[(
                str(event["path"]), str(details.get("pair_id", "")),
                str(event["symbol"] or ""),
            )] = dict(details.get("execution", {}))
    for row in events:
        row["event_time_utc"] = _utc(int(row["event_ts"]))
    _write_csv(
        REPORT_DIR / "event_ledger.csv",
        events,
        [
            "event_id", "event_time_utc", "event_ts", "path", "event_type",
            "symbol", "side", "quantity", "price", "notional", "fee", "pnl",
            "reference_id", "details_json",
        ],
    )

    coverage_gaps_by_symbol: dict[str, list[tuple[int, int]]] = {}
    for event in events:
        event_type = str(event["event_type"])
        symbol = str(event["symbol"] or "")
        if not symbol:
            continue
        try:
            details = json.loads(event["details_json"])
        except (TypeError, json.JSONDecodeError):
            details = {}
        if event_type == "FUNDING_HISTORY_COVERAGE_GAP":
            start_ts = details.get(
                "gap_start_exclusive_ms", details.get("prior_watermark_ms")
            )
            end_ts = details.get(
                "gap_end_inclusive_ms",
                details.get(
                    "gap_end_exclusive_ms",
                    details.get("exchange_history_window_start_ms"),
                ),
            )
            try:
                gap_start, gap_end = int(start_ts), int(end_ts)
            except (TypeError, ValueError):
                continue
            if gap_end > gap_start:
                coverage_gaps_by_symbol.setdefault(symbol, []).append(
                    (gap_start, gap_end)
                )
    positions = [
        dict(row)
        for row in db.connection.execute(
            "SELECT * FROM positions ORDER BY entry_ts,path,symbol"
        ).fetchall()
    ]
    trade_rows: list[dict[str, Any]] = []
    for position in positions:
        key = (
            str(position["path"]), str(position["pair_id"]),
            str(position["symbol"]),
        )
        entry_exec = entry_execution.get(key, {})
        exit_exec = exit_execution.get(key, {})
        gross = position["gross_realized_pnl"]
        entry_fee = float(position["entry_fee"])
        exit_fee = float(position["exit_fee"] or 0)
        rebalancing_fee = float(position["rebalancing_fee"])
        funding = float(position["funding_pnl"])
        entry_ts = int(position["entry_ts"])
        trade_end_ts = (
            min(now_ms, int(position["exit_ts"]))
            if position["exit_ts"] is not None else now_ms
        )
        symbol = str(position["symbol"])
        path = str(position["path"])
        reasons: list[str] = []

        watermark_raw = db.get_meta(f"funding_scanned_through:{symbol}")
        try:
            watermark = int(watermark_raw) if watermark_raw is not None else None
        except (TypeError, ValueError):
            watermark = None
        if watermark is None or watermark < trade_end_ts:
            reasons.append("funding_history_not_scanned_through_trade_end")

        for gap_start, gap_end in coverage_gaps_by_symbol.get(symbol, []):
            if trade_end_ts > gap_start and entry_ts < gap_end:
                reasons.append("historical_funding_outside_exchange_coverage")
                break

        unapplied_settlements = 0
        for record in db.funding_records(
            symbol, start_ts=entry_ts, end_ts=trade_end_ts
        ):
            if not db.funding_already_applied(
                path=path,
                position_id=str(position["position_id"]),
                funding_ts=int(record["funding_ts"]),
            ):
                unapplied_settlements += 1
        if unapplied_settlements:
            reasons.append("observed_settlement_mark_not_applied")

        reasons = list(dict.fromkeys(reasons))
        if reasons:
            funding_status = "INCOMPLETE:" + ";".join(reasons)
        elif bool(position["is_open"]):
            funding_status = "OPEN_RECONCILED_TO_REPORT_TIME"
        else:
            funding_status = "COMPLETE"

        net = (
            float(gross) - entry_fee - rebalancing_fee - exit_fee + funding
            if gross is not None and funding_status == "COMPLETE"
            else None
        )
        trade_rows.append(
            {
                **position,
                "entry_time_utc": _utc(position["entry_ts"]),
                "exit_time_utc": _utc(position["exit_ts"]),
                "entry_book_timestamp_ms": entry_exec.get("book_timestamp_ms"),
                "entry_book_received_timestamp_ms": entry_exec.get(
                    "book_received_timestamp_ms"
                ),
                "entry_slippage_bps": entry_exec.get(
                    "slippage_bps_vs_snapshot_mid"
                ),
                "exit_book_timestamp_ms": exit_exec.get("book_timestamp_ms"),
                "exit_book_received_timestamp_ms": exit_exec.get(
                    "book_received_timestamp_ms"
                ),
                "exit_slippage_bps": exit_exec.get(
                    "slippage_bps_vs_snapshot_mid"
                ),
                "funding_valuation_status": funding_status,
                "unapplied_funding_settlements": unapplied_settlements,
                "net_realized_pnl": net,
            }
        )
    _write_csv(
        REPORT_DIR / "trade_history.csv",
        trade_rows,
        [
            "position_id", "pair_id", "path", "symbol", "side", "quantity",
            "entry_price", "entry_time_utc", "entry_fee", "entry_notional",
            "entry_book_timestamp_ms", "entry_book_received_timestamp_ms",
            "entry_slippage_bps",
            "exit_price", "exit_time_utc", "exit_fee", "exit_book_timestamp_ms",
            "exit_book_received_timestamp_ms", "exit_slippage_bps",
            "gross_realized_pnl", "realized_pnl_to_date", "rebalancing_fee",
            "funding_pnl", "funding_valuation_status",
            "unapplied_funding_settlements", "net_realized_pnl",
            "close_reason", "is_open",
        ],
    )

    equity_rows = db.equity_rows()
    for row in equity_rows:
        row["time_utc"] = _utc(row["snapshot_ts"])
    _write_csv(
        REPORT_DIR / "equity_curve.csv",
        equity_rows,
        [
            "path", "snapshot_ts", "time_utc", "cash", "unrealized_pnl",
            "equity", "long_exposure", "short_exposure", "net_exposure",
            "valuation_quality",
        ],
    )

    curve_data: dict[str, list[tuple[int, float]]] = {}
    dd_data: dict[str, list[tuple[int, float]]] = {}
    path_summary: dict[str, dict[str, Any]] = {}
    for path in PATHS:
        rows = db.equity_rows(path)
        curve = _valid_curve(rows)
        curve_data[path] = curve
        dd_data[path] = _drawdowns(curve)
        valid = [row for row in rows if row["equity"] is not None]
        latest = valid[-1] if valid else None
        max_dd = min((value for _, value in dd_data[path]), default=0.0)
        path_summary[path] = {
            "cash": db.cash(path),
            "latest_equity": latest["equity"] if latest else None,
            "latest_ts": latest["snapshot_ts"] if latest else None,
            "observations": len(valid),
            "max_drawdown_pct": max_dd,
            "positions": db.open_positions(path),
        }
    (REPORT_DIR / "equity_curve.svg").write_text(
        _svg_chart("Relative Trend Continuation — Paper Equity", curve_data),
        encoding="utf-8",
    )
    (REPORT_DIR / "drawdown_curve.svg").write_text(
        _svg_chart("Relative Trend Continuation — Paper Drawdown", dd_data),
        encoding="utf-8",
    )

    universe_rows = [
        dict(row)
        for row in db.connection.execute(
            """SELECT symbol,product_type,eligible,exclusion_reasons,
                      execution_metadata_complete,readiness,daily_count,hourly_count,last_error
               FROM instruments ORDER BY product_type,symbol"""
        ).fetchall()
    ]
    _write_csv(
        REPORT_DIR / "market_universe.csv",
        universe_rows,
        [
            "symbol", "product_type", "eligible", "exclusion_reasons",
            "execution_metadata_complete", "readiness", "daily_count",
            "hourly_count", "last_error",
        ],
    )
    candidates = [
        dict(row)
        for row in db.connection.execute(
            "SELECT * FROM candidates ORDER BY event_ts,symbol"
        ).fetchall()
    ]
    _write_csv(
        REPORT_DIR / "candidate_queue.csv",
        candidates,
        [
            "candidate_id", "symbol", "side", "event_ts", "confirmation_ts",
            "expiry_ts", "z_score", "event_votes", "confirmation_votes",
            "turnover_24h", "status", "terminal_reason", "consumed_pair_id",
        ],
    )

    readiness = db.instrument_counts()
    page_counts = db.page_counts()
    candidate_side_status = {
        (str(row["side"]), str(row["status"])): int(row["n"])
        for row in db.connection.execute(
            """SELECT side,status,COUNT(*) AS n FROM candidates
               WHERE consumed_pair_id IS NULL AND status IN ('PENDING','CONFIRMED')
               GROUP BY side,status"""
        ).fetchall()
    }
    candidate_queue = {
        side: {
            status.lower(): candidate_side_status.get((side, status), 0)
            for status in ("PENDING", "CONFIRMED")
        }
        for side in ("long", "short")
    }
    confirmed_longs = candidate_queue["long"]["confirmed"]
    confirmed_shorts = candidate_queue["short"]["confirmed"]
    if not confirmed_longs:
        pairing_readiness = "blocked: no confirmed long candidate"
    elif not confirmed_shorts:
        pairing_readiness = "blocked: no confirmed short candidate"
    else:
        pairing_readiness = (
            "both directions represented; selection still checks distinct symbols, "
            "current trend majorities, expiry and the four-hour event gap"
        )
    pending_exits = {path: db.pending_exit(path) for path in PATHS}
    health_event = next(
        (event for event in reversed(events)
         if event["event_type"] == "ORDERBOOK_HEALTH_CHECK"),
        None,
    )
    try:
        orderbook_health = (
            json.loads(health_event["details_json"]) if health_event else {}
        )
    except (TypeError, json.JSONDecodeError):
        orderbook_health = {}
    now_text = _utc(now_ms)
    lines = [
        "# Bitget Relative Trend Continuation — Live Paper Status",
        "",
        f"- Report timestamp (UTC): {now_text}",
        f"- Workflow run: {workflow_run or 'local/manual'}",
        "- Strategy: v0.1 (frozen)",
        "- Venue: Bitget public USDT-FUTURES perpetuals",
        "- Execution mode: public-data-only paper simulation; no real/testnet orders",
        "- Scheduled cadence target: every five minutes (best effort)",
        "",
        "## Portfolio paths",
        "",
        "| Path | Initial capital | Cash | Latest valid equity | Valid marks | "
        "Max observed drawdown | Open legs |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for path in PATHS:
        summary = path_summary[path]
        lines.append(
            f"| {path.replace('_', ' ').title()} | 100.00 | "
            f"{_fmt(summary['cash'], 2)} | {_fmt(summary['latest_equity'], 2)} | "
            f"{summary['observations']} | {summary['max_drawdown_pct']:.2f}% | "
            f"{len(summary['positions'])} |"
        )
    lines += [
        "",
        "## Current positions and exit state",
        "",
    ]
    for path in PATHS:
        lines.append(f"### {path.replace('_', ' ').title()}")
        positions_here = path_summary[path]["positions"]
        if not positions_here:
            lines.append("No open paper positions.")
        else:
            lines.extend(
                [
                    "| Symbol | Side | Quantity | Entry | Entry time (UTC) |",
                    "|---|---|---:|---:|---|",
                ]
            )
            for position in positions_here:
                lines.append(
                    f"| {position['symbol']} | {position['side']} | "
                    f"{position['quantity']} | {position['entry_price']} | "
                    f"{_utc(position['entry_ts'])} |"
                )
        pending = pending_exits[path]
        if pending:
            lines.append(
                f"- **Pending paired exit:** {pending['reason']} "
                f"(requested {_utc(pending['requested_ts'])}); the pair remains open "
                "until both legs have fresh executable exit books."
            )
        lines.append("")

    closed_trades = [row for row in trade_rows if row["gross_realized_pnl"] is not None]
    complete_closed_funding = sum(
        1 for row in closed_trades
        if row["funding_valuation_status"] == "COMPLETE"
    )
    incomplete_closed_funding = len(closed_trades) - complete_closed_funding
    outstanding_funding_marks = sum(
        int(row["unapplied_funding_settlements"]) for row in trade_rows
    )
    lines += [
        "## Funding reconciliation",
        "",
        f"- Closed position rows with complete funding valuation: {complete_closed_funding}",
        f"- Closed position rows with incomplete funding valuation: {incomplete_closed_funding}",
        f"- Observed settlements still awaiting exact marks: {outstanding_funding_marks}",
        "- Net realized P&L is shown only when the funding scan is complete through exit, "
        "all observed settlements have exact marks applied, and no known historical "
        "coverage gap overlaps the holding period.",
        "",
        "## Closed trade history",
        "",
    ]
    if closed_trades:
        lines.extend(
            [
                "| Portfolio | Symbol | Side | Entry (UTC) | Exit (UTC) | "
                "Entry slip (bps) | Exit slip (bps) | Gross P&L | Fees | "
                "Funding | Funding valuation | Net P&L | Exit reason |",
                "|---|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---|",
            ]
        )
        for trade in closed_trades:
            fees = (
                float(trade["entry_fee"])
                + float(trade["rebalancing_fee"])
                + float(trade["exit_fee"] or 0)
            )
            net = trade["net_realized_pnl"]
            lines.append(
                f"| {trade['path'].replace('_', ' ').title()} | {trade['symbol']} | "
                f"{trade['side']} | {trade['entry_time_utc']} | "
                f"{trade['exit_time_utc']} | {_fmt(trade['entry_slippage_bps'], 2)} | "
                f"{_fmt(trade['exit_slippage_bps'], 2)} | "
                f"{_fmt(trade['gross_realized_pnl'], 4)} | {_fmt(fees, 4)} | "
                f"{_fmt(trade['funding_pnl'], 4)} | "
                f"{trade['funding_valuation_status']} | {_fmt(net, 4)} | "
                f"{trade['close_reason']} |"
            )
    else:
        lines.append("No closed paper trades yet.")
    exit_events = [
        event for event in events
        if event["event_type"] in {
            "EXIT_REQUESTED", "EXIT_RETRY", "EXIT_BLOCKED", "PAIR_CLOSED",
            "DAILY_TREND_RETAINED",
        }
    ][-20:]
    lines += ["", "## Recent exit events", ""]
    if exit_events:
        lines += [
            "| Time (UTC) | Path | Event | Symbol | Details |",
            "|---|---|---|---|---|",
        ]
        for event in exit_events:
            lines.append(
                f"| {event['event_time_utc']} | {event['path']} | "
                f"{event['event_type']} | {event['symbol'] or '—'} | "
                f"{html.escape(event['details_json'])} |"
            )
    else:
        lines.append("No exit events recorded yet.")
    lines.append("")
    lines.append(
        "Closed trades, exit-event history, equity observations and both charts "
        "are intentionally presented in this same status file."
    )
    lines.append("")
    lines += [
        "## Data readiness",
        "",
        f"- Instrument records: {sum(readiness.values())}",
        f"- Eligible USDT perpetuals inventoried: {len(db.eligible_symbols())}",
        f"- Readiness counts: {readiness}",
        f"- History-page checkpoints: {page_counts}",
        f"- Pullback candidates: {db.candidate_counts()}",
        (
            "- Unconsumed candidate queue by side: "
            f"long pending={candidate_queue['long']['pending']}, "
            f"confirmed={confirmed_longs}; "
            f"short pending={candidate_queue['short']['pending']}, "
            f"confirmed={confirmed_shorts}"
        ),
        f"- Pairing readiness: {pairing_readiness}",
        "",
        "Pair entry requires one confirmed long and one confirmed short on different "
        "symbols, both retaining their current trend majorities and satisfying the "
        "four-hour event-time gap. Fresh, fully executable books are checked separately.",
        "",
        "A symbol is eligible for a signal only after complete daily/hourly history, "
        "current trend-majority confirmation and valid contract metadata. Candidate "
        "entries and exits also require fresh, ordered, non-crossed executable books "
        "and full depth for both legs. Missing data is never substituted.",
        "",
    ]
    if orderbook_health:
        samples = orderbook_health.get("samples", [])
        lines += [
            "## Recent order-book health",
            "",
            f"- Latest sample check: {_utc(health_event['event_ts'])}",
            f"- Eligible-universe coverage: {orderbook_health.get('eligible_universe_count', 0)}",
            f"- Sampling: {orderbook_health.get('sample_method', 'not recorded')}",
            f"- All sampled books valid: {orderbook_health.get('all_samples_valid', False)}",
            f"- Freshness rule: {orderbook_health.get('freshness_basis', 'not recorded')}",
            "",
            "| Symbol | Age at local receipt | Levels (bid / ask) | Result |",
            "|---|---:|---:|---|",
        ]
        for sample in samples:
            if "age_ms_at_receive" in sample:
                age_label = f"{int(sample['age_ms_at_receive']) / 1000:.2f}s"
            else:
                age_label = "—"
            lines.append(
                f"| {sample.get('symbol', '—')} | {age_label} | "
                f"{sample.get('bid_levels', '—')} / {sample.get('ask_levels', '—')} | "
                f"{sample.get('result', 'UNKNOWN')} |"
            )
        lines.append("")
    else:
        lines += ["## Recent order-book health", "", "No depth samples recorded yet.", ""]
    lines += [
        "## Execution blockers",
        "",
        "- Bitget V3 order-book levels contain price and quantity, but the order-book "
        "schema does not explicitly name the quantity unit. For USDT-FUTURES, the "
        "adapter maps that quantity to base coin using Bitget's documented futures "
        "order-quantity and public-fill-size conventions. This is a disclosed "
        "cross-endpoint inference, not a literal unit label on the book response.",
        "- Every candidate pair is independently checked using local book-receive "
        "timestamps: no more than 10 seconds old and no more than 5 seconds ahead "
        "to allow bounded exchange/local clock skew. Both books must also pass "
        "depth ordering, non-crossed-book and full-fill checks.",
        "- History warm-up is incremental across the full eligible universe. A partial "
        "history window is not signal-ready.",
        "- Historical settled funding is limited to the currently exposed 90-day API "
        "window; future settlements are captured prospectively.",
        "",
    ]
    lines += [
        "## Performance reports",
        "",
        "![Equity curve](equity_curve.svg)",
        "",
        "[Combined event ledger](event_ledger.csv) · [Trade history](trade_history.csv) · "
        "[Equity observations](equity_curve.csv) · [Universe coverage](market_universe.csv) · "
        "[Candidate queue](candidate_queue.csv)",
        "",
        "![Drawdown curve](drawdown_curve.svg)",
        "",
        "## Audit",
        "",
        f"- Event records: {len(events)}",
        f"- Persisted positions: {len(positions)}",
        f"- Equity rows (both paths): {len(equity_rows)}",
        "- No fixed take-profit, maximum holding period or synthetic price fills are used.",
        "- If either leg loses its five-of-nine daily trend majority, an explicit paired "
        "exit event is recorded. Both legs remain open until both executable exit fills "
        "are valid; a blocked exit is visible and retried on later five-minute cycles.",
        "",
    ]
    (REPORT_DIR / "STATUS.md").write_text("\n".join(lines), encoding="utf-8")
    return {
        "status": str(REPORT_DIR / "STATUS.md"),
        "events": str(REPORT_DIR / "event_ledger.csv"),
        "trades": str(REPORT_DIR / "trade_history.csv"),
        "equity": str(REPORT_DIR / "equity_curve.csv"),
        "equity_svg": str(REPORT_DIR / "equity_curve.svg"),
        "drawdown_svg": str(REPORT_DIR / "drawdown_curve.svg"),
        "universe": str(REPORT_DIR / "market_universe.csv"),
        "candidates": str(REPORT_DIR / "candidate_queue.csv"),
    }
