# Bitget Relative Trend Continuation — Live Paper Simulation

A deterministic, public-data-only live paper simulator for relative trend continuation across Bitget USDT-margined perpetual futures. It is intended to operate like a conventional scheduled paper account with persistent state, explicit entry/exit events, and human-readable performance reports.

**This is not a continuous agentic research factory.** The scheduled process runs one fixed strategy cycle. It does not write code, generate new hypotheses, tune parameters, or change its own rules.

No Bitget credentials, private account endpoints, live orders, testnet orders, transfers, or user account actions are used.

## Frozen strategy v0.1

The exact parameters and event timing are in [docs/STRATEGY_SPEC.md](docs/STRATEGY_SPEC.md). Core rules:

1. Inventory all Bitget futures categories; the initial portfolio trades every active, normal-status, USDT-FUTURES perpetual with USDT quote and margin support. There is no top-N or 256-contract cap. New listings remain visible immediately but are not signal-ready before their warm-up is complete.
2. Determine daily direction from nine completed-UTC-daily Donchian models with lookbacks 5, 10, 20, 30, 60, 90, 150, 250 and 360 sessions. At least five votes are required for a directional regime.
3. On completed 1H candles, identify a countertrend return z-score crossing beyond -1 for a long candidate or +1 for a short candidate, using exactly the preceding 2,160 completed hourly returns. Confirm resumption within the next four completed hourly candles.
4. Keep independent long and short candidate queues. Pair asynchronous candidates only when their event timestamps are no more than four hours apart. Apply deterministic tie-breaks and candidate expiry.
5. Run two parallel portfolios with the same pair and signal timestamps: (a) equal-dollar exposure, initially 50 USDT long and 50 USDT short from 100 USDT NAV; (b) inverse-volatility sizing, scaled to match the equal-exposure pair's forecast variance, subject to a 2x gross cap. Report any cap shortfall.
6. Use contract metadata, taker fees, quantity increments, minimums, market-order limits, and executable order-book walking. Both legs must be fully fillable. No mid-price fills or assumed zero costs.
7. Apply only observed settled funding with an exact settlement-time mark. Current/next funding is not treated as realized cash flow.
8. Exit both legs if either held asset loses its corresponding five-of-nine daily trend majority. Persist an explicit paired exit request, retry until both legs can be exited from fresh executable books, and never close only one leg.
9. Do not use a fixed take-profit or maximum holding period. Rebalance only on a new completed UTC daily candle when either leg's notional drifts by at least 20% from target.

The Donchian source paper is long-only and spot-based. A symmetric short side, hourly pullback entry, asynchronous pairing and paired-perpetual portfolio are research adaptations—not a direct replication of the paper's results.

## Operating model

- A single GitHub Actions workflow runs one serialized paper cycle on a five-minute best-effort UTC cadence, with manual dispatch also enabled in GitHub.
- Each cycle refreshes the full contract catalogue and tickers; incrementally warms candle history; processes only newly completed 1H/1Dutc candles; evaluates candidate queues; processes funding, exits, rebalances and entries; marks positions; and exports reports.
- SQLite is the canonical account, state, candidate and event ledger. The database is restored from and persisted to the `paper-state` branch. Reports and source remain on `main`.
- A non-overlapping workflow concurrency group prevents simultaneous state writers. Every event has a stable idempotency key.
- GitHub-hosted cron is best effort, not a real-time execution guarantee. Reports carry observed timestamps, data age and workflow-run identifiers.
- CI runs lint and deterministic tests before every paper cycle. A failed cycle reports failure after persisting any valid state and diagnostics.

## Paper-state and reporting

The two paper accounts each start with 100 USDT, independently. The simulation publishes:

- `reports/STATUS.md` — live state, open positions, pending exits, recent exit events, closed trade history and both portfolio curves in one status file.
- `reports/event_ledger.csv` — append-only event history.
- `reports/trade_history.csv` — entries, exits, fees, funding and realized net P&L.
- `reports/equity_curve.csv`, `equity_curve.svg` and `drawdown_curve.svg`.
- `reports/market_universe.csv` and `reports/candidate_queue.csv`.

An unavailable or stale mark remains unavailable; the simulator does not forward-fill it. Order-book freshness is measured from the local response-receive timestamp, with a 10-second maximum age and a 5-second bounded allowance for exchange-clock lead. A blocked exit remains a visible pending pair and is retried in later cycles.

## Execution-unit convention

The adapter uses Bitget's V3 `/api/v3/market/orderbook` endpoint. That schema labels each book level's second field as `quantity` but does not itself spell out the unit. For USDT-FUTURES, the adapter maps it to base-coin quantity using Bitget's documented base-coin unit for futures order quantity and non-COIN futures public-fill size. This is a cross-endpoint consistency inference, not a literal order-book schema declaration; it is recorded as such in code and preflight output. Do not generalize this mapping to COIN-FUTURES.

## Development and operation

Python 3.12:

```bash
python -m pip install -e ".[dev]"
ruff check .
pytest
python scripts/bitget_preflight.py --output reports/preflight/bitget-latest.json
python scripts/paper_cycle.py
```

The paper cycle is deterministic for the same ordered market-data observations and stored state. The live public data stream naturally changes from cycle to cycle. Replaying a duplicate candle, event or funding settlement must not duplicate a trade or cash flow.

See [STATUS.md](STATUS.md), [docs/OPERATIONS_CHECKLIST.md](docs/OPERATIONS_CHECKLIST.md), [docs/BITGET_API.md](docs/BITGET_API.md) and [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md).
