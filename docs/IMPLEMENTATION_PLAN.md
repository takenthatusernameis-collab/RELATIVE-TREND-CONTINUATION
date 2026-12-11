# Implementation plan and acceptance criteria

This plan is the execution contract for the Bitget Relative Trend Continuation repository. Work is divided into independently testable stages. A paper position must not be opened merely because the repository or API preflight succeeds.

## Stage 0 — strategy and repository boundary

**Completed**
- Dedicated Bitget repository: RELATIVE-TREND-CONTINUATION.
- Frozen v0.1 strategy hypothesis and all parameters.
- Separation between published long-only spot reference and new short/pullback/paired-perpetual adaptations.
- Bitget public API endpoints and history limitations documented.
- Explicit exclusions for COIN-FUTURES, USDC-FUTURES, delivery contracts and non-normal instruments.
- State-of-art notes and controls documented.

Acceptance: documentation agrees across README, STRATEGY_SPEC, BITGET_API and STATUS; the existing MEXC-only and Bitget–MEXC convergence repos are unchanged.

## Stage 1 — pure strategy core

Build and unit-test:
- typed candle, model-state, candidate, book and fill records;
- nine stateful daily Donchian models using closes and chronological state;
- 90-day hourly return z-score using only the preceding 2,160 completed returns;
- pullback threshold crossing and four-hour confirmation state machine;
- deterministic candidate expiry and asynchronous pair ranking;
- pair-level exit condition and 20% daily exposure-drift test;
- equal-dollar and covariance-risk-matched inverse-vol sizing;
- book-walk fill and taker-fee calculations;
- signed funding cash-flow calculations.

Acceptance:
- no lookahead in any signal;
- repeated processing of the same candle is idempotent;
- candle gaps, duplicates, invalid OHLC, nonpositive prices and zero volatility fail closed;
- expiry and pair-time boundaries have exact unit tests;
- order-book walking never exceeds visible quantity;
- partial fill on either leg means no pair entry;
- risk-match test verifies target variance when uncapped and explicitly reports cap shortfall when capped.

## Stage 2 — Bitget public-data preflight

Implement the public-only Bitget adapter and a manual preflight workflow.

Preflight requirements:
1. Fetch all three product catalogues independently.
2. Preserve every row and classify perpetual/delivery, status, settlement and reason.
3. Fetch all tickers for the selected USDT-FUTURES category and reconcile symbols.
4. Sample contract metadata, OHLCV, merge-depth and current/history funding for several normal USDT perpetuals; prefer a deterministic sample spanning high/medium/low quote turnover.
5. Verify the base-quantity unit, sizeMultiplier, minTradeNum, minTradeUSDT and maxMarketOrderQty conventions before any fill simulation.
6. Verify candle sorting, timestamp units, UTC daily boundaries, endTime rounding and 200-row pagination.
7. Measure request latency, rate-limit response, freshness and schema coverage.
8. Write a preflight JSON report with complete counts and unresolved issues.

Acceptance: every discovered contract is represented; no category count is a hand-picked sample; any failed or ambiguous quantity/fee/funding schema keeps paper entries disabled.

## Stage 3 — point-in-time history and persistent data

Create provider-isolated market-data storage:
- per-symbol daily UTC candles from the earliest official history available;
- at least 2,162 completed hourly candles where available for the hourly z-score warm-up;
- contract catalogue snapshots and listing/status lifecycle;
- current ticker snapshots used by each decision;
- candidate event history and candidate rejection reasons;
- settled funding records, deduplicated by symbol and settlement timestamp;
- source manifests with request window, response count, timestamp coverage, content hash and collection time.

No arbitrary symbol cap. If full-universe backfill is too long for one workflow, process deterministic batches and preserve per-symbol cursors; never mark an uncompleted symbol warm. Never infer delisted-asset history from today's active list.

Acceptance: all symbols have explicit statuses such as INVENTORIED, HISTORY_PENDING, HISTORY_READY, SIGNAL_READY, EXECUTION_READY or EXCLUDED_WITH_REASON. Missing pages or time gaps remain visible.

## Stage 4 — paper portfolio engine

Implement:
- 100 USDT equal-exposure portfolio and independent 100 USDT inverse-volatility alternative;
- one active pair per path, same symbols and signal timestamps;
- pair entry only after both full book walks pass and notionals match within tolerance;
- daily trend exit closing both legs together;
- conditional daily 20% notional drift rebalance;
- conservative mark-to-market with no forward-filled marks;
- actual settled funding records and actual contract taker fee rates;
- event-sourced, append-only trade/position/funding/equity journal with atomic state checkpointing;
- crash recovery and exactly-once event application.

Acceptance: deterministic replay from the event log reproduces portfolio NAV and open positions exactly; duplicate workflow run IDs cannot duplicate fills, trades or funding.

## Stage 5 — operating workflow

Intended architecture after Stages 1–4 pass:
- one serialized five-minute foreground runner, plus manual dispatch;
- hourly signal update only when a new completed hourly candle is observed;
- daily trend/risk/rebalance update only when a new completed UTC daily candle is observed;
- public Bitget API only;
- persistent state stored on a dedicated paper-state branch;
- compact reports, equity SVG/CSV and STATUS published to main;
- full raw request and per-run evidence retained as bounded workflow artifacts;
- CI runs lint and all deterministic tests on every push.

The workflow must not overlap state writes. A failed data capture may update diagnostics, but cannot create or modify a position using stale/incomplete data.

Acceptance: scheduled run is repeatable and idempotent; a run reports its run ID, source SHA, data freshness, state checkpoint and outcome. GitHub-hosted cron delay is never represented as exchange-time precision.

## Stage 6 — controlled evaluation

Run the frozen primary hypothesis and controls:
1. Published-methodology reference benchmark: nine equal-weighted long-only Donchian sleeves, 25% annualized volatility target, 2x cap, no hourly pullback and no short leg.
2. Daily trend-only pair without hourly pullback gating, using this repository's 5-of-9 directional-vote adaptation.
3. Full trend-pullback model.
4. Synchronized-only candidate pairs.
5. No confirmation-candle control.
6. 24h, 48h and 96h forced-hold exit comparisons.

Report:
- net total return, CAGR with 365-day crypto annualisation, Sharpe, Sortino, max drawdown and recovery time;
- per-trade distribution, win rate, profit factor, number of pairs and holding-time distribution;
- gross price P&L, taker fees, funding, book-walk cost, rebalance cost and net P&L separately;
- equal-exposure vs inverse-vol results and whether risk match was capped;
- exposure by direction, gross/net notional, BTC beta, broad-market beta and pair correlation;
- turnover, candidate arrivals, candidate expiries, pair latency and unpaired signal counts;
- universe and historical coverage, delisted/missing assets and survivorship limitations.

Acceptance: no profitability claim from an empty or tiny sample. No parameters are tuned on the final holdout. Incomplete historical funding and historical depth limitations are displayed next to results.

## Current next implementation task

Stage 1 code and tests pass. The initial Stage 2 API preflight confirms all three catalogue/ticker/depth/candle/funding response schemas for its sampled instruments, but it does not resolve the Bitget merge-depth quantity unit; pair fills must remain disabled. Proceed with Stage 3: paginated history ingestion and per-symbol source manifests for the full 926-contract USDT perpetual universe, with no arbitrary top-N cap and no false warm-up status. In parallel, resolve the depth quantity convention with a documented, reviewed adapter fixture. Only after full data readiness and verified execution units should the project implement the durable paper ledger and portfolio engine. Do not activate a scheduled paper portfolio until Stages 1–4 have passed their acceptance criteria.
