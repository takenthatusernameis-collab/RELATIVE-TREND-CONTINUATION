from decimal import Decimal

from relative_trend.models import BookLevel, BookSnapshot
from relative_trend.paper import PaperDatabase
from relative_trend.runner import (
    _depth_health_check,
    _record_tickers,
    _record_universe,
    _rotation,
)
from relative_trend.universe import PRODUCT_TYPES


class FakeCatalogClient:
    def get_contracts(self, product_type):
        rows = {
            "USDT-FUTURES": [
                {
                    "symbol": "BTCUSDT",
                    "symbolType": "perpetual",
                    "symbolStatus": "normal",
                    "quoteCoin": "USDT",
                    "supportMarginCoins": ["USDT"],
                    "minTradeNum": "0.001",
                    "minTradeUSDT": "5",
                    "sizeMultiplier": "0.001",
                    "maxMarketOrderQty": "100",
                    "takerFeeRate": "0.0006",
                    "volumePlace": "3",
                    "pricePlace": "1",
                    "launchTime": "1700000000000",
                }
            ],
            "COIN-FUTURES": [
                {
                    "symbol": "BTCUSDT",
                    "symbolType": "perpetual",
                    "symbolStatus": "normal",
                    "quoteCoin": "BTC",
                    "supportMarginCoins": ["BTC"],
                }
            ],
            "USDC-FUTURES": [
                {
                    "symbol": "BTCUSDT",
                    "symbolType": "perpetual",
                    "symbolStatus": "normal",
                    "quoteCoin": "USDC",
                    "supportMarginCoins": ["USDC"],
                }
            ],
        }
        return rows[product_type]

    def get_all_tickers(self, product_type):
        assert product_type == "USDT-FUTURES"
        return [
            {
                "symbol": "BTCUSDT",
                "lastPr": "100000",
                "bidPr": "99999",
                "askPr": "100001",
                "usdtVolume": "100000000",
                "ts": "1800000000000",
            }
        ]


def test_catalogue_keeps_duplicate_symbol_names_across_product_types(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        counts = _record_universe(db, FakeCatalogClient(), 1_800_000_000_000)
        assert set(counts) == set(PRODUCT_TYPES)
        rows = db.connection.execute(
            "SELECT product_type,symbol FROM catalogue_inventory ORDER BY product_type"
        ).fetchall()
        assert len(rows) == 3
        assert {row["symbol"] for row in rows} == {"BTCUSDT"}
        assert db.eligible_symbols() == ["BTCUSDT"]
        assert db.instrument_counts() == {"HISTORY_PENDING": 1}
    finally:
        db.close()


def test_ticker_snapshots_preserve_source_time_bid_ask_and_turnover(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        now_ms = 1_800_000_000_000
        tickers = _record_tickers(db, FakeCatalogClient(), now_ms)
        assert tickers["BTCUSDT"]["bidPr"] == "99999"
        row = db.connection.execute(
            "SELECT * FROM snapshots WHERE symbol='BTCUSDT'"
        ).fetchone()
        assert row["snapshot_ts"] == now_ms
        assert row["best_bid"] == "99999"
        assert row["best_ask"] == "100001"
        assert row["quote_turnover_24h"] == "100000000"
    finally:
        db.close()


def test_rotating_symbol_batches_are_deterministic(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        values = [f"COIN{i:03d}" for i in range(7)]
        first = _rotation(db, "cursor", values, 3)
        second = _rotation(db, "cursor", values, 3)
        third = _rotation(db, "cursor", values, 3)
        assert first == values[:3]
        assert second == values[3:6]
        assert third == [values[6], values[0], values[1]]
    finally:
        db.close()


class FakeDepthClient:
    def __init__(self) -> None:
        self.requested: list[str] = []

    def get_depth(self, symbol: str, product_type: str) -> BookSnapshot:
        assert product_type == "USDT-FUTURES"
        self.requested.append(symbol)
        return BookSnapshot(
            symbol=symbol,
            timestamp_ms=1_800_000_002_000,
            bids=(BookLevel(Decimal("100"), Decimal("10")),),
            asks=(BookLevel(Decimal("101"), Decimal("10")),),
            quantity_unit="base_coin",
            received_timestamp_ms=1_800_000_001_000,
        )


def test_orderbook_health_check_samples_full_universe_extremes_and_median(tmp_path):
    db = PaperDatabase(tmp_path / "paper.sqlite3")
    try:
        symbols = ["AUSDT", "BUSDT", "CUSDT", "DUSDT", "EUSDT"]
        tickers = {
            symbol: {"usdtVolume": str((index + 1) * 100)}
            for index, symbol in enumerate(symbols)
        }
        client = FakeDepthClient()

        result = _depth_health_check(
            db, client, tickers, symbols, 1_800_000_000_000
        )

        assert client.requested == ["AUSDT", "CUSDT", "EUSDT"]
        assert result["all_samples_valid"] is True
        assert all(row["age_ms_at_receive"] == -1_000 for row in result["samples"])
        assert all(row["clock_skew_ahead_ms"] == 1_000 for row in result["samples"])
        assert all(
            row["quantity_unit_basis"]
            == "cross_endpoint_inference_for_usdt_futures"
            for row in result["samples"]
        )
        events = [
            row for row in db.event_rows()
            if row["event_type"] == "ORDERBOOK_HEALTH_CHECK"
        ]
        assert len(events) == 1
    finally:
        db.close()
