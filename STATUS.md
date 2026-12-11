# Repository status

**Report date:** 2026-12-11  
**Repository:** takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION  
**Venue:** Bitget public API  
**Strategy version:** v0.1 — specification frozen  
**Paper account:** Not initialized  
**Paper positions:** None  
**Scheduled paper runner:** Not activated  
**Live orders/private API:** Prohibited

## Verified results

### Automated code validation

- [x] Python 3.12 package builds and installs in GitHub Actions.
- [x] Ruff lint passes.
- [x] 40 deterministic tests pass (including causal stop timing, flat-channel and fail-closed data checks).
- [x] Tests run: https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/runs/48826110967

### Bitget public API preflight

- [x] Read-only preflight completed without endpoint/schema errors.
- [x] Full Bitget product inventory returned 976 rows: 926 USDT-FUTURES, 50 USDC-FUTURES, 0 COIN-FUTURES.
- [x] All 926 currently eligible USDT-FUTURES perpetuals reconciled to the USDT tickers endpoint; zero missing tickers and zero unexpected tickers.
- [x] Diagnostic samples at low, median and high reported turnover returned ordered, non-crossed merge-depth books, 1H and 1Dutc candles, current funding and historical funding response schemas.
- [x] Contract execution metadata required by the first adapter pass was present for all three diagnostic sample contracts.
- [x] Full JSON inventory and sample evidence uploaded as a GitHub Actions artifact: https://github.com/takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION/actions/runs/48826110938
- [x] Refreshed preflight confirms zero malformed catalogue/ticker/funding rows; depth quantity units remain explicitly unverified and execution remains BLOCKED.

### Important preflight limitations

- [ ] **Depth quantity units remain unverified.** Bitget's merge-depth response describes each level as [price, quantity] but does not explicitly identify the unit in the schema reviewed. The adapter marks book quantity units as unverified; pair-entry simulation rejects such books. No fill can be recorded until the merge-depth quantity convention is reconciled against Bitget's instrument/order specifications with a reviewed test.
- [ ] The preflight was a schema/sample check, not a full historical backfill. The sample request returned up to 200 hourly candles and 90 daily candles per symbol. That does not satisfy the 2,160-return hourly baseline or 360-day trend warm-up.
- [ ] Only the latest 90 days of official historical funding are available from the documented Bitget endpoint. The longer series must be collected prospectively.
- [ ] Historical OHLCV cannot reconstruct historical executable order-book fills or slippage.
- [ ] The preflight does not create simulated positions or test profitability.

## Implemented

- [x] Dedicated repository; existing MEXC-only research and separate Bitget–MEXC convergence repos were not modified.
- [x] Frozen deterministic strategy specification and research controls.
- [x] Nine-horizon close-based Donchian trend ensemble with symmetric short-side adaptation.
- [x] Hourly standardized pullback threshold crossing and confirmation logic.
- [x] Asynchronous candidate queues/pair ranking and expiry primitives.
- [x] Decimal-based book-walk fills, taker-fee calculations and both-leg entry guard.
- [x] Funding cash-flow primitive, 20% exposure-drift test and inverse-volatility risk matching.
- [x] Public-read-only Bitget contract, ticker, candles, depth and funding adapter.
- [x] Complete catalogue classification with exclusion reasons and no arbitrary top-N cap.
- [x] Manual, read-only API preflight workflow and automated lint/unit-test workflow.

## Not yet implemented

- [ ] Paginated full-history collection for all 926 eligible USDT perpetuals, including explicit per-symbol warm-up and gap status.
- [ ] Point-in-time listing/delisting lifecycle history and a true historical universe.
- [ ] Durable raw-data store, source manifests, backfill cursors and funding-settlement capture.
- [ ] Reviewed verification of merge-depth quantity units, contract-size mapping and full fill/reduce/exit accounting.
- [ ] Complete pair portfolio engine with event-sourced trade/funding/rebalance ledger and crash recovery.
- [ ] Daily equity/drawdown outputs and equal-exposure versus risk-matched inverse-volatility paths.
- [ ] Historical baseline/ablation backtests and chronological out-of-sample evaluation.
- [ ] Serialized five-minute paper cycle and persistent paper-state branch.

## Current decision

**NO PAPER TRADING YET.** The repo now has a tested strategy core and a successful Bitget public-data preflight, but it does not yet have complete historical warm-up, verified depth quantity units, durable paper accounting or a running paper-simulation workflow. Do not initialize a paper account, report trades/equity, or describe the simulator as active until those blockers are cleared and the remaining acceptance criteria in the implementation plan pass.

The next safe stage is full, paginated market-history ingestion with per-symbol coverage manifests, then resolve Bitget book quantity units and build the durable event-sourced paper ledger. The public preflight itself is not a trading system.
