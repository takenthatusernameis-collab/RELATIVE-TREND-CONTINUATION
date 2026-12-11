from relative_trend.paper import PaperDatabase
from relative_trend.runner import _record_tickers, _record_universe, _rotation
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
