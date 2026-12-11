# Operations checklist — live paper simulation

This file is an operator checklist, not an autonomous agent task.

## Before the first successful cycle

- Confirm the current `Tests` workflow is green for the latest `main` commit.
- Confirm the `Bitget Relative Trend Continuation Paper Simulation` workflow is enabled.
- Confirm only one paper workflow can write state at a time; keep the concurrency group and `cancel-in-progress: false`.
- Confirm the `paper-state` branch exists. If its SQLite snapshot is absent, the first cycle should initialize both 100 USDT paths once.
- Confirm no API keys or private Bitget endpoint calls are configured.

## Every scheduled cycle

The workflow restores SQLite, downloads the exact source SHA, runs lint and tests, executes one paper cycle, persists the compressed database snapshot on `paper-state`, and publishes reports on `main`.

Check `reports/STATUS.md` for:
- last workflow run and timestamp;
- inventory and history readiness counts;
- open positions and pending pair exits;
- recent `EXIT_REQUESTED`, `EXIT_RETRY`, `EXIT_BLOCKED` and `PAIR_CLOSED` events;
- closed trade history, fees, funding and net P&L;
- latest valid equity observation and drawdown.

Check `reports/event_ledger.csv` and `reports/trade_history.csv` when reconciling individual events or fills.

## Exit handling

When either held leg no longer has the corresponding five-of-nine daily trend majority, both legs receive an exit request. A fresh, fully executable book is required for each leg. If either leg cannot be fully exited, the pair stays open; the exit remains pending and is retried in a later cycle. Do not manually clear a pending exit or mark one side closed without an atomic pair close.

## Data readiness

- The required warm-up remains 361 completed daily candles and 2,163 completed hourly candles.
- New listings remain inventoried but not signal-ready until the required complete history exists.
- History gaps, pagination failures and stale ticker snapshots must remain visible.
- Funding is applied only from observed settled records and an exact settlement-time mark.
- Historical funding has a documented 90-day retrieval horizon; it must not be extrapolated backwards.

## Execution-unit note

The current adapter takes depth from Bitget V3 `/api/v3/market/orderbook`. It interprets USDT-FUTURES level quantities as base coin from consistency with documented futures order-quantity and public-fill size conventions. The order-book schema itself does not directly declare a unit. Treat the inference as a tracked assumption and monitor live public samples. Every book also records its local receive timestamp; a candidate pair is blocked if either book is over ten seconds old, more than five seconds ahead of local receive time, malformed, crossed or not fully fillable. If contradictory unit evidence appears, halt fills rather than guess.

## Performance interpretation

No performance claim should be based on workflow success or API preflight. Use the persisted paper ledger only. The published Donchian source study is not a direct validation of this repository's paired long/short perpetual strategy.
