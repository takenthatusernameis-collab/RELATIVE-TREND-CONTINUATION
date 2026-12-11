"""Bitget product-catalogue preservation and strategy eligibility rules."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PRODUCT_TYPES = ("USDT-FUTURES", "COIN-FUTURES", "USDC-FUTURES")
TRADING_PRODUCT_TYPE = "USDT-FUTURES"


@dataclass(frozen=True, slots=True)
class ContractClassification:
    product_type: str
    symbol: str
    eligible_for_initial_portfolio: bool
    exclusion_reasons: tuple[str, ...]
    execution_metadata_complete: bool


def classify_contract(
    row: dict[str, Any],
    *,
    product_type: str,
) -> ContractClassification:
    """Classify without dropping or silently normalizing any catalogue row."""
    symbol = str(row.get("symbol", "")).strip()
    reasons: list[str] = []
    if not symbol:
        reasons.append("missing_symbol")
    if product_type != TRADING_PRODUCT_TYPE:
        reasons.append("product_type_not_initially_supported")
    if str(row.get("symbolType", "")).strip().lower() != "perpetual":
        reasons.append("not_perpetual")
    if str(row.get("symbolStatus", "")).strip().lower() != "normal":
        reasons.append("symbol_status_not_normal")
    if str(row.get("quoteCoin", "")).strip().upper() != "USDT":
        reasons.append("quote_coin_not_usdt")

    support_margin = row.get("supportMarginCoins")
    if isinstance(support_margin, list) and support_margin:
        supported = {str(value).upper() for value in support_margin}
        if "USDT" not in supported:
            reasons.append("usdt_not_supported_as_margin")
    elif product_type == TRADING_PRODUCT_TYPE:
        reasons.append("margin_currency_metadata_missing")

    required_execution_fields = (
        "minTradeNum",
        "minTradeUSDT",
        "sizeMultiplier",
        "maxMarketOrderQty",
        "takerFeeRate",
        "volumePlace",
        "pricePlace",
    )
    metadata_complete = all(
        row.get(field) not in (None, "") for field in required_execution_fields
    )
    return ContractClassification(
        product_type=product_type,
        symbol=symbol,
        eligible_for_initial_portfolio=not reasons,
        exclusion_reasons=tuple(reasons),
        execution_metadata_complete=metadata_complete,
    )


def inventory_contracts(
    catalogues: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[ContractClassification]]:
    """Preserve raw rows from all product catalogues with a separate classification."""
    inventory: list[dict[str, Any]] = []
    classifications: list[ContractClassification] = []
    for product_type in PRODUCT_TYPES:
        rows = catalogues.get(product_type)
        if rows is None:
            raise ValueError(f"catalogue missing for product type {product_type}")
        for raw in rows:
            if not isinstance(raw, dict):
                raise ValueError(f"non-object contract record for {product_type}")
            classification = classify_contract(raw, product_type=product_type)
            inventory.append(
                {
                    "product_type": product_type,
                    "raw": raw,
                    "strategy_eligible": classification.eligible_for_initial_portfolio,
                    "exclusion_reasons": list(classification.exclusion_reasons),
                    "execution_metadata_complete": classification.execution_metadata_complete,
                }
            )
            classifications.append(classification)
    symbols = [
        (item["product_type"], str(item["raw"].get("symbol", "")))
        for item in inventory
        if item["raw"].get("symbol")
    ]
    if len(symbols) != len(set(symbols)):
        raise ValueError("duplicate symbols within the same Bitget product catalogue")
    return inventory, classifications
