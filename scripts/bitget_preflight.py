#!/usr/bin/env python3
"""Read-only public Bitget API preflight; never creates or modifies paper positions."""
from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from relative_trend.bitget import BitgetPublicClient
from relative_trend.universe import PRODUCT_TYPES, inventory_contracts

DAY_MS = 86_400_000


def _decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() else None


def _sample_symbols(
    eligible_rows: list[dict[str, Any]],
    tickers: list[dict[str, Any]],
) -> list[str]:
    """Deterministic high/median/low turnover diagnostic sample, not a universe filter."""
    ticker_map = {
        str(row.get("symbol", "")): row
        for row in tickers
        if row.get("symbol")
    }
    ranked: list[tuple[Decimal, str]] = []
    for contract in eligible_rows:
        symbol = str(contract.get("symbol", ""))
        ticker = ticker_map.get(symbol, {})
        turnover = _decimal(ticker.get("usdtVolume"))
        if turnover is None:
            turnover = _decimal(ticker.get("quoteVolume"))
        if turnover is not None and turnover >= 0:
            ranked.append((turnover, symbol))
    ranked.sort(key=lambda item: (item[0], item[1]))
    if not ranked:
        return []
    indexes = sorted({0, len(ranked) // 2, len(ranked) - 1})
    return [ranked[index][1] for index in indexes]


def _check_candle_spacing(
    candles: list[Any],
    *,
    interval_ms: int,
) -> dict[str, Any]:
    timestamps = [int(candle.timestamp_ms) for candle in candles]
    gaps = [
        {"from_ms": left, "to_ms": right, "gap_ms": right - left}
        for left, right in zip(timestamps, timestamps[1:], strict=False)
        if right - left != interval_ms
    ]
    return {
        "count": len(candles),
        "ascending_unique": timestamps == sorted(set(timestamps)),
        "gap_count": len(gaps),
        "first_timestamp_ms": timestamps[0] if timestamps else None,
        "last_timestamp_ms": timestamps[-1] if timestamps else None,
        "examples": gaps[:5],
    }


def run_preflight(output_path: Path) -> dict[str, Any]:
    client = BitgetPublicClient(requests_per_second=8.0, max_retries=3)
    started_ms = int(time.time() * 1000)
    errors: list[dict[str, str]] = []
    catalogues: dict[str, list[dict[str, Any]]] = {}
    catalogue_errors: dict[str, str] = {}

    for product_type in PRODUCT_TYPES:
        try:
            catalogues[product_type] = client.get_contracts(product_type)
        except Exception as exc:  # report every category failure, do not hide partial inventory
            catalogues[product_type] = []
            catalogue_errors[product_type] = f"{type(exc).__name__}: {exc}"
            errors.append(
                {
                    "stage": "catalogue",
                    "symbol": product_type,
                    "error": catalogue_errors[product_type],
                }
            )

    inventory, classifications = inventory_contracts(catalogues)
    eligible = [
        item["raw"]
        for item in inventory
        if item["strategy_eligible"]
    ]
    ticker_rows: list[dict[str, Any]] = []
    ticker_error = None
    try:
        ticker_rows = client.get_all_tickers("USDT-FUTURES")
    except Exception as exc:
        ticker_error = f"{type(exc).__name__}: {exc}"
        errors.append({"stage": "tickers", "symbol": "USDT-FUTURES", "error": ticker_error})

    ticker_symbols = {
        str(row.get("symbol"))
        for row in ticker_rows
        if row.get("symbol")
    }
    eligible_symbols = {str(row["symbol"]) for row in eligible}
    missing_tickers = sorted(eligible_symbols - ticker_symbols)
    unexpected_tickers = sorted(ticker_symbols - eligible_symbols)
    sample_symbols = _sample_symbols(eligible, ticker_rows)
    ticker_map = {
        str(row.get("symbol")): row
        for row in ticker_rows
        if row.get("symbol")
    }
    contract_map = {
        str(row.get("symbol")): row
        for row in eligible
        if row.get("symbol")
    }

    now_ms = int(time.time() * 1000)
    sample_reports: list[dict[str, Any]] = []
    for symbol in sample_symbols:
        item: dict[str, Any] = {
            "symbol": symbol,
            "contract_metadata": {},
            "ticker": {},
            "hourly_candles": {},
            "daily_utc_candles": {},
            "depth": {},
            "current_funding": {},
            "historical_funding": {},
        }
        contract = contract_map[symbol]
        item["contract_metadata"] = {
            field: contract.get(field)
            for field in (
                "symbol",
                "baseCoin",
                "quoteCoin",
                "symbolType",
                "symbolStatus",
                "supportMarginCoins",
                "minTradeNum",
                "minTradeUSDT",
                "sizeMultiplier",
                "maxMarketOrderQty",
                "takerFeeRate",
                "makerFeeRate",
                "volumePlace",
                "pricePlace",
                "fundInterval",
                "launchTime",
            )
        }
        item["contract_metadata"]["execution_fields_complete"] = all(
            item["contract_metadata"].get(field) not in (None, "")
            for field in (
                "minTradeNum",
                "minTradeUSDT",
                "sizeMultiplier",
                "maxMarketOrderQty",
                "takerFeeRate",
            )
        )
        item["ticker"] = ticker_map.get(symbol, {})
        history_start_ms = now_ms - 90 * DAY_MS
        for label, granularity, interval in (
            ("hourly_candles", "1H", 3_600_000),
            ("daily_utc_candles", "1Dutc", DAY_MS),
        ):
            try:
                candles = client.get_history_candles(
                    symbol=symbol,
                    product_type="USDT-FUTURES",
                    granularity=granularity,
                    start_time_ms=history_start_ms,
                    end_time_ms=now_ms,
                    limit=200,
                )
                item[label] = _check_candle_spacing(
                    candles,
                    interval_ms=interval,
                )
                if not candles:
                    raise ValueError("empty candle response")
            except Exception as exc:
                item[label] = {"error": f"{type(exc).__name__}: {exc}"}
                errors.append(
                    {"stage": label, "symbol": symbol, "error": item[label]["error"]}
                )

        try:
            depth = client.get_depth(symbol, "USDT-FUTURES")
            item["depth"] = {
                "timestamp_ms": depth.timestamp_ms,
                "bid_levels": len(depth.bids),
                "ask_levels": len(depth.asks),
                "best_bid": str(depth.bids[0].price) if depth.bids else None,
                "best_ask": str(depth.asks[0].price) if depth.asks else None,
                "ordered": (
                    [x.price for x in depth.bids] == sorted(
                        (x.price for x in depth.bids), reverse=True
                    )
                    and [x.price for x in depth.asks] == sorted(
                        x.price for x in depth.asks
                    )
                ),
                "non_crossed": bool(
                    depth.bids and depth.asks
                    and depth.bids[0].price < depth.asks[0].price
                ),
                "quantity_unit": depth.quantity_unit,
                "quantity_unit_verified": False,
            }
        except Exception as exc:
            item["depth"] = {"error": f"{type(exc).__name__}: {exc}"}
            errors.append(
                {"stage": "depth", "symbol": symbol, "error": item["depth"]["error"]}
            )

        try:
            current = client.get_current_funding(symbol=symbol)
            item["current_funding"] = {
                "fundingRate": current.get("fundingRate"),
                "fundingRateInterval": current.get("fundingRateInterval"),
                "nextUpdate": current.get("nextUpdate"),
                "schema_valid": all(
                    current.get(field) not in (None, "")
                    for field in ("fundingRate", "fundingRateInterval", "nextUpdate")
                ),
            }
        except Exception as exc:
            item["current_funding"] = {"error": f"{type(exc).__name__}: {exc}"}
            errors.append(
                {
                    "stage": "current_funding",
                    "symbol": symbol,
                    "error": item["current_funding"]["error"],
                }
            )

        try:
            rows, next_cursor = client.get_funding_history(
                symbol=symbol,
                cursor=1,
                limit=100,
            )
            item["historical_funding"] = {
                "count_first_page": len(rows),
                "next_cursor": next_cursor,
                "timestamp_fields_valid": all(
                    _decimal(row.get("fundingRate")) is not None
                    and _decimal(row.get("fundingRateTimestamp")) is not None
                    and int(str(row.get("fundingRateTimestamp", "0"))) > 0
                    for row in rows
                ),
                "first_settlement_ms": rows[0].get("fundingRateTimestamp") if rows else None,
                "last_settlement_ms": rows[-1].get("fundingRateTimestamp") if rows else None,
            }
        except Exception as exc:
            item["historical_funding"] = {"error": f"{type(exc).__name__}: {exc}"}
            errors.append(
                {
                    "stage": "historical_funding",
                    "symbol": symbol,
                    "error": item["historical_funding"]["error"],
                }
            )

        sample_reports.append(item)

    eligible_by_type = {
        product_type: sum(
            classification.eligible_for_initial_portfolio
            for classification in classifications
            if classification.product_type == product_type
        )
        for product_type in PRODUCT_TYPES
    }
    all_categories_present = all(
        product_type in catalogues and product_type not in catalogue_errors
        for product_type in PRODUCT_TYPES
    )
    endpoint_errors = bool(errors)
    # The V3 book schema does not itself state the quantity unit. The
    # adapter uses an explicit cross-endpoint inference for USDT-FUTURES:
    # order qty and non-COIN public-fill sizes are documented as base coin.
    quantity_unit_verified = False
    quantity_unit_basis = (
        "INFERRED_BASE_COIN_FROM_USDT_FUTURES_ORDER_QTY_AND_PUBLIC_FILL_SIZE"
    )
    execution_ready = (
        not endpoint_errors
        and not missing_tickers
        and all_categories_present
        and bool(sample_reports)
        and all(
            item.get("depth", {}).get("ordered") is True
            and item.get("depth", {}).get("non_crossed") is True
            and item.get("depth", {}).get("quantity_unit") == "base_coin"
            and item.get("current_funding", {}).get("schema_valid") is True
            for item in sample_reports
        )
    )
    result = {
        "schema_version": 1,
        "venue": "bitget",
        "mode": "public_read_only_preflight",
        "paper_trading_enabled": False,
        "started_at_ms": started_ms,
        "completed_at_ms": int(time.time() * 1000),
        "product_types": list(PRODUCT_TYPES),
        "catalogue_counts": {
            product_type: len(rows)
            for product_type, rows in catalogues.items()
        },
        "catalogue_errors": catalogue_errors,
        "initial_portfolio_eligibility": {
            "rule": "USDT-FUTURES + perpetual + normal + quoteCoin=USDT + USDT margin support",
            "eligible_count": eligible_by_type.get("USDT-FUTURES", 0),
            "total_inventory_count": len(inventory),
            "no_top_n_cutoff": True,
        },
        "ticker_reconciliation": {
            "ticker_count": len(ticker_rows),
            "eligible_symbol_count": len(eligible_symbols),
            "missing_ticker_count": len(missing_tickers),
            "missing_ticker_examples": missing_tickers[:50],
            "unexpected_ticker_examples": unexpected_tickers[:50],
        },
        "deterministic_diagnostic_sample": sample_symbols,
        "sample_reports": sample_reports,
        "execution_readiness": {
            "result": "CONDITIONAL" if execution_ready else "BLOCKED",
            "quantity_unit_verified": quantity_unit_verified,
            "quantity_unit_basis": quantity_unit_basis,
            "paper_fill_assumption_enabled": execution_ready,
            "reason": (
                "V3 order-book quantities are mapped to base coin for USDT-FUTURES "
                "using the documented futures order-quantity and public-fill-size "
                "conventions. The order-book schema itself does not name the unit; "
                "this remains an explicitly disclosed adapter inference."
                if execution_ready
                else "One or more catalogue, ticker, depth, candle or funding checks failed."
            ),
        },
        "errors": errors,
        "inventory": inventory,
        "notes": [
            "The sample is a schema diagnostic only and never filters the eligible "
            "trading universe.",
            "A current ticker or API success response does not imply executable liquidity.",
            "Historical funding is limited to the latest 90 days; persist later "
            "settlements prospectively.",
            "No historical order-book replay or strategy backtest is performed by this preflight.",
            "No paper positions, simulated fills, or financial state are created.",
        ],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(result, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    temporary.replace(output_path)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports/preflight/bitget-latest.json"),
    )
    args = parser.parse_args()
    result = run_preflight(args.output)
    print(
        json.dumps(
            {
                "output": str(args.output),
                "catalogue_counts": result["catalogue_counts"],
                "eligible_count": result["initial_portfolio_eligibility"]["eligible_count"],
                "execution_readiness": result["execution_readiness"],
                "error_count": len(result["errors"]),
            },
            indent=2,
        )
    )
    return 0 if not result["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
