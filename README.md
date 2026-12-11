# Bitget Relative Trend Continuation — Paper Simulation

A public-data-only research and paper-simulation project testing whether **hourly countertrend pullbacks inside persistent daily trends** can improve entry timing for an asynchronous, dollar-neutral long/short perpetual-futures portfolio on Bitget.

**No private API credentials, real orders, testnet orders, transfers, or account actions are part of this project.** A reported paper trade is a deterministic simulation, not an exchange execution.

## Strategy question

When an asset is in a persistent daily uptrend, does waiting for a statistically unusual one-hour decline and a subsequent resumption candle produce better long entries? Does the symmetric rule work for daily downtrends and short entries? Can independently arriving long and short candidates be paired without requiring simultaneous signals?

The primary hypothesis combines:

1. A nine-horizon daily Donchian trend ensemble based on the published *Catching Crypto Trends* methodology.
2. A symmetric short-side adaptation for the market-neutral portfolio. The source paper's main strategy is long-only; the short side is a new adaptation.
3. A one-hour volatility-standardized countertrend pullback and a subsequent price-resumption confirmation.
4. Independent long and short candidate queues, with deterministic expiry and asynchronous pairing.
5. Equal-dollar long/short exposure as the primary portfolio and a covariance-risk-matched inverse-volatility alternative.
6. Exchange-native taker fees, executable order-book walking, signed funding at actual settlement timestamps, and persistent event-sourced accounting.

The exact parameters, tie-breaks, event times, and exit rules are frozen in docs/STRATEGY_SPEC.md. Any later changes must be versioned as new experiments rather than silently altering this specification.

## Initial scope

- Venue: Bitget public API.
- Initial trading universe: every active, normal-status **USDT-FUTURES perpetual** contract returned by Bitget. No top-N or arbitrary 256-contract cap.
- Complete instrument inventory: retain the Bitget product catalogues for USDT-FUTURES, COIN-FUTURES and USDC-FUTURES, including delivery and non-trading rows, with explicit eligibility/exclusion reasons. The initial portfolio trades only USDT-settled linear perpetuals so cash, funding, fees and P&L share one USDT numeraire. Other settlement types require separate conversion and contract-accounting validation before admission.
- New listings remain in the inventory immediately; they become signal-eligible only when their required histories and model warm-up are available.
- Starting paper equity: 100 USDT per portfolio path.
- Primary sizing: 50 USDT target notional long and 50 USDT target notional short at initial NAV; 100% gross exposure.
- Alternative sizing: inverse-volatility weights scaled to match the primary path's forecast variance, capped at 2.0x gross exposure. A capped path must be labelled risk-unmatched if the target cannot be reached.
- No fixed maximum holding period and no fixed take-profit in the primary strategy. Winners continue until the trend exit is reached. Daily rebalancing is conditional, not automatic: rebalance only when either leg's notional differs from its target by at least 20%.

## Operating principles

- Use completed candles only. Daily trend state updates on completed UTC daily candles; pullback events and confirmation use completed hourly candles.
- The intended operating cadence is a best-effort five-minute GitHub Actions cycle for monitoring, marking, candidate pairing and execution checks. Hourly signal evaluation and daily trend/portfolio evaluation are idempotent and run only when a new completed candle is available. GitHub-hosted cron is not a real-time guarantee; all reports must show observed timestamps and freshness.
- Use a single serialized paper-state writer. Persistent event/position/accounting state is canonical on a dedicated state branch; source and human-readable reports live on main.
- A candidate is never silently overwritten, reused, or paired with a stale signal. Every rejection has a reason.
- Missing, stale, inconsistent, or unverified market data, contract units, fee rates, funding settlements, or book depth must be represented as unavailable and block the affected trade. Never impute missing costs or fills as zero.
- Never claim market beta neutrality from equal dollar notionals. Report net dollar exposure and measured BTC/broad-market beta separately.
- A successful workflow heartbeat, API preflight, or empty-position report is not evidence of strategy profitability.

## Current implementation state

See STATUS.md. The repository is being established in stages. Do not describe the paper simulation as active or as having opened trades until the Bitget preflight, historical warm-up, state persistence, execution accounting, tests and first successful scheduled cycle have all been verified.

## Documentation

- Frozen strategy specification: docs/STRATEGY_SPEC.md
- Bitget API and data-completeness notes: docs/BITGET_API.md
- Research and implementation references: docs/RESEARCH_NOTES.md
- Implementation plan and acceptance criteria: docs/IMPLEMENTATION_PLAN.md

## Local development

Python 3.12 is the reference runtime.

    python -m pip install -e ".[dev]"
    ruff check .
    pytest

The local tests use deterministic fixtures. Run the public-only Bitget preflight separately:

    python scripts/bitget_preflight.py --output reports/preflight/bitget-latest.json

The preflight is also available as a manual GitHub Actions workflow. It inventories all product catalogues and samples market-data schemas; it does not create paper positions. The preflight deliberately blocks execution until the Bitget merge-depth quantity unit is explicitly confirmed.

## Research interpretation

The Donchian ensemble is grounded in Zarattini, Pagani and Barbon's 2025 working paper, which studied a long-only cryptocurrency spot/rotational strategy. Applying it to Bitget perpetuals, adding a symmetric short side, hourly pullback entry confirmation, asynchronous long/short pairing, and market-neutral portfolio construction are separate research adaptations. The repository must evaluate each contribution against controls and chronological out-of-sample data; it must not inherit the source paper's performance statistics as its own.
