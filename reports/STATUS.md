# Bitget Relative Trend Continuation — Live Paper Status

- Report timestamp (UTC): 2026-12-17T22:28:28.290000+00:00
- Workflow run: 50173050382
- Strategy: v0.1 (frozen)
- Venue: Bitget public USDT-FUTURES perpetuals
- Execution mode: public-data-only paper simulation; no real/testnet orders
- Scheduled cadence target: every five minutes (best effort)

## Portfolio paths

| Path | Initial capital | Cash | Latest valid equity | Valid marks | Max observed drawdown | Open legs |
|---|---:|---:|---:|---:|---:|---:|
| Equal Exposure | 100.00 | 100.00 | 100.00 | 35 | 0.00% | 0 |
| Inverse Volatility | 100.00 | 100.00 | 100.00 | 35 | 0.00% | 0 |

## Current positions and exit state

### Equal Exposure
No open paper positions.

### Inverse Volatility
No open paper positions.

## Funding reconciliation

- Closed position rows with complete funding valuation: 0
- Closed position rows with incomplete funding valuation: 0
- Observed settlements still awaiting exact marks: 0
- Net realized P&L is shown only when the funding scan is complete through exit, all observed settlements have exact marks applied, and no known historical coverage gap overlaps the holding period.

## Closed trade history

No closed paper trades yet.

## Recent exit events

No exit events recorded yet.

Closed trades, exit-event history, equity observations and both charts are intentionally presented in this same status file.

## Data readiness

- Instrument records: 926
- Eligible USDT perpetuals inventoried: 923
- Readiness counts: {'EXCLUDED_WITH_REASON': 3, 'HISTORY_PARTIAL': 602, 'HISTORY_PENDING': 60, 'SIGNAL_READY': 261}
- History-page checkpoints: {'PARTIAL': 921, 'SUCCESS': 16439}
- Pullback candidates: {'CONFIRMED': 2, 'EXPIRED': 1371, 'PENDING': 113, 'REJECTED': 4}
- Unconsumed candidate queue by side: long pending=0, confirmed=0; short pending=113, confirmed=2
- Pairing readiness: blocked: no confirmed long candidate

Pair entry requires one confirmed long and one confirmed short on different symbols, both retaining their current trend majorities and satisfying the four-hour event-time gap. Fresh, fully executable books are checked separately.

A symbol is eligible for a signal only after complete daily/hourly history, current trend-majority confirmation and valid contract metadata. Candidate entries and exits also require fresh, ordered, non-crossed executable books and full depth for both legs. Missing data is never substituted.

## Recent order-book health

- Latest sample check: 2026-12-17T22:28:28.290000+00:00
- Eligible-universe coverage: 923
- Sampling: low_median_high_24h_usdt_turnover
- All sampled books valid: True
- Freshness rule: local receive timestamp; accept exchange timestamp up to 5s ahead for bounded clock skew and no more than 10s old

| Symbol | Age at local receipt | Levels (bid / ask) | Result |
|---|---:|---:|---|
| 1000CATUSDT | 0.09s | 37 / 53 | CONDITIONAL_VALID |
| SSVUSDT | 0.10s | 138 / 238 | CONDITIONAL_VALID |
| BTCUSDT | 0.09s | 1000 / 1000 | CONDITIONAL_VALID |

## Execution blockers

- Bitget V3 order-book levels contain price and quantity, but the order-book schema does not explicitly name the quantity unit. For USDT-FUTURES, the adapter maps that quantity to base coin using Bitget's documented futures order-quantity and public-fill-size conventions. This is a disclosed cross-endpoint inference, not a literal unit label on the book response.
- Every candidate pair is independently checked using local book-receive timestamps: no more than 10 seconds old and no more than 5 seconds ahead to allow bounded exchange/local clock skew. Both books must also pass depth ordering, non-crossed-book and full-fill checks.
- History warm-up is incremental across the full eligible universe. A partial history window is not signal-ready.
- Historical settled funding is limited to the currently exposed 90-day API window; future settlements are captured prospectively.

## Performance reports

![Equity curve](equity_curve.svg)

[Combined event ledger](event_ledger.csv) · [Trade history](trade_history.csv) · [Equity observations](equity_curve.csv) · [Universe coverage](market_universe.csv) · [Candidate queue](candidate_queue.csv)

![Drawdown curve](drawdown_curve.svg)

## Audit

- Event records: 3730
- Persisted positions: 0
- Equity rows (both paths): 70
- No fixed take-profit, maximum holding period or synthetic price fills are used.
- If either leg loses its five-of-nine daily trend majority, an explicit paired exit event is recorded. Both legs remain open until both executable exit fills are valid; a blocked exit is visible and retried on later five-minute cycles.
