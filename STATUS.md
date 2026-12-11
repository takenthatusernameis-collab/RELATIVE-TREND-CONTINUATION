# Repository status — Bitget live paper simulation

**Report date:** 2026-12-11  
**Repository:** takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION  
**Venue:** Bitget public API  
**Strategy:** v0.1 (frozen)  
**Execution mode:** deterministic public-data-only paper simulation  
**Real/testnet order placement:** prohibited

## Operating state

- [x] Five-minute best-effort scheduled paper workflow is enabled on `main`.
- [x] One serialized state writer is configured; overlapping paper workflows are not allowed.
- [x] SQLite account, position, candidate, funding, event and equity state is implemented.
- [x] A compressed SQLite account snapshot is persisted to the `paper-state` branch.
- [x] Per-cycle status, event/trade ledgers, equity and drawdown reports are published to `main`.
- [x] First successful end-to-end live paper cycle verified: [run 48841125551](https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/runs/48841125551).
- [x] Both independent 100 USDT paper accounts initialized and persisted; no paper entries were opened during the initial warm-up cycle.
- [ ] Verify raw-content restoration of the persisted SQLite snapshot on the next cycle, then confirm successive cycles resume rather than reinitialize.

**No paper trades or realized strategy results are claimed yet.** The first successful cycle reconciled all 926 eligible USDT perpetuals and collected 51,985 candles across its first 20-symbol history batch. It reported 10 `SIGNAL_READY`, 10 `HISTORY_PARTIAL`, and 906 `HISTORY_PENDING` symbols. Thirteen history requests/pages reported errors; those must remain visible and be retried, not interpreted as usable history.

## Strategy and lifecycle implemented

- [x] Complete current Bitget contract inventory across USDT-FUTURES, COIN-FUTURES and USDC-FUTURES, with the initial trading portfolio restricted to all eligible USDT-FUTURES perpetuals and no arbitrary symbol cap.
- [x] Incremental, resumable history collector with 361 completed 1Dutc candles and 2,163 completed 1H candles required for signal readiness.
- [x] Nine completed-daily Donchian trend models and causal replay.
- [x] Hourly 2,160-return z-score pullback event, threshold crossing, four-hour confirmation and deterministic asynchronous pair selection.
- [x] Two parallel 100 USDT paths: equal-dollar primary and inverse-volatility risk-matched alternative capped at 2x gross.
- [x] Atomic pair entry across both paths; each pair requires both legs, valid sizes, metadata, fresh book snapshots and full executable depth.
- [x] Explicit exit lifecycle: `EXIT_REQUESTED`, `EXIT_RETRY`, `EXIT_BLOCKED`, and `PAIR_CLOSED`. Either held leg losing the corresponding five-of-nine trend majority requests closure of both legs.
- [x] A blocked exit keeps both legs open and pending; subsequent cycles retry. The engine does not intentionally create a single-leg close.
- [x] Conditional daily rebalance after a new completed daily candle when either leg's notional drift is at least 20%.
- [x] Actual observed funding settlements only, deduplicated and applied only when an exact settlement-time mark is available.
- [x] Executable-side ticker mark-to-market with freshness limits and missing-mark visibility; no forward-filling.
- [x] Human-readable STATUS, event ledger, trade history, equity CSV/SVG and drawdown SVG.
- [x] No code generation, automatic hypothesis creation, self-modification or strategy-parameter tuning in the scheduled process.

## Bitget universe preflight

Last recorded public preflight: [GitHub Actions run 48826110938](https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/runs/48826110938).

- Total catalogue rows: 976 (926 USDT-FUTURES, 50 USDC-FUTURES, 0 COIN-FUTURES).
- Eligible USDT-FUTURES perpetuals: 926.
- Ticker reconciliation: 926/926, with zero missing and zero unexpected tickers.
- Preflight sampled order-book, candle and funding schemas at low/median/high turnover points; it was not a full historical-data warm-up.

The five-minute runner maintains the full universe in SQLite and warms 20 history symbols per cycle by default, while rotating through 100 signal-ready symbols per cycle. New or partially warmed symbols stay visible with explicit readiness status. Do not confuse inventory count with history-ready or signal-ready count.

## Exchange data and execution conventions

- [x] The adapter uses Bitget V3 `/api/v3/market/orderbook`, with up to 1,000 levels.
- [x] For USDT-FUTURES, depth sizes are mapped to base coin using Bitget's documented base-coin futures order-quantity and public-fill-size conventions.
- [x] The order-book parser records both Bitget's exchange timestamp and the local response-receive timestamp.
- [x] Pair execution validates both books against local receive time, with a 10-second maximum age and 5-second maximum future clock lead; cross-leg exchange timestamp skew remains capped at 5 seconds.
- [ ] The order-book response itself says only `quantity`, not the unit. The base-coin mapping remains a disclosed cross-endpoint inference—not a direct field-level statement. Monitor live public samples and block any candidate whose actual pair books fail schema/freshness/depth checks.
- [ ] The next paper cycle must verify that normal live V3 depth samples pass the receive-time freshness check; the first cycle's initial diagnostic sample used the cycle-start time and incorrectly flagged books fetched later as future-dated. The code and tests now use local receive time.

Official reference pages: [Bitget Market Data / Order Book and Public Fills](https://www.bitget.com/docs/catalog/market/market-data) and [Bitget Order Management](https://www.bitget.com/docs/catalog/trading/order-management).

Other constraints:
- Bitget's documented historical candle endpoint is limited to 200 rows per request and 90-day request windows; the collector paginates and stores explicit coverage state.
- Bitget historical settled funding is limited to the latest 90 days. Longer realized-funding history must be captured prospectively.
- Historical OHLCV does not reconstruct historical executable order-book fills or slippage.
- A successful preflight or workflow heartbeat does not establish profitability.

## Validation

- Last completed pre-change CI: [run 48841125394](https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/runs/48841125394), Ruff clean and 67 tests passed.
- New tests now cover local receive timestamps, bounded exchange clock lead, rejection beyond tolerance and order-book health reporting. The latest source change must pass CI before it is treated as validated.
- The paired-exit integration tests cover (i) both trend-loss exit requests, (ii) atomic both-leg closes on fresh books, and (iii) insufficient depth leaving both legs open and pending.
- The SQLite fix commits standalone ledger writes before later atomic transactions, while retaining caller-managed transactions for atomic multi-row operations.

Latest validation workflow: [Tests](https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/workflows/tests.yml).  
Paper workflow: [Bitget Relative Trend Continuation Paper Simulation](https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/workflows/paper-simulation.yml).

## Current operational priorities

1. Confirm the latest receive-time/clock-skew changes pass lint and tests.
2. Confirm the next scheduled cycle restores the raw compressed SQLite file and resumes from the existing 20-symbol history checkpoint instead of reinitializing.
3. Confirm low-, median- and high-turnover book samples pass freshness/schema checks using their local receive timestamps.
4. Continue incremental full-universe warm-up until all eligible instruments are either `SIGNAL_READY` or explicitly excluded with reason; don't trade warm-up-only data retroactively.
5. Confirm that entry and exit events remain paired across both portfolio paths and that the combined status file always includes trade history and both equity/drawdown curves.

**No performance claim is made.** No trade, return, Sharpe, Sortino or drawdown result should be reported until supported by observed paper ledger data.
