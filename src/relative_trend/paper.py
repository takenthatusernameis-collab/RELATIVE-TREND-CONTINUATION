"""Durable, idempotent paper-account state and event ledger.

SQLite is the canonical local state restored between serialized GitHub Actions runs.
All portfolio cash flows use Decimal strings; events are append-only and keyed
by deterministic SHA-256 identifiers.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

from .execution import funding_cashflow_usdt
from .models import Candle

PATHS = ("equal_exposure", "inverse_volatility")
INITIAL_EQUITY = Decimal("100")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def stable_id(*parts: object) -> str:
    raw = "\x1f".join(str(part) for part in parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _decimal(value: Any) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("accounting values must be finite")
    return result


class PaperDatabase:
    """SQLite state store with atomic pair accounting and append-only events."""

    def __init__(self, path: str | Path = "state/relative_trend.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=30000")
        self._create_schema()

    def _create_schema(self) -> None:
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS portfolios (
            path TEXT PRIMARY KEY, initial_equity TEXT NOT NULL,
            cash TEXT NOT NULL, created_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS instruments (
            symbol TEXT PRIMARY KEY, product_type TEXT NOT NULL,
            eligible INTEGER NOT NULL, exclusion_reasons TEXT NOT NULL,
            execution_metadata_complete INTEGER NOT NULL,
            readiness TEXT NOT NULL, raw_json TEXT NOT NULL,
            first_seen_ts INTEGER NOT NULL, last_seen_ts INTEGER NOT NULL,
            daily_count INTEGER NOT NULL DEFAULT 0,
            hourly_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        );
        CREATE TABLE IF NOT EXISTS catalogue_inventory (
            product_type TEXT NOT NULL, symbol TEXT NOT NULL,
            symbol_type TEXT NOT NULL, symbol_status TEXT NOT NULL,
            quote_coin TEXT NOT NULL, eligible_for_strategy INTEGER NOT NULL,
            exclusion_reasons TEXT NOT NULL, raw_json TEXT NOT NULL,
            first_seen_ts INTEGER NOT NULL, last_seen_ts INTEGER NOT NULL,
            PRIMARY KEY(product_type,symbol)
        );
        CREATE TABLE IF NOT EXISTS candles (
            symbol TEXT NOT NULL, interval TEXT NOT NULL, timestamp_ms INTEGER NOT NULL,
            open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
            base_volume REAL NOT NULL, quote_volume REAL NOT NULL,
            source_hash TEXT NOT NULL, fetched_ts INTEGER NOT NULL,
            PRIMARY KEY(symbol, interval, timestamp_ms)
        );
        CREATE INDEX IF NOT EXISTS idx_candles_lookup
            ON candles(symbol, interval, timestamp_ms);
        CREATE TABLE IF NOT EXISTS history_pages (
            symbol TEXT NOT NULL, interval TEXT NOT NULL, start_ms INTEGER NOT NULL,
            end_ms INTEGER NOT NULL, fetched_ts INTEGER NOT NULL, row_count INTEGER NOT NULL,
            response_hash TEXT NOT NULL, status TEXT NOT NULL, error TEXT,
            PRIMARY KEY(symbol, interval, start_ms, end_ms)
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            symbol TEXT NOT NULL, bucket_ts INTEGER NOT NULL, snapshot_ts INTEGER NOT NULL,
            last_price TEXT, best_bid TEXT, best_ask TEXT, quote_turnover_24h TEXT,
            source_json TEXT NOT NULL,
            PRIMARY KEY(symbol, bucket_ts)
        );
        CREATE TABLE IF NOT EXISTS candidates (
            candidate_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, side TEXT NOT NULL,
            event_ts INTEGER NOT NULL, confirmation_ts INTEGER, expiry_ts INTEGER NOT NULL,
            z_score REAL NOT NULL, event_votes INTEGER NOT NULL,
            confirmation_votes INTEGER, turnover_24h TEXT, status TEXT NOT NULL,
            terminal_reason TEXT, consumed_pair_id TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_candidates_status
            ON candidates(status, side, event_ts);
        CREATE TABLE IF NOT EXISTS funding (
            symbol TEXT NOT NULL, funding_ts INTEGER NOT NULL, rate TEXT NOT NULL,
            raw_json TEXT NOT NULL, retrieved_ts INTEGER NOT NULL,
            PRIMARY KEY(symbol, funding_ts)
        );
        CREATE TABLE IF NOT EXISTS positions (
            position_id TEXT PRIMARY KEY, pair_id TEXT NOT NULL, path TEXT NOT NULL,
            symbol TEXT NOT NULL, side TEXT NOT NULL, quantity TEXT NOT NULL,
            entry_price TEXT NOT NULL, entry_ts INTEGER NOT NULL,
            entry_fee TEXT NOT NULL, entry_notional TEXT NOT NULL,
            funding_pnl TEXT NOT NULL DEFAULT '0', is_open INTEGER NOT NULL DEFAULT 1,
            exit_price TEXT, exit_ts INTEGER, gross_realized_pnl TEXT,
            exit_fee TEXT, close_reason TEXT,
            realized_pnl_to_date TEXT NOT NULL DEFAULT '0',
            rebalancing_fee TEXT NOT NULL DEFAULT '0',
            FOREIGN KEY(path) REFERENCES portfolios(path)
        );
        CREATE INDEX IF NOT EXISTS idx_positions_open
            ON positions(path, is_open, symbol);
        CREATE TABLE IF NOT EXISTS funding_applied (
            path TEXT NOT NULL, position_id TEXT NOT NULL, funding_ts INTEGER NOT NULL,
            amount TEXT NOT NULL, mark_price TEXT NOT NULL, mark_timestamp_ms INTEGER NOT NULL,
            PRIMARY KEY(path, position_id, funding_ts),
            FOREIGN KEY(position_id) REFERENCES positions(position_id)
        );
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY, event_ts INTEGER NOT NULL, path TEXT NOT NULL,
            event_type TEXT NOT NULL, symbol TEXT, side TEXT, quantity TEXT,
            price TEXT, notional TEXT, fee TEXT, pnl TEXT, reference_id TEXT NOT NULL,
            details_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_order
            ON events(event_ts, event_type, path);
        CREATE TABLE IF NOT EXISTS equity_curve (
            path TEXT NOT NULL, snapshot_ts INTEGER NOT NULL, cash TEXT NOT NULL,
            unrealized_pnl TEXT, equity TEXT, long_exposure TEXT NOT NULL,
            short_exposure TEXT NOT NULL, net_exposure TEXT NOT NULL,
            valuation_quality TEXT NOT NULL,
            PRIMARY KEY(path, snapshot_ts),
            FOREIGN KEY(path) REFERENCES portfolios(path)
        );
        """)
        position_columns = {
            row["name"] for row in self.connection.execute(
                "PRAGMA table_info(positions)"
            ).fetchall()
        }
        if "realized_pnl_to_date" not in position_columns:
            self.connection.execute(
                "ALTER TABLE positions ADD COLUMN realized_pnl_to_date TEXT NOT NULL DEFAULT '0'"
            )
        if "rebalancing_fee" not in position_columns:
            self.connection.execute(
                "ALTER TABLE positions ADD COLUMN rebalancing_fee TEXT NOT NULL DEFAULT '0'"
            )
        self.connection.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def close(self) -> None:
        if self.connection:
            if self.connection.in_transaction:
                self.connection.commit()
            self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.connection.commit()
            self.connection.close()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.connection.execute(
            "SELECT value FROM metadata WHERE key=?", (key,)
        ).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        self.connection.execute(
            """INSERT INTO metadata(key,value) VALUES(?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (key, str(value)),
        )
        self.connection.commit()

    def initialize_portfolios(self, now_ts: int) -> None:
        if now_ts <= 0:
            raise ValueError("initialization timestamp must be positive")
        with self.transaction() as db:
            for path in PATHS:
                db.execute(
                    """INSERT OR IGNORE INTO portfolios(path,initial_equity,cash,created_ts)
                       VALUES(?,?,?,?)""",
                    (path, str(INITIAL_EQUITY), str(INITIAL_EQUITY), now_ts),
                )

    def cash(self, path: str) -> Decimal:
        row = self.connection.execute(
            "SELECT cash FROM portfolios WHERE path=?", (path,)
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown paper path: {path}")
        return Decimal(row["cash"])

    def append_event(
        self,
        *,
        event_ts: int,
        path: str,
        event_type: str,
        reference_id: str,
        symbol: str | None = None,
        side: str | None = None,
        quantity: Decimal | str | None = None,
        price: Decimal | str | None = None,
        notional: Decimal | str | None = None,
        fee: Decimal | str | None = None,
        pnl: Decimal | str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> str:
        event_id = stable_id(path, event_type, reference_id, symbol or "")
        transaction_already_open = self.connection.in_transaction
        self.connection.execute(
            """INSERT OR IGNORE INTO events(
               event_id,event_ts,path,event_type,symbol,side,quantity,price,
               notional,fee,pnl,reference_id,details_json
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event_id, event_ts, path, event_type, symbol, side,
                None if quantity is None else str(quantity),
                None if price is None else str(price),
                None if notional is None else str(notional),
                None if fee is None else str(fee),
                None if pnl is None else str(pnl),
                reference_id, _json(details or {}),
            ),
        )
        # Standalone event writes must be durable before a later explicit
        # BEGIN IMMEDIATE. When called inside a transaction, leave commit to
        # the caller so the event is atomic with its related state changes.
        if not transaction_already_open:
            self.connection.commit()
        return event_id

    def record_instrument(
        self,
        *,
        symbol: str,
        product_type: str,
        eligible: bool,
        exclusion_reasons: Sequence[str],
        execution_metadata_complete: bool,
        raw: Mapping[str, Any],
        now_ts: int,
    ) -> None:
        if not symbol.strip() or now_ts <= 0:
            raise ValueError("instrument symbol and timestamp are required")
        self.connection.execute(
            """INSERT INTO instruments(
               symbol,product_type,eligible,exclusion_reasons,
               execution_metadata_complete,readiness,raw_json,first_seen_ts,last_seen_ts
               ) VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(symbol) DO UPDATE SET
                 product_type=excluded.product_type, eligible=excluded.eligible,
                 exclusion_reasons=excluded.exclusion_reasons,
                 execution_metadata_complete=excluded.execution_metadata_complete,
                 readiness=CASE
                   WHEN excluded.eligible=0 THEN 'EXCLUDED_WITH_REASON'
                   WHEN instruments.eligible=0 AND excluded.eligible=1 THEN 'HISTORY_PENDING'
                   ELSE instruments.readiness END,
                 raw_json=excluded.raw_json,last_seen_ts=excluded.last_seen_ts""",
            (
                symbol, product_type, int(eligible), _json(list(exclusion_reasons)),
                int(execution_metadata_complete),
                "HISTORY_PENDING" if eligible else "EXCLUDED_WITH_REASON",
                _json(raw), now_ts, now_ts,
            ),
        )


    def record_catalogue_row(
        self, *, product_type: str, symbol: str, raw: Mapping[str, Any],
        eligible: bool, exclusion_reasons: Sequence[str], now_ts: int,
    ) -> None:
        """Preserve each native exchange catalogue record by product type + symbol."""
        if not product_type or not symbol or now_ts <= 0:
            raise ValueError("catalogue product type, symbol and timestamp are required")
        self.connection.execute(
            """INSERT INTO catalogue_inventory(
               product_type,symbol,symbol_type,symbol_status,quote_coin,
               eligible_for_strategy,exclusion_reasons,raw_json,first_seen_ts,last_seen_ts
               ) VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(product_type,symbol) DO UPDATE SET
                 symbol_type=excluded.symbol_type,symbol_status=excluded.symbol_status,
                 quote_coin=excluded.quote_coin,
                 eligible_for_strategy=excluded.eligible_for_strategy,
                 exclusion_reasons=excluded.exclusion_reasons,
                 raw_json=excluded.raw_json,last_seen_ts=excluded.last_seen_ts""",
            (
                product_type, symbol, str(raw.get("symbolType", "")),
                str(raw.get("symbolStatus", "")), str(raw.get("quoteCoin", "")),
                int(eligible), _json(list(exclusion_reasons)), _json(raw),
                now_ts, now_ts,
            ),
        )

    def mark_missing_catalogue_instruments(
        self, *, product_type: str, active_symbols: Sequence[str], now_ts: int
    ) -> list[str]:
        """Retain missing contracts and make any held market non-entry-eligible."""
        current = set(active_symbols)
        previous = [
            str(row["symbol"]) for row in self.connection.execute(
                "SELECT symbol FROM instruments WHERE product_type=? AND eligible=1",
                (product_type,),
            ).fetchall()
        ]
        missing = sorted(set(previous) - current)
        for symbol in missing:
            self.connection.execute(
                """UPDATE instruments SET eligible=0,readiness='EXCLUDED_WITH_REASON',
                   exclusion_reasons=?,last_error=? WHERE symbol=?""",
                (
                    _json(["not_present_in_latest_contract_catalogue"]),
                    f"not present in catalogue refresh at {now_ts}",
                    symbol,
                ),
            )
            self.append_event(
                event_ts=now_ts, path="shared", event_type="CONTRACT_MISSING_FROM_CATALOGUE",
                reference_id=f"{product_type}:{symbol}:{now_ts // 300_000}",
                symbol=symbol,
                details={"product_type": product_type, "no_new_entries": True},
            )
        self.connection.commit()
        return missing

    def record_snapshot(
        self, *, symbol: str, bucket_ts: int, snapshot_ts: int,
        last_price: Any, best_bid: Any, best_ask: Any,
        quote_turnover_24h: Any, raw: Mapping[str, Any],
    ) -> None:
        self.connection.execute(
            """INSERT INTO snapshots(
               symbol,bucket_ts,snapshot_ts,last_price,best_bid,best_ask,
               quote_turnover_24h,source_json
               ) VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(symbol,bucket_ts) DO UPDATE SET
                 snapshot_ts=excluded.snapshot_ts,last_price=excluded.last_price,
                 best_bid=excluded.best_bid,best_ask=excluded.best_ask,
                 quote_turnover_24h=excluded.quote_turnover_24h,
                 source_json=excluded.source_json""",
            (
                symbol, bucket_ts, snapshot_ts,
                None if last_price in (None, "") else str(last_price),
                None if best_bid in (None, "") else str(best_bid),
                None if best_ask in (None, "") else str(best_ask),
                None if quote_turnover_24h in (None, "") else str(quote_turnover_24h),
                _json(raw),
            ),
        )

    def record_candle_page(
        self, *, symbol: str, interval: str, start_ms: int, end_ms: int,
        candles: Sequence[Candle], response_hash: str, fetched_ts: int,
    ) -> None:
        if end_ms <= start_ms or fetched_ts <= 0:
            raise ValueError("invalid source page interval or retrieval timestamp")
        with self.transaction() as db:
            for candle in candles:
                db.execute(
                    """INSERT INTO candles(
                       symbol,interval,timestamp_ms,open,high,low,close,
                       base_volume,quote_volume,source_hash,fetched_ts
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(symbol,interval,timestamp_ms) DO UPDATE SET
                         open=excluded.open,high=excluded.high,low=excluded.low,
                         close=excluded.close,base_volume=excluded.base_volume,
                         quote_volume=excluded.quote_volume,
                         source_hash=excluded.source_hash,fetched_ts=excluded.fetched_ts""",
                    (
                        symbol, interval, candle.timestamp_ms, candle.open, candle.high,
                        candle.low, candle.close, candle.base_volume, candle.quote_volume,
                        response_hash, fetched_ts,
                    ),
                )
            db.execute(
                """INSERT INTO history_pages(
                   symbol,interval,start_ms,end_ms,fetched_ts,row_count,response_hash,status
                   ) VALUES(?,?,?,?,?,?,?,'SUCCESS')
                   ON CONFLICT(symbol,interval,start_ms,end_ms) DO UPDATE SET
                     fetched_ts=excluded.fetched_ts,row_count=excluded.row_count,
                     response_hash=excluded.response_hash,status='SUCCESS',error=NULL""",
                (symbol, interval, start_ms, end_ms, fetched_ts, len(candles), response_hash),
            )

    def record_page_error(
        self, *, symbol: str, interval: str, start_ms: int, end_ms: int,
        fetched_ts: int, error: str,
    ) -> None:
        self.connection.execute(
            """INSERT INTO history_pages(
               symbol,interval,start_ms,end_ms,fetched_ts,row_count,response_hash,status,error
               ) VALUES(?,?,?,?,?,0,'','ERROR',?)
               ON CONFLICT(symbol,interval,start_ms,end_ms) DO UPDATE SET
                 fetched_ts=excluded.fetched_ts,status='ERROR',error=excluded.error""",
            (symbol, interval, start_ms, end_ms, fetched_ts, error[:1000]),
        )
        self.connection.execute(
            "UPDATE instruments SET last_error=? WHERE symbol=?",
            (error[:1000], symbol),
        )
        self.connection.commit()

    def candles(self, symbol: str, interval: str, *, limit: int | None = None) -> list[Candle]:
        sql = """SELECT timestamp_ms,open,high,low,close,base_volume,quote_volume
                 FROM candles WHERE symbol=? AND interval=? ORDER BY timestamp_ms"""
        params: list[Any] = [symbol, interval]
        if limit is not None:
            sql = """SELECT * FROM (
                     SELECT timestamp_ms,open,high,low,close,base_volume,quote_volume
                     FROM candles WHERE symbol=? AND interval=?
                     ORDER BY timestamp_ms DESC LIMIT ?
                     ) ORDER BY timestamp_ms"""
            params.append(limit)
        rows = self.connection.execute(sql, params).fetchall()
        return [
            Candle(
                timestamp_ms=int(row["timestamp_ms"]), open=float(row["open"]),
                high=float(row["high"]), low=float(row["low"]), close=float(row["close"]),
                base_volume=float(row["base_volume"]), quote_volume=float(row["quote_volume"]),
            )
            for row in rows
        ]

    def update_readiness(
        self, symbol: str, *, daily_count: int, hourly_count: int,
        readiness: str, error: str | None = None,
    ) -> None:
        self.connection.execute(
            """UPDATE instruments SET daily_count=?,hourly_count=?,readiness=?,last_error=?
               WHERE symbol=?""",
            (daily_count, hourly_count, readiness, error, symbol),
        )
        self.connection.commit()

    def eligible_symbols(self) -> list[str]:
        rows = self.connection.execute(
            "SELECT symbol FROM instruments WHERE eligible=1 ORDER BY symbol"
        ).fetchall()
        return [str(row["symbol"]) for row in rows]

    def ready_symbols(self) -> list[str]:
        rows = self.connection.execute(
            "SELECT symbol FROM instruments "
            "WHERE eligible=1 AND readiness='SIGNAL_READY' ORDER BY symbol"
        ).fetchall()
        return [str(row["symbol"]) for row in rows]

    def instrument_counts(self) -> dict[str, int]:
        rows = self.connection.execute(
            "SELECT readiness,COUNT(*) n FROM instruments GROUP BY readiness"
        ).fetchall()
        return {str(row["readiness"]): int(row["n"]) for row in rows}

    def upsert_candidate(
        self, *, candidate_id: str, symbol: str, side: str, event_ts: int,
        expiry_ts: int, z_score: float, event_votes: int, turnover_24h: Any,
    ) -> bool:
        cursor = self.connection.execute(
            """INSERT OR IGNORE INTO candidates(
               candidate_id,symbol,side,event_ts,expiry_ts,z_score,event_votes,
               turnover_24h,status
               ) VALUES(?,?,?,?,?,?,?,?,'PENDING')""",
            (
                candidate_id, symbol, side, event_ts, expiry_ts, z_score,
                event_votes, None if turnover_24h is None else str(turnover_24h),
            ),
        )
        inserted = cursor.rowcount == 1
        if inserted:
            self.append_event(
                event_ts=event_ts, path="shared", event_type="PULLBACK_DETECTED",
                reference_id=candidate_id, symbol=symbol, side=side,
                details={"z_score": z_score, "trend_votes": event_votes},
            )
            self.connection.commit()
        return inserted

    def confirm_candidate(
        self, candidate_id: str, *, confirmation_ts: int, trend_votes: int
    ) -> None:
        self.connection.execute(
            """UPDATE candidates SET confirmation_ts=?,confirmation_votes=?,status='CONFIRMED'
               WHERE candidate_id=? AND status='PENDING'""",
            (confirmation_ts, trend_votes, candidate_id),
        )
        self.append_event(
            event_ts=confirmation_ts, path="shared", event_type="PULLBACK_CONFIRMED",
            reference_id=candidate_id,
            details={"confirmation_votes": trend_votes},
        )
        self.connection.commit()

    def terminal_candidate(self, candidate_id: str, *, event_ts: int,
                           status: str, reason: str) -> None:
        row = self.connection.execute(
            "SELECT symbol,side FROM candidates WHERE candidate_id=?", (candidate_id,)
        ).fetchone()
        if row is None:
            return
        self.connection.execute(
            """UPDATE candidates SET status=?,terminal_reason=?
               WHERE candidate_id=? AND status IN ('PENDING','CONFIRMED')""",
            (status, reason, candidate_id),
        )
        self.append_event(
            event_ts=event_ts, path="shared", event_type=f"CANDIDATE_{status}",
            reference_id=candidate_id, symbol=row["symbol"], side=row["side"],
            details={"reason": reason},
        )
        self.connection.commit()

    def candidates(self, side: str | None = None) -> list[dict[str, Any]]:
        sql = """SELECT * FROM candidates
                 WHERE status='CONFIRMED' AND consumed_pair_id IS NULL"""
        params: tuple[Any, ...] = ()
        if side:
            sql += " AND side=?"
            params = (side,)
        sql += " ORDER BY event_ts,symbol"
        return [dict(row) for row in self.connection.execute(sql, params).fetchall()]

    def open_positions(self, path: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM positions WHERE is_open=1"
        params: tuple[Any, ...] = ()
        if path:
            sql += " AND path=?"
            params = (path,)
        sql += " ORDER BY path,symbol"
        return [dict(row) for row in self.connection.execute(sql, params).fetchall()]

    def position_quantity_at(
        self, *, position_id: str, timestamp_ms: int
    ) -> Decimal | None:
        """Reconstruct the base quantity held immediately before a settlement."""
        position = self.connection.execute(
            "SELECT * FROM positions WHERE position_id=?",
            (position_id,),
        ).fetchone()
        if position is None:
            return None
        entry_ts = int(position["entry_ts"])
        exit_ts = position["exit_ts"]
        if timestamp_ms <= entry_ts:
            return None
        if exit_ts is not None and timestamp_ms > int(exit_ts):
            return None

        opening = self.connection.execute(
            """SELECT quantity FROM events
               WHERE path=? AND event_type='PAIR_OPENED'
                 AND reference_id=? AND symbol=?
               ORDER BY event_ts,event_id LIMIT 1""",
            (position["path"], position["pair_id"], position["symbol"]),
        ).fetchone()
        if opening is None:
            return None
        quantity = _decimal(opening["quantity"])

        rebalances = self.connection.execute(
            """SELECT event_ts,details_json FROM events
               WHERE path=? AND event_type='POSITION_REBALANCED'
                 AND symbol=? AND event_ts<?
               ORDER BY event_ts,event_id""",
            (position["path"], position["symbol"], timestamp_ms),
        ).fetchall()
        for event in rebalances:
            details = json.loads(event["details_json"])
            if str(details.get("pair_id", "")) != str(position["pair_id"]):
                continue
            if "new_quantity" not in details:
                return None
            quantity = _decimal(details["new_quantity"])
            if quantity <= 0:
                return None
        return quantity if quantity > 0 else None

    def open_pair(
        self, *, path: str, pair_id: str, event_ts: int,
        legs: Sequence[Mapping[str, Any]], details: Mapping[str, Any] | None = None,
    ) -> None:
        if path not in PATHS or len(legs) != 2:
            raise ValueError("a paper pair requires a known path and exactly two legs")
        prepared = []
        sides = set()
        symbols = set()
        for leg in legs:
            symbol = str(leg["symbol"])
            side = str(leg["side"])
            qty = _decimal(leg["quantity"])
            price = _decimal(leg["price"])
            fee = _decimal(leg["fee"])
            notional = qty * price
            if side not in ("long", "short") or qty <= 0 or price <= 0 or fee < 0:
                raise ValueError("invalid pair leg")
            if symbol in symbols:
                raise ValueError("pair legs must be different symbols")
            symbols.add(symbol)
            sides.add(side)
            prepared.append((symbol, side, qty, price, fee, notional))
        if sides != {"long", "short"}:
            raise ValueError("pair must contain one long and one short")
        with self.transaction() as db:
            existing = db.execute(
                "SELECT COUNT(*) AS n FROM positions WHERE path=? AND is_open=1",
                (path,),
            ).fetchone()["n"]
            if existing:
                raise ValueError("cannot open another pair while a pair is already open")
            portfolio = db.execute(
                "SELECT cash FROM portfolios WHERE path=?", (path,)
            ).fetchone()
            if portfolio is None:
                raise KeyError(f"paper path {path} is not initialized")
            cash = Decimal(portfolio["cash"])
            for symbol, side, qty, price, fee, notional in prepared:
                position_id = stable_id(path, pair_id, symbol, side)
                db.execute(
                    """INSERT OR IGNORE INTO positions(
                       position_id,pair_id,path,symbol,side,quantity,entry_price,
                       entry_ts,entry_fee,entry_notional
                       ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        position_id, pair_id, path, symbol, side, str(qty),
                        str(price), event_ts, str(fee), str(notional),
                    ),
                )
                cash -= fee
                event_id = stable_id(path, "PAIR_OPENED", pair_id, symbol)
                db.execute(
                    """INSERT OR IGNORE INTO events(
                       event_id,event_ts,path,event_type,symbol,side,quantity,
                       price,notional,fee,pnl,reference_id,details_json
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event_id, event_ts, path, "PAIR_OPENED", symbol, side,
                        str(qty), str(price), str(notional), str(fee), "0",
                        pair_id, _json(details or {}),
                    ),
                )
            db.execute(
                "UPDATE portfolios SET cash=? WHERE path=?", (str(cash), path)
            )


    def open_pairs_atomically(
        self, *, pair_id: str, event_ts: int,
        paths: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """Open both sizing paths in one transaction or open neither."""
        if set(paths) != set(PATHS):
            raise ValueError("both equal-exposure and inverse-volatility paths are required")
        prepared: dict[str, list[tuple[str, str, Decimal, Decimal, Decimal, Decimal]]] = {}
        for path, payload in paths.items():
            legs = payload.get("legs")
            if not isinstance(legs, Sequence) or len(legs) != 2:
                raise ValueError(f"{path} requires exactly two pair legs")
            sides: set[str] = set()
            symbols: set[str] = set()
            values = []
            for leg in legs:
                symbol = str(leg["symbol"])
                side = str(leg["side"])
                qty = _decimal(leg["quantity"])
                price = _decimal(leg["price"])
                fee = _decimal(leg["fee"])
                notional = qty * price
                if (
                    side not in ("long", "short") or qty <= 0
                    or price <= 0 or fee < 0 or symbol in symbols
                ):
                    raise ValueError(f"invalid {path} pair leg")
                symbols.add(symbol)
                sides.add(side)
                values.append((symbol, side, qty, price, fee, notional))
            if sides != {"long", "short"}:
                raise ValueError(f"{path} pair must contain one long and one short")
            prepared[path] = values

        with self.transaction() as db:
            for path in PATHS:
                open_count = db.execute(
                    "SELECT COUNT(*) AS n FROM positions WHERE path=? AND is_open=1",
                    (path,),
                ).fetchone()["n"]
                if open_count:
                    raise ValueError(f"{path} already has an open paper position")
                if db.execute(
                    "SELECT 1 FROM portfolios WHERE path=?", (path,)
                ).fetchone() is None:
                    raise KeyError(f"paper path {path} is not initialized")

            for path in PATHS:
                cash = Decimal(
                    db.execute(
                        "SELECT cash FROM portfolios WHERE path=?", (path,)
                    ).fetchone()["cash"]
                )
                for symbol, side, qty, price, fee, notional in prepared[path]:
                    position_id = stable_id(path, pair_id, symbol, side)
                    db.execute(
                        """INSERT INTO positions(
                           position_id,pair_id,path,symbol,side,quantity,entry_price,
                           entry_ts,entry_fee,entry_notional
                           ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (
                            position_id, pair_id, path, symbol, side, str(qty),
                            str(price), event_ts, str(fee), str(notional),
                        ),
                    )
                    cash -= fee
                    event_id = stable_id(path, "PAIR_OPENED", pair_id, symbol)
                    details = dict(paths[path].get("details") or {})
                    db.execute(
                        """INSERT INTO events(
                           event_id,event_ts,path,event_type,symbol,side,quantity,
                           price,notional,fee,pnl,reference_id,details_json
                           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            event_id, event_ts, path, "PAIR_OPENED", symbol, side,
                            str(qty), str(price), str(notional), str(fee), "0",
                            pair_id, _json(details),
                        ),
                    )
                db.execute(
                    "UPDATE portfolios SET cash=? WHERE path=?", (str(cash), path)
                )

    def close_pair(
        self, *, path: str, event_ts: int, exit_prices: Mapping[str, Any],
        exit_fees: Mapping[str, Any], reason: str, reference_id: str,
        execution_details: Mapping[str, Mapping[str, Any]] | None = None,
        clear_pending_exit: bool = False,
    ) -> None:
        """Close both legs atomically. Missing either leg price closes neither."""
        if path not in PATHS:
            raise ValueError("unknown paper portfolio path")
        with self.transaction() as db:
            rows = db.execute(
                "SELECT * FROM positions WHERE path=? AND is_open=1 ORDER BY symbol",
                (path,),
            ).fetchall()
            if len(rows) != 2:
                raise ValueError("paired close requires exactly two open legs")
            cash_row = db.execute(
                "SELECT cash FROM portfolios WHERE path=?", (path,)
            ).fetchone()
            cash = Decimal(cash_row["cash"])
            updates = []
            for row in rows:
                symbol = str(row["symbol"])
                if symbol not in exit_prices or symbol not in exit_fees:
                    raise ValueError(f"missing executable exit for {symbol}")
                price = _decimal(exit_prices[symbol])
                fee = _decimal(exit_fees[symbol])
                qty = Decimal(row["quantity"])
                entry = Decimal(row["entry_price"])
                if price <= 0 or fee < 0:
                    raise ValueError("exit prices must be positive and fees nonnegative")
                sign = Decimal(1) if row["side"] == "long" else Decimal(-1)
                closing_pnl = sign * (price - entry) * qty
                gross_pnl = Decimal(row["realized_pnl_to_date"]) + closing_pnl
                cash += closing_pnl - fee
                updates.append((row, price, fee, gross_pnl, closing_pnl))
            for row, price, fee, gross_pnl, closing_pnl in updates:
                symbol = str(row["symbol"])
                db.execute(
                    """UPDATE positions SET is_open=0,exit_price=?,exit_ts=?,
                       gross_realized_pnl=?,exit_fee=?,close_reason=? WHERE position_id=?""",
                    (
                        str(price), event_ts, str(gross_pnl), str(fee),
                        reason, row["position_id"],
                    ),
                )
                event_id = stable_id(
                    path, "PAIR_CLOSED", reference_id, row["symbol"]
                )
                db.execute(
                    """INSERT OR IGNORE INTO events(
                       event_id,event_ts,path,event_type,symbol,side,quantity,
                       price,notional,fee,pnl,reference_id,details_json
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event_id, event_ts, path, "PAIR_CLOSED", row["symbol"],
                        row["side"], row["quantity"], str(price),
                        str(Decimal(row["quantity"]) * price), str(fee),
                        str(closing_pnl), reference_id,
                        _json({
                            "reason": reason,
                            "pair_id": row["pair_id"],
                            "prior_rebalance_realized_pnl": row["realized_pnl_to_date"],
                            "total_gross_realized_pnl": str(gross_pnl),
                            "execution": dict(
                                (execution_details or {}).get(symbol, {})
                            ),
                        }),
                    ),
                )
            db.execute(
                "UPDATE portfolios SET cash=? WHERE path=?", (str(cash), path)
            )
            if clear_pending_exit:
                db.execute(
                    "DELETE FROM metadata WHERE key=?", (f"pending_exit:{path}",)
                )


    def record_funding_rate(
        self, *, symbol: str, funding_ts: int, rate: Any,
        raw: Mapping[str, Any], retrieved_ts: int,
    ) -> None:
        rate_d = _decimal(rate)
        if not symbol.strip() or funding_ts <= 0 or retrieved_ts <= 0:
            raise ValueError("funding symbol and timestamps are required")
        self.connection.execute(
            """INSERT INTO funding(symbol,funding_ts,rate,raw_json,retrieved_ts)
               VALUES(?,?,?,?,?)
               ON CONFLICT(symbol,funding_ts) DO UPDATE SET
                 rate=excluded.rate,raw_json=excluded.raw_json,
                 retrieved_ts=excluded.retrieved_ts""",
            (symbol, funding_ts, str(rate_d), _json(raw), retrieved_ts),
        )

    def funding_records(
        self, symbol: str, *, start_ts: int = 0, end_ts: int | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM funding WHERE symbol=? AND funding_ts>?"
        params: list[Any] = [symbol, start_ts]
        if end_ts is not None:
            sql += " AND funding_ts<=?"
            params.append(end_ts)
        sql += " ORDER BY funding_ts"
        return [
            dict(row)
            for row in self.connection.execute(sql, params).fetchall()
        ]

    def funding_already_applied(
        self, *, path: str, position_id: str, funding_ts: int
    ) -> bool:
        row = self.connection.execute(
            """SELECT 1 FROM funding_applied
               WHERE path=? AND position_id=? AND funding_ts=?""",
            (path, position_id, funding_ts),
        ).fetchone()
        return row is not None

    def append_shared_event(
        self, *, event_ts: int, event_type: str, reference_id: str,
        symbol: str | None = None, details: Mapping[str, Any] | None = None,
    ) -> str:
        event_id = self.append_event(
            event_ts=event_ts, path="shared", event_type=event_type,
            reference_id=reference_id, symbol=symbol, details=details,
        )
        self.connection.commit()
        return event_id


    def rebalance_pair(
        self, *, path: str, event_ts: int,
        adjustments: Mapping[str, Mapping[str, Any]], reference_id: str,
    ) -> None:
        """Resize both legs atomically while retaining the original pair identity."""
        if path not in PATHS:
            raise ValueError("unknown paper portfolio path")
        with self.transaction() as db:
            rows = db.execute(
                "SELECT * FROM positions WHERE path=? AND is_open=1 ORDER BY symbol",
                (path,),
            ).fetchall()
            if len(rows) != 2:
                raise ValueError("rebalancing requires exactly two open legs")
            if set(adjustments) != {str(row["symbol"]) for row in rows}:
                raise ValueError("rebalancing requires adjustments for both pair legs")
            cash = Decimal(
                db.execute(
                    "SELECT cash FROM portfolios WHERE path=?", (path,)
                ).fetchone()["cash"]
            )
            for row in rows:
                symbol = str(row["symbol"])
                adjustment = adjustments[symbol]
                old_quantity = Decimal(row["quantity"])
                old_entry = Decimal(row["entry_price"])
                new_quantity = _decimal(adjustment["new_quantity"])
                fee = _decimal(adjustment.get("fee", "0"))
                if new_quantity <= 0 or fee < 0:
                    raise ValueError("rebalanced quantity must remain positive and fee nonnegative")
                delta = new_quantity - old_quantity
                if delta == 0:
                    if fee != 0:
                        raise ValueError("fee cannot be charged without an executed resize")
                    continue
                fill_price = _decimal(adjustment["fill_price"])
                if fill_price <= 0:
                    raise ValueError("rebalance fill price must be positive")
                sign = Decimal(1) if row["side"] == "long" else Decimal(-1)
                realized = Decimal(0)
                new_entry = old_entry
                if delta < 0:
                    reduced_quantity = -delta
                    realized = sign * (fill_price - old_entry) * reduced_quantity
                else:
                    added_quantity = delta
                    new_entry = (
                        old_quantity * old_entry + added_quantity * fill_price
                    ) / new_quantity
                cash += realized - fee
                realized_total = Decimal(row["realized_pnl_to_date"]) + realized
                fee_total = Decimal(row["rebalancing_fee"]) + fee
                db.execute(
                    """UPDATE positions SET quantity=?,entry_price=?,
                       realized_pnl_to_date=?,rebalancing_fee=?
                       WHERE position_id=?""",
                    (
                        str(new_quantity), str(new_entry), str(realized_total),
                        str(fee_total), row["position_id"],
                    ),
                )
                event_id = stable_id(
                    path, "POSITION_REBALANCED", reference_id, symbol
                )
                db.execute(
                    """INSERT INTO events(
                       event_id,event_ts,path,event_type,symbol,side,quantity,
                       price,notional,fee,pnl,reference_id,details_json
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event_id, event_ts, path, "POSITION_REBALANCED",
                        symbol, row["side"], str(abs(delta)), str(fill_price),
                        str(abs(delta) * fill_price), str(fee), str(realized),
                        reference_id,
                        _json({
                            "pair_id": row["pair_id"],
                            "old_quantity": str(old_quantity),
                            "new_quantity": str(new_quantity),
                            "old_entry_price": str(old_entry),
                            "new_entry_price": str(new_entry),
                            "realized_pnl_to_date": str(realized_total),
                            "rebalancing_fee_to_date": str(fee_total),
                            "execution": dict(adjustment.get("execution") or {}),
                        }),
                    ),
                )
            db.execute(
                "UPDATE portfolios SET cash=? WHERE path=?", (str(cash), path)
            )


    def apply_funding(
        self, *, path: str, position_id: str, event_ts: int,
        rate: Any, mark_price: Any, mark_timestamp_ms: int,
    ) -> Decimal:
        """Apply one observed settlement once, including a delayed closed-trade mark."""
        row = self.connection.execute(
            "SELECT * FROM positions WHERE position_id=? AND path=?",
            (position_id, path),
        ).fetchone()
        if row is None:
            return Decimal(0)
        if mark_timestamp_ms != event_ts:
            raise ValueError("funding mark timestamp must equal the settlement timestamp")
        if event_ts <= int(row["entry_ts"]):
            return Decimal(0)
        if row["exit_ts"] is not None and event_ts > int(row["exit_ts"]):
            return Decimal(0)
        qty = self.position_quantity_at(
            position_id=position_id, timestamp_ms=event_ts
        )
        if qty is None:
            raise ValueError(
                "position quantity at funding settlement cannot be reconstructed"
            )
        rate_d = _decimal(rate)
        mark = _decimal(mark_price)
        notional = abs(qty * mark)
        amount = funding_cashflow_usdt(
            direction=row["side"], position_notional_usdt=notional,
            settled_funding_rate=rate_d,
        )
        with self.transaction() as db:
            cur = db.execute(
                """INSERT OR IGNORE INTO funding_applied(
                   path,position_id,funding_ts,amount,mark_price,mark_timestamp_ms
                   ) VALUES(?,?,?,?,?,?)""",
                (
                    path, position_id, event_ts, str(amount), str(mark),
                    mark_timestamp_ms,
                ),
            )
            if cur.rowcount == 0:
                return Decimal(0)
            prior = Decimal(row["funding_pnl"])
            db.execute(
                "UPDATE positions SET funding_pnl=? WHERE position_id=?",
                (str(prior + amount), position_id),
            )
            cash_row = db.execute(
                "SELECT cash FROM portfolios WHERE path=?", (path,)
            ).fetchone()
            db.execute(
                "UPDATE portfolios SET cash=? WHERE path=?",
                (str(Decimal(cash_row["cash"]) + amount), path),
            )
            event_id = stable_id(path, "FUNDING_SETTLED", position_id, event_ts)
            db.execute(
                """INSERT OR IGNORE INTO events(
                   event_id,event_ts,path,event_type,symbol,side,quantity,
                   price,notional,fee,pnl,reference_id,details_json
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    event_id, event_ts, path, "FUNDING_SETTLED", row["symbol"],
                    row["side"], str(qty), str(mark), str(notional),
                    "0", str(amount), f"{position_id}:{event_ts}",
                    _json({
                        "rate": str(rate_d),
                        "mark_timestamp_ms": mark_timestamp_ms,
                        "position_quantity_at_settlement": str(qty),
                        "position_was_closed_when_applied": not bool(row["is_open"]),
                    }),
                ),
            )
        return amount

    def record_equity(
        self, *, path: str, snapshot_ts: int,
        exit_marks: Mapping[str, Any], quality: str = "COMPLETE",
    ) -> dict[str, Any]:
        positions = self.open_positions(path)
        cash = self.cash(path)
        unrealized = Decimal(0)
        long_exposure = Decimal(0)
        short_exposure = Decimal(0)
        missing: list[str] = []
        for position in positions:
            symbol = str(position["symbol"])
            if symbol not in exit_marks or exit_marks[symbol] is None:
                missing.append(symbol)
                continue
            price = _decimal(exit_marks[symbol])
            if price <= 0:
                missing.append(symbol)
                continue
            quantity = Decimal(position["quantity"])
            entry = Decimal(position["entry_price"])
            side = str(position["side"])
            sign = Decimal(1) if side == "long" else Decimal(-1)
            unrealized += sign * (price - entry) * quantity
            exposure = abs(price * quantity)
            if side == "long":
                long_exposure += exposure
            else:
                short_exposure += exposure
        complete = not missing
        equity = cash + unrealized if complete else None
        actual_quality = quality if complete else "INCOMPLETE_MISSING_EXECUTABLE_MARK"
        self.connection.execute(
            """INSERT INTO equity_curve(
               path,snapshot_ts,cash,unrealized_pnl,equity,long_exposure,
               short_exposure,net_exposure,valuation_quality
               ) VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path,snapshot_ts) DO UPDATE SET
                 cash=excluded.cash,unrealized_pnl=excluded.unrealized_pnl,
                 equity=excluded.equity,long_exposure=excluded.long_exposure,
                 short_exposure=excluded.short_exposure,net_exposure=excluded.net_exposure,
                 valuation_quality=excluded.valuation_quality""",
            (
                path, snapshot_ts, str(cash),
                str(unrealized) if complete else None,
                str(equity) if equity is not None else None,
                str(long_exposure), str(short_exposure),
                str(long_exposure - short_exposure), actual_quality,
            ),
        )
        self.connection.commit()
        return {
            "cash": cash, "unrealized_pnl": unrealized if complete else None,
            "equity": equity, "long_exposure": long_exposure,
            "short_exposure": short_exposure, "net_exposure": long_exposure-short_exposure,
            "quality": actual_quality, "missing_marks": missing,
        }

    def event_rows(self) -> list[dict[str, Any]]:
        return [
            dict(row) for row in self.connection.execute(
                "SELECT * FROM events ORDER BY event_ts,event_id"
            ).fetchall()
        ]

    def equity_rows(self, path: str | None = None) -> list[dict[str, Any]]:
        if path:
            rows = self.connection.execute(
                "SELECT * FROM equity_curve WHERE path=? ORDER BY snapshot_ts", (path,)
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM equity_curve ORDER BY snapshot_ts,path"
            ).fetchall()
        return [dict(row) for row in rows]

    def candidate_counts(self) -> dict[str, int]:
        rows = self.connection.execute(
            "SELECT status,COUNT(*) n FROM candidates GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def page_counts(self) -> dict[str, int]:
        rows = self.connection.execute(
            "SELECT status,COUNT(*) n FROM history_pages GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}


    def request_pair_exit(
        self, *, path: str, event_ts: int, reason: str, details: Mapping[str, Any] | None = None
    ) -> str | None:
        """Persist a paired exit intent; it remains pending until both legs can close."""
        if path not in PATHS or not reason.strip():
            raise ValueError("known path and non-empty exit reason are required")
        positions = self.open_positions(path)
        if not positions:
            return None
        if len(positions) != 2:
            raise RuntimeError("paper account invariant violated: open pair is not two legs")
        key = f"pending_exit:{path}"
        existing = self.get_meta(key)
        if existing:
            return json.loads(existing)["reference_id"]
        pair_ids = {str(row["pair_id"]) for row in positions}
        if len(pair_ids) != 1:
            raise RuntimeError("paper account contains more than one open pair")
        pair_id = next(iter(pair_ids))
        reference_id = stable_id(path, "EXIT_REQUEST", pair_id, reason)
        payload = {
            "reference_id": reference_id,
            "pair_id": pair_id,
            "reason": reason,
            "requested_ts": event_ts,
            "details": dict(details or {}),
        }
        with self.transaction() as db:
            db.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?)",
                (key, _json(payload)),
            )
            for position in positions:
                event_id = stable_id(
                    path, "EXIT_REQUESTED", reference_id, position["symbol"]
                )
                db.execute(
                    """INSERT OR IGNORE INTO events(
                       event_id,event_ts,path,event_type,symbol,side,quantity,
                       price,notional,fee,pnl,reference_id,details_json
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event_id, event_ts, path, "EXIT_REQUESTED",
                        position["symbol"], position["side"], position["quantity"],
                        None, None, "0", "0", reference_id,
                        _json({"reason": reason, **dict(details or {})}),
                    ),
                )
        return reference_id

    def pending_exit(self, path: str) -> dict[str, Any] | None:
        if path not in PATHS:
            raise ValueError("unknown paper portfolio path")
        raw = self.get_meta(f"pending_exit:{path}")
        return json.loads(raw) if raw else None

    def record_exit_blocked(self, *, path: str, event_ts: int,
                            reference_id: str, reason: str,
                            details: Mapping[str, Any] | None = None) -> None:
        if path not in PATHS:
            raise ValueError("unknown paper portfolio path")
        with self.transaction() as db:
            for position in self.open_positions(path):
                event_id = stable_id(
                    path, "EXIT_BLOCKED", reference_id, position["symbol"], reason
                )
                db.execute(
                    """INSERT OR IGNORE INTO events(
                       event_id,event_ts,path,event_type,symbol,side,quantity,
                       price,notional,fee,pnl,reference_id,details_json
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event_id, event_ts, path, "EXIT_BLOCKED",
                        position["symbol"], position["side"], position["quantity"],
                        None, None, "0", "0", reference_id,
                        _json({"reason": reason, **dict(details or {})}),
                    ),
                )

    def complete_pair_exit(
        self, *, path: str, event_ts: int, exit_prices: Mapping[str, Any],
        exit_fees: Mapping[str, Any], reason: str, reference_id: str,
        execution_details: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        """Atomically close both legs and clear the pending exit marker."""
        self.close_pair(
            path=path, event_ts=event_ts, exit_prices=exit_prices,
            exit_fees=exit_fees, reason=reason, reference_id=reference_id,
            execution_details=execution_details,
            clear_pending_exit=True,
        )
