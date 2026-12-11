# Research and implementation notes

Research checked on 11 December 2026. These references motivate the experiment and engineering approach; none validates this repository's complete Bitget perpetual long/short pullback strategy.

## 1. Crypto trend model

**Zarattini, Pagani and Barbon (2025), “Catching Crypto Trends: A Tactical Approach for Bitcoin and Altcoins,” Swiss Finance Institute Research Paper 25-80.**

- Working paper, first posted 6 May 2025 and subsequently revised.
- The paper uses nine stateful Donchian closing-price horizons: 5, 10, 20, 30, 60, 90, 150, 250 and 360 days. Each long-only submodel enters on the close reaching its upper channel and exits on a ratcheting midpoint stop.
- The nine submodels are equally combined as sub-portfolios. Each sleeve is sized to a 25% annualized volatility target using 90-day realized volatility, with exposure capped at 2x. A 20% no-trade band applies to volatility-only resizing; signal changes are immediate.
- The published study is long-only and uses a rotational cross-sectional spot universe. Its reported returns and Sharpe ratio are not transferable to this repo.
- It does not test the proposed Bitget perpetual market-neutral pair, symmetric short leg, hourly pullback z-score, confirmation candle, or asynchronous candidate queues.

References:
- Paper / SFI working paper: https://papers.ssrn.com/sol3/papers.cfm?abstract_id=5209907
- Concretum Research paper PDF landing page: https://concretumgroup.com/wp-content/uploads/2026/02/Catching-Crypto-Trends.pdf
- Independent implementation/specification reference: https://github.com/LineGM/catching_crypto_trends
- A secondary summary of the channel and volatility rules: https://www.cxoadvisory.com/technical-trading/crypto-asset-trend-following-strategies/

The repository uses the close-based Donchian state machines as a reference but does not reproduce the source portfolio: its five-of-nine directional threshold replaces the paper's equal-weighted nine-sleeve blend, it omits the paper's 25% volatility-target sizing in the primary paired portfolio, and it adds a symmetric short side, hourly entry overlay and market-neutral pair construction. Those adaptations require their own evidence. The stop must be evaluated using yesterday's known stop before it is ratcheted for the next day; the current-day close must never trigger against a stop only computed from that same close.

## 2. Intraday momentum and reversal evidence

**Wu and Pinsky (2026), “On the Performance of Lagged Momentum and Reversal Strategies Across Daytime and Overnight Sessions in Bitcoin and Ethereum Cryptocurrencies,” Journal of Risk and Financial Management, 19(9), 692.**

The paper uses hourly Kraken prices for BTC and ETH over 2016–2025 and compares momentum/reversal across 12-hour session boundaries. Its main implication for this project is not that every hourly pullback is profitable; rather, intraday return behaviour depends on time-of-day and asset. It is a two-asset Kraken study, not validation of a one-hour, ±1-sigma pullback rule over Bitget altcoin perpetuals.

Reference: https://www.mdpi.com/1911-8074/19/9/692

The ±1.0 z-score, 2,160-hour baseline, four-hour confirmation/expiry and confirmation-candle rule in this repository are frozen experimental parameters. They are not parameters taken from that paper.

## 3. Perpetual-futures transfer risk

Spot trend-following results cannot be copied directly into perpetual-futures P&L. This repo therefore separates:
- directional price P&L;
- taker fees on every simulated fill;
- executable book-walk shortfall;
- realized funding only at actual settlement timestamps;
- rebalancing turnover and fees;
- conservative marks and data-quality gaps.

Bitget's documented history-fund-rate endpoint exposes only the most recent 90 days. Longer-horizon price history can therefore exist without complete historical funding coverage. Backtests outside that funding window must label net-of-funding results incomplete. Forward paper capture must persist each settlement record.

The 2026 hourly session study is used only as motivation to investigate intraday dynamics, not as a parameter source for this strategy.

## 4. Comparable implementation patterns reviewed

### Independent crypto trend replication — LineGM/catching_crypto_trends

Useful practice:
- separate the paper's exact specification from an exchange execution adapter;
- record paper ambiguities rather than silently making choices;
- keep research accounting authoritative and label exchange backtests as execution experiments;
- test causal timing, warm-up, state carry and survivorship/universe coverage separately;
- report incomplete panel coverage honestly.

We adopt the documentation and validation discipline, not its spot universe, CMC data source, Freqtrade execution settings or performance claims.

### NautilusTrader adapter architecture

The current adapter guide emphasises that venue adapters should own wire-protocol parsing, instrument mapping, event-time handling, order-book snapshot/delta recovery and data lifecycle. Its snapshot-acceptance and book-recovery model supports this repository's rule that a confirmed API response is not enough: a usable book must also pass freshness, sequence/snapshot and quantity validation.

Reference: https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/developer_guide/adapters.md

This repo starts with Bitget's REST merge-depth snapshots for the paper execution layer. If WebSocket depth is added, it must implement Bitget's actual snapshot/delta semantics and resynchronisation logic; a locally cached book must never be treated as valid after an unverified sequence gap or reconnect.

### Jesse perpetual-futures simulation

Jesse documents a distinct perpetual-futures simulation mode with leverage, directional positions and liquidation/margin assumptions, and an isolated research backtest interface. The useful lesson is to make the futures accounting model explicit rather than assume spot-like cash accounting.

Reference: https://github.com/jesse-ai/jesse/blob/master/docs/docs/traditional-markets/backtesting.md

This project does not import Jesse or use its default fee/leverage assumptions. Its own Bitget contract metadata and paper-ledger rules remain authoritative.

### Existing Bitget–MEXC paper-simulation engineering

The user's separate EXCHANGE-CONVERGENCE repository was inspected as an internal architecture reference. Its useful patterns are a serialized foreground runner, public data only, explicit book-age checks, all-leg entry safeguards, event-sourced paper state, signed funding, fee/depth accounting, durable checkpoints, and a human-readable equity report. Its cross-exchange convergence signal, gates, thresholds and trading rules are not reused here.

The user's separate MEXC Trend Quality repository was inspected for its market-data and paper reporting patterns. It is not modified and its MEXC-only signal/account configuration is not copied into this Bitget project.

## 5. Known limits and hypotheses

1. **Short-side symmetry:** the trend paper is long-only. A symmetric short system can behave differently due to crypto's crash asymmetry, squeezes, funding and short-side liquidity.
2. **Hourly reversal overlay:** a large countertrend candle may signal a temporary liquidity shock or a genuine regime break. Confirmation may arrive too late or at an unattractive price.
3. **Asynchronous pairing:** pairing two distinct assets can reduce directional exposure but does not guarantee factor, beta, sector or volatility neutrality.
4. **Dollar neutrality:** equal USDT notionals are not beta neutrality. Measure portfolio beta against BTC and a broad market benchmark; report both gross/net dollar exposure and realised factor exposure.
5. **Universe survivorship:** the live catalogue has no historical listing/delisting backfill in a simple current snapshot. Backtests must use point-in-time listings and delistings where data supports them, and state when it does not.
6. **Execution:** historical OHLCV cannot reconstruct historical executable order books. Do not claim accurate historic market-order slippage from candle data alone.
7. **Funding:** only 90 days of official historical funding is available from the documented endpoint. The longer series must be collected prospectively.
8. **Operational cron:** GitHub Actions' five-minute schedule is best effort, not a low-latency execution service. The simulation must log actual observation and processing times and reject stale books.
9. **One pair at a time:** this is a deliberately constrained first experiment, not evidence that one pair is optimal. A later multi-pair portfolio must be a separate version with portfolio-wide risk allocation.

## 6. Research design

Freeze v0.1 before seeing forward results. Compare the pullback overlay with trend-only, synchronized-only, no-confirmation and fixed-holding controls. Report chronological training/validation/holdout periods separately and avoid selecting parameters on the final holdout.

The primary question is not simply “is the equity curve positive?” It is whether the pullback filter adds incremental net value after costs to a stable trend signal, while the paired portfolio maintains measured exposure and acceptable drawdown.
