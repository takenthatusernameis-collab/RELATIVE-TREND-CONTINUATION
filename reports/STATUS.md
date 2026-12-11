# Bitget Relative Trend Continuation — Live Paper Status

- Report timestamp (UTC): 2026-12-11T17:57:23.417000+00:00
- Workflow run: 48841917697
- Strategy: v0.1 (frozen)
- Venue: Bitget public USDT-FUTURES perpetuals
- Execution mode: public-data-only paper simulation; no real/testnet orders
- Scheduled cadence target: every five minutes (best effort)

## Portfolio paths

| Path | Initial capital | Cash | Latest valid equity | Valid marks | Max observed drawdown | Open legs |
|---|---:|---:|---:|---:|---:|---:|
| Equal Exposure | 100.00 | 100.00 | 100.00 | 2 | 0.00% | 0 |
| Inverse Volatility | 100.00 | 100.00 | 100.00 | 2 | 0.00% | 0 |

## Current positions and exit state

### Equal Exposure
No open paper positions.

### Inverse Volatility
No open paper positions.

## Closed trade history

No closed paper trades yet.

## Recent exit events

No exit events recorded yet.

Closed trades, exit-event history, equity observations and both charts are intentionally presented in this same status file.

## Data readiness

- Instrument records: 926
- Eligible USDT perpetuals inventoried: 926
- Readiness counts: {'HISTORY_PARTIAL': 24, 'HISTORY_PENDING': 886, 'SIGNAL_READY': 16}
- History-page checkpoints: {'PARTIAL': 29, 'SUCCESS': 710}
- Pullback candidates: {}

A symbol is tradeable only after complete daily/hourly signal history, current trend-majority confirmation, valid contract metadata and verified executable order-book quantity units. Missing data is never substituted.

## Execution blockers

- Bitget merge-depth quantities are still marked UNVERIFIED. Entry and exit book-walking must remain blocked until an authoritative unit cross-check is recorded. Do not treat ticker prices as simulated fills.
- History warm-up is incremental across the full eligible universe. A partial history window is not signal-ready.
- Historical settled funding is limited to the currently exposed 90-day API window; future settlements are captured prospectively.

## Performance reports

![Equity curve](equity_curve.svg)

[Combined event ledger](event_ledger.csv) · [Trade history](trade_history.csv) · [Equity observations](equity_curve.csv) · [Universe coverage](market_universe.csv) · [Candidate queue](candidate_queue.csv)

![Drawdown curve](drawdown_curve.svg)

## Audit

- Event records: 8
- Persisted positions: 0
- Equity rows (both paths): 4
- No fixed take-profit, maximum holding period or synthetic price fills are used.
- If either leg loses its five-of-nine daily trend majority, an explicit paired exit event is recorded. Both legs remain open until both executable exit fills are valid; a blocked exit is visible and retried on later five-minute cycles.
