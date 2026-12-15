# Bitget Relative Trend Continuation — Live Paper Status

- Report timestamp (UTC): 2026-12-15T00:14:41.912000+00:00
- Workflow run: 49427161747
- Strategy: v0.1 (frozen)
- Venue: Bitget public USDT-FUTURES perpetuals
- Execution mode: public-data-only paper simulation; no real/testnet orders
- Scheduled cadence target: every five minutes (best effort)

## Portfolio paths

| Path | Initial capital | Cash | Latest valid equity | Valid marks | Max observed drawdown | Open legs |
|---|---:|---:|---:|---:|---:|---:|
| Equal Exposure | 100.00 | 100.00 | 100.00 | 25 | 0.00% | 0 |
| Inverse Volatility | 100.00 | 100.00 | 100.00 | 25 | 0.00% | 0 |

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
- Eligible USDT perpetuals inventoried: 922
- Readiness counts: {'EXCLUDED_WITH_REASON': 4, 'HISTORY_PARTIAL': 402, 'HISTORY_PENDING': 355, 'SIGNAL_READY': 165}
- History-page checkpoints: {'PARTIAL': 645, 'SUCCESS': 10151}
- Pullback candidates: {'CONFIRMED': 3, 'EXPIRED': 380, 'PENDING': 24, 'REJECTED': 1}
- Unconsumed candidate queue by side: long pending=1, confirmed=0; short pending=23, confirmed=3
- Pairing readiness: blocked: no confirmed long candidate

Pair entry requires one confirmed long and one confirmed short on different symbols, both retaining their current trend majorities and satisfying the four-hour event-time gap. Fresh, fully executable books are checked separately.

A symbol is eligible for a signal only after complete daily/hourly history, current trend-majority confirmation and valid contract metadata. Candidate entries and exits also require fresh, ordered, non-crossed executable books and full depth for both legs. Missing data is never substituted.

## Recent order-book health

- Latest sample check: 2026-12-15T00:14:41.912000+00:00
- Eligible-universe coverage: 922
- Sampling: low_median_high_24h_usdt_turnover
- All sampled books valid: True
- Freshness rule: local receive timestamp; accept exchange timestamp up to 5s ahead for bounded clock skew and no more than 10s old

| Symbol | Age at local receipt | Levels (bid / ask) | Result |
|---|---:|---:|---|
| POLYMARKETUSDT | 0.09s | 64 / 58 | CONDITIONAL_VALID |
| OKLOUSDT | 0.09s | 235 / 348 | CONDITIONAL_VALID |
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

- Event records: 1115
- Persisted positions: 0
- Equity rows (both paths): 50
- No fixed take-profit, maximum holding period or synthetic price fills are used.
- If either leg loses its five-of-nine daily trend majority, an explicit paired exit event is recorded. Both legs remain open until both executable exit fills are valid; a blocked exit is visible and retried on later five-minute cycles.
