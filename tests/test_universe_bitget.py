from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from relative_trend.bitget import BitgetPublicClient
from relative_trend.universe import PRODUCT_TYPES, classify_contract, inventory_contracts


def contract(**updates: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "baseCoin": "BTC",
        "quoteCoin": "USDT",
        "symbolType": "perpetual",
        "symbolStatus": "normal",
        "supportMarginCoins": ["USDT"],
        "minTradeNum": "0.001",
        "minTradeUSDT": "5",
        "sizeMultiplier": "0.001",
        "maxMarketOrderQty": "100",
        "takerFeeRate": "0.0006",
        "volumePlace": "3",
        "pricePlace": "1",
    }
    row.update(updates)
    return row


def test_only_normal_usdt_perpetuals_are_initially_eligible() -> None:
    result = classify_contract(contract(), product_type="USDT-FUTURES")
    assert result.eligible_for_initial_portfolio
    assert result.execution_metadata_complete

    delivery = classify_contract(
        contract(symbolType="delivery"),
        product_type="USDT-FUTURES",
    )
    assert not delivery.eligible_for_initial_portfolio
    assert "not_perpetual" in delivery.exclusion_reasons

    inactive = classify_contract(
        contract(symbolStatus="off"),
        product_type="USDT-FUTURES",
    )
    assert "symbol_status_not_normal" in inactive.exclusion_reasons

    coin_margined = classify_contract(
        contract(quoteCoin="BTC"),
        product_type="COIN-FUTURES",
    )
    assert "product_type_not_initially_supported" in coin_margined.exclusion_reasons


def test_inventory_preserves_all_product_catalogue_rows() -> None:
    catalogues = {
        "USDT-FUTURES": [contract()],
        "COIN-FUTURES": [contract(symbol="BTCUSD", quoteCoin="USD")],
        "USDC-FUTURES": [contract(symbol="ETHUSDC", baseCoin="ETH", quoteCoin="USDC")],
    }
    inventory, classifications = inventory_contracts(catalogues)
    assert len(inventory) == 3
    assert len(classifications) == 3
    assert sum(item["strategy_eligible"] for item in inventory) == 1
    assert set(row["product_type"] for row in inventory) == set(PRODUCT_TYPES)


def test_non_object_catalogue_rows_are_not_silently_discarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BitgetPublicClient()
    monkeypatch.setattr(
        client,
        "get_json",
        lambda path, params: {"code": "00000", "data": [{"symbol": "BTCUSDT"}, None]},
    )
    with pytest.raises(Exception, match="list of objects"):
        client.get_contracts("USDT-FUTURES")


def test_missing_catalogue_is_not_treated_as_empty_universe() -> None:
    with pytest.raises(ValueError, match="catalogue missing"):
        inventory_contracts({"USDT-FUTURES": []})


def test_contract_duplicate_within_category_fails_closed() -> None:
    with pytest.raises(ValueError, match="duplicate symbols"):
        inventory_contracts(
            {
                "USDT-FUTURES": [contract(), contract()],
                "COIN-FUTURES": [],
                "USDC-FUTURES": [],
            }
        )


def test_v3_usdt_orderbook_uses_inferred_base_coin_quantities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BitgetPublicClient()
    requests: list[tuple[str, dict[str, str | int]]] = []

    def fake_get_json(path: str, params: dict[str, str | int]) -> dict[str, Any]:
        requests.append((path, params))
        return {
            "code": "00000",
            "data": {
                "a": [["101", "10.000"]],
                "b": [["100", "20.000"]],
                "ts": "1700000000000",
            },
        }

    monkeypatch.setattr(client, "get_json", fake_get_json)
    book = client.get_depth("BTCUSDT", "USDT-FUTURES")

    assert requests == [(
        "/api/v3/market/orderbook",
        {"category": "USDT-FUTURES", "symbol": "BTCUSDT", "limit": "1000"},
    )]
    assert book.quantity_unit == "base_coin"
    assert book.received_timestamp_ms is not None
    assert book.asks[0].base_quantity == Decimal("10.000")
    assert book.bids[0].base_quantity == Decimal("20.000")


def test_v3_orderbook_rejects_unvalidated_non_usdt_product_types() -> None:
    client = BitgetPublicClient()
    with pytest.raises(ValueError, match="only for USDT-FUTURES"):
        client.get_depth("BTCUSD", "COIN-FUTURES")


def test_bitget_history_candle_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    client = BitgetPublicClient()
    monkeypatch.setattr(
        client,
        "get_json",
        lambda path, params: {
            "code": "00000",
            "data": [
                ["1700003600000", "100", "102", "99", "101", "10", "1010"],
                ["1700000000000", "99", "101", "98", "100", "9", "900"],
            ],
        },
    )
    candles = client.get_history_candles(
        symbol="BTCUSDT",
        product_type="USDT-FUTURES",
        granularity="1H",
        start_time_ms=1_699_999_000_000,
        end_time_ms=1_700_010_000_000,
    )
    assert [row.timestamp_ms for row in candles] == sorted(
        row.timestamp_ms for row in candles
    )
    assert candles[0].close == 100
    assert candles[1].quote_volume == 1010


def test_funding_history_uses_page_number_when_cursor_not_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BitgetPublicClient()
    monkeypatch.setattr(
        client,
        "get_json",
        lambda path, params: {
            "code": "00000",
            "data": {
                "resultList": [
                    {"symbol": "BTCUSDT", "fundingRate": "0.0001", "fundingRateTimestamp": str(i)}
                    for i in range(100)
                ]
            },
        },
    )
    rows, next_cursor = client.get_funding_history(
        symbol="BTCUSDT",
        cursor=1,
        limit=100,
    )
    assert len(rows) == 100
    assert next_cursor == "2"


def test_short_funding_page_ends_pagination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BitgetPublicClient()
    monkeypatch.setattr(
        client,
        "get_json",
        lambda path, params: {
            "code": "00000",
            "data": {"resultList": [{"fundingRate": "0.0001"}]},
        },
    )
    rows, next_cursor = client.get_funding_history(symbol="BTCUSDT")
    assert len(rows) == 1
    assert next_cursor is None
