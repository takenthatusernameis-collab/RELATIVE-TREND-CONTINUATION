# Operating plan — deterministic Bitget paper simulation

## Objective

Operate this repository as a fixed-rule live paper trading simulation, not as an autonomous software factory. The scheduled job performs exactly one restart-safe data-and-portfolio cycle. It must not write or modify strategy code, invent research hypotheses, tune parameters, or change the frozen v0.1 rules.

The user-visible output should resemble the Trend Quality and Sortino Ranking paper-simulation repositories: one persistent paper account per sizing path, combined trade/event history, human-readable status, equity curve and drawdown reporting.

## Frozen portfolio and signal contract

See [STRATEGY_SPEC.md](STRATEGY_SPEC.md) for all parameters. The runtime must preserve:

- Full active normal-status USDT-FUTURES perpetual universe, with no arbitrary top-N or 256-contract cap. Retain all other Bitget catalogue rows with explicit exclusions.
- Nine completed-UTC-daily Donchian models: 5, 10, 20, 30, 60, 90, 150, 250 and 360 sessions; directional eligibility at five votes.
- Hourly pullback threshold crossing from a z-score based on exactly the preceding 2,160 completed hourly returns; confirmation within the next four completed 1H candles.
- Independent asynchronous long and short candidate queues; deterministic pairing, tie-breaks, expiry and maximum four-hour event gap.
- One active pair per path, with the same pair and event timestamps in both paths.
- Primary 100 USDT equal-dollar portfolio and parallel 100 USDT inverse-volatility portfolio, scaled to match primary forecast variance and capped at 2x gross. A cap shortfall is always reported.
- Both-leg atomic entry and exit using market-data depth, fee metadata, minimum/maximum quantity metadata and Decimal accounting.
- Structural exit: either held leg loses its corresponding five-of-nine daily trend majority; request and close both legs together. No fixed take-profit or maximum holding period.
- Daily rebalance only on a new completed UTC daily candle and only when either leg drifts at least 20% from target.
- Funding cash flow only for observed settled funding records with an exact settlement-time mark. No estimated or forward funding.

## One paper cycle

Run every five minutes on a best-effort UTC GitHub Actions schedule, with manual dispatch supported. The concurrency group must remain serialized with cancellation disabled.

Every cycle must:

1. Restore the canonical SQLite database from the dedicated `paper-state` branch, or initialize both 100 USDT accounts exactly once when no state exists.
2. Record the full current Bitget catalogue across all product categories and reconcile current USDT-FUTURES tickers.
3. Incrementally collect and repair history, with persistent per-symbol cursors, page hashes and exact candle boundaries. Maintain separate daily and hourly readiness; do not lower warm-up requirements or invent missing data.
4. Refresh currently held symbols and rotate through the signal-ready universe deterministically.
5. Process each new completed hourly candle once, create/confirm/expire/reject candidates and select the best valid asynchronous pair deterministically.
6. Apply new settled funding records before exits/marks, requiring an exact settlement-time mark. Record missing mark valuation as incomplete.
7. Evaluate daily structural exits. Persist paired exit requests; retry both-leg closes with fresh books on every cycle until complete, and retain both legs if either side is not fully executable.
8. Evaluate conditional daily rebalances only after exits are absent or completed.
9. Attempt entries only if both portfolio paths are synchronized and flat. Both paths must be fully prepared before either path is persisted.
10. Mark positions with fresh executable-side ticker prices. Missing/stale marks are unavailable, never forward-filled.
11. Append cycle outcome and data-quality diagnostics, export the complete report set, checkpoint state, and publish the state and reports.

A failed/partial data call may update diagnostics and successful history pages, but it may not fabricate a signal, fill, funding cash flow, price mark or position. Failures must remain visible for retry.

## Persistence and auditability

- Canonical local store: SQLite with WAL, synchronous durability, stable event IDs and append-only event ledger.
- Persistent state: compressed SQLite snapshot on the `paper-state` branch. The workflow is the only scheduled writer.
- Source and human-readable reports: `main`.
- State and report publication: contents API with retry and unchanged-file detection.
- CI: lint and full tests run before every scheduled paper cycle.
- Recovery: restarting the same source with the same database and already-processed observations must not duplicate positions, trades, funding applications or event IDs.
- Reports include source SHA, workflow run ID, strategy version, timestamp freshness, readiness, error reasons, exposure, fees, funding, net P&L, pending exits, open positions, trade history, equity and drawdown.

## Entry and exit safety invariants

- No user/account credentials or private endpoints.
- No live or testnet order placement, transfer or exchange-account mutation.
- No fill from ticker/last price or OHLCV.
- Both legs use fresh executable depth and matching unit conventions; both fills must be complete.
- Entry and exit require both long and short books to be non-crossed, no more than ten seconds old relative to local receipt, and no more than five seconds ahead under the bounded exchange-clock-skew allowance; the two exchange timestamps may differ by no more than five seconds. Primary entry notionals must match within one percent.
- An exit intent is a pair-level event. Do not close only one leg when the other book is stale, too shallow, malformed or unit-ambiguous.
- Contract fee/quantity metadata must be present. No zero-cost fallback.
- Any uncertainty around the order-book quantity unit remains disclosed. Current V3 adapter maps USDT-FUTURES sizes to base coin as a cross-endpoint inference (the order-book schema itself only says `quantity`).

## Acceptance tests

Required automated checks:
- strategy causality, exact candle completion, no lookahead, and duplicate-candle idempotency;
- history pagination, resume, gaps, boundaries and per-symbol warm-up;
- deterministic pair selection, candidate expiry and event uniqueness;
- both portfolio paths opening from the same pair atomically;
- both-leg exit request when either held leg loses its trend majority;
- both-leg successful exit from sufficient fresh depth;
- a blocked exit leaves both legs open, pending and retriable;
- daily rebalance threshold, fee and quantity precision;
- exact settled-funding application and missing-mark handling;
- SQLite transaction boundaries and crash/restart durability;
- status, trade history, event ledger, equity and drawdown exports.

## Operational acceptance

The system is not declared active merely because the YAML workflow exists. Verify:
- a green CI run for the current source;
- one successful scheduled/manual paper cycle;
- both 100 USDT accounts initialized once in SQLite;
- database snapshot successfully published to `paper-state`;
- human-readable status and report files published to `main`;
- full-universe history readiness counts and current data freshness visible;
- no unauthorized exchange calls or orders.

Do not claim profitability from empty history, an empty trade ledger, preflight success, or a few observations. The published 2025 Donchian paper is long-only spot; this repository's short, hourly pullback, async pair and perpetual portfolio are adaptations and must be described separately.

## Scope boundary

The scheduled runner is a deterministic state machine. Research reviews or strategy modifications require a separate explicit user instruction and a new versioned experiment. The runner must never become an agent that self-improves the source repository.
