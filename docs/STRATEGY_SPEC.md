# Strategy specification — v0.1 (frozen research hypothesis)

## 1. Objective and boundary

Test whether a countertrend one-hour pullback followed by resumption confirmation improves entry timing for a long/short pair whose two assets independently exhibit persistent daily trends. This is a new Bitget perpetual-futures hypothesis. It is not the published spot strategy reproduced unchanged.

The simulator is public-data-only and paper-only. It must not sign private requests, read API keys, place live or testnet orders, transfer funds, or interact with user exchange accounts.

## 2. Universe

### 2.1 Catalogue and eligibility

At each daily catalogue refresh, retrieve Bitget contract metadata for all three futures product types: USDT-FUTURES, COIN-FUTURES and USDC-FUTURES. Persist the full raw inventory and record every contract with a reason code.

The first live portfolio is limited to the complete set of rows satisfying all of:
- product type USDT-FUTURES;
- symbolType equals perpetual;
- symbolStatus equals normal;
- quoteCoin equals USDT;
- contract is currently returned by Bitget's official contract catalogue.

No top-N, arbitrary fixed symbol count, category-name or 24-hour-volume cutoff is allowed. Liquidity and executable depth are measured at execution; they are not used to silently truncate the research inventory.

COIN-FUTURES, USDC-FUTURES, delivery contracts, non-normal statuses, and contracts with unsupported/ambiguous settlement mechanics remain in the inventory with explicit exclusions. They may enter a later strategy version only after numeraire conversion, contract-unit and cash/funding accounting are separately validated.

New listings are added to the inventory immediately. A listing is not signal-ready until the required hourly lookback and daily trend-model warm-up exist. Insufficient history is an eligibility state, not a reason to remove the instrument from the catalogue.

### 2.2 Contract identity

Use the exchange's native symbol and contract metadata. Do not infer identity from string suffixes. Store baseCoin, quoteCoin, productType, symbolType, symbolStatus, minTradeNum, minTradeUSDT, sizeMultiplier, maxMarketOrderQty, pricePlace, volumePlace, maker/taker fee rates, fundInterval, launchTime and all returned fields. Unknown or contradictory metadata blocks the affected execution.

## 3. Daily trend ensemble

### 3.1 Published long-side reference

The reference is the nine-horizon closing-price Donchian ensemble described by Zarattini, Pagani and Barbon (2025), with lookbacks:

    5, 10, 20, 30, 60, 90, 150, 250, 360 completed UTC daily candles.

The source method uses closing-price extremes, not intraday high/low extremes. For horizon N and completed daily candle t, calculate the breakout boundary from the N completed closes strictly before t:

    upper_N(t) = max(close[t-N : t])
    lower_N(t) = min(close[t-N : t])

After today's close is known, calculate the midpoint over the N-close window that includes today's close:

    current_midpoint_N(t) = (max(close[t-N+1 : t+1]) + min(close[t-N+1 : t+1])) / 2

A flat model enters long when today's close is greater than or equal to upper_N, or short when today's close is less than or equal to lower_N, provided the current N-close window has a nonzero price range. A completely flat window creates no directional signal. This is equivalent to the paper's close-based rolling channel where today's close participates in the upper/lower channel calculation, with an explicit degenerate-channel safeguard for an unrestricted perpetual universe.

The trailing stop tested on day t is the stop already known before that close. The order of operations is causal:
1. Test today's close against yesterday's stop. Exit a long if close <= stop; exit a short if close >= stop.
2. If the position survives, ratchet its stop using current_midpoint_N(t) for the next daily close only.

Long update:

    stop_N(t+1) = max(stop_N(t), current_midpoint_N(t))

Short-side symmetric adaptation:

    stop_N(t+1) = min(stop_N(t), current_midpoint_N(t))

On initial entry, initialize the stop from current_midpoint_N(t). The stop must never be updated with today's close and then tested against that same close.

A neutral model enters only on a fresh breakout; it does not remain long/short merely because price stays beyond the old breakout level.

### 3.2 Symmetric short-side adaptation

The source paper is primarily long-only. The short side below is an explicit symmetric adaptation, not a result established by that paper.

A neutral model enters short when today's completed close is strictly below lower_N. While short:

    stop_N(t) = min(stop_N(t-1), midpoint_N(t))

The model exits short when today's close is strictly above the updated stop. After a stop exit, it stays neutral until a fresh lower-channel breakout; it must not instantly reverse on the same candle that stopped an existing position.

All nine model states are evaluated independently. Every daily candle is processed once, in chronological order. Reprocessing an already-processed candle is idempotent.

### 3.3 Ensemble eligibility

The published paper combines nine long-only submodels by averaging their sub-portfolio weights and applies 90-day volatility targeting (25% annual target, capped at 2x). It does not prescribe a five-of-nine majority-vote threshold. This repository deliberately tests a different use of the same nine submodel states as a directional filter:

- Long trend: at least 5 of the 9 model states are long.
- Short trend: at least 5 of the 9 model states are short.
- Otherwise: neither side is eligible.

The 5-of-9 threshold, symmetric short states, fixed dollar-neutral leg targets and pair construction are repository-specific research adaptations. They must not be described as the paper's original portfolio construction. The volatility-targeted nine-sleeve source-method adaptation belongs in a separate benchmark/control.

Each model is long, short or neutral. Insufficient-history models are neutral and are reported as not warmed up; the denominator remains nine. Do not lower the 5-of-9 threshold because fewer models have data.

The trend state is evaluated only from completed UTC daily candles. Intraday prices must not update daily model states.

## 4. Hourly countertrend pullback

### 4.1 Return and z-score

Use completed one-hour market candles. Define the latest log return:

    r_t = ln(close_t / close_(t-1))

Estimate the baseline using the preceding 2,160 completed hourly returns (90 days), excluding r_t:

    mean_t = mean(r_(t-2160) ... r_(t-1))
    sd_t   = sample_standard_deviation(r_(t-2160) ... r_(t-1))
    z_t    = (r_t - mean_t) / sd_t

Require all 2,160 baseline returns, a positive finite standard deviation, unique hourly timestamps and no missing hourly intervals in the window. If these conditions fail, the symbol cannot produce a pullback event. Do not forward-fill missing candles or substitute a shorter sample.

### 4.2 Pullback event

A pullback is a threshold crossing, not every candle that remains beyond a threshold.

- Long pullback: daily trend is eligible long, current z-score is less than or equal to -1.0, and the previous completed hourly z-score was greater than -1.0.
- Short pullback: daily trend is eligible short, current z-score is greater than or equal to +1.0, and the previous completed hourly z-score was less than +1.0.

The 90-day baseline, ±1.0 threshold, and hourly frequency are frozen research parameters, not proven optimal parameters. Record the observed z-score and the exact baseline window.

Only one pending pullback event per symbol and direction may exist. Repeated candles beyond the same threshold do not create duplicate events.

## 5. Confirmation and candidate lifecycle

The event candle itself cannot confirm its own pullback.

For a long event, one of the next four completed hourly candles must close strictly above the immediately preceding hourly candle's high.

For a short event, one of the next four completed hourly candles must close strictly below the immediately preceding hourly candle's low.

The candidate expires at event_timestamp + 4 hours. The expiry boundary is inclusive for a confirmation or pairing evaluated exactly at that timestamp; it is expired after that instant. Confirmation must occur after the event candle and no later than expiry.

Every candidate stores:
- native Bitget symbol and direction;
- pullback event timestamp and confirmation timestamp;
- expiry timestamp;
- daily bullish/ bearish model vote count at event and confirmation;
- hourly z-score and the exact volatility-window end timestamp;
- 24-hour quote turnover and its source timestamp, for tie-breaking only;
- candidate status and a terminal reason when discarded or consumed.

Discard the candidate if its daily trend majority is lost before pairing. Candidates are consumed only once. Never replace a valid candidate silently with a more recent one.

## 6. Asynchronous pairing

Long and short signals are generated independently. They do not need to occur on the same hourly candle.

A pair can be considered when:
- at least one confirmed, unexpired long candidate exists;
- at least one confirmed, unexpired short candidate exists;
- the instruments are different;
- absolute difference between pullback event timestamps is no greater than four hours;
- both instruments still satisfy their respective daily trend-majority conditions at execution time;
- both contracts remain eligible and executable.

At most one underlying long/short pair is open per portfolio path in v0.1. The equal-exposure and inverse-volatility paths share the same selected symbols and signal timestamps, but maintain independent simulated sizing, fills, fees, funding and P&L.

Deterministic candidate-pair ranking, in order:
1. highest minimum of the long and short daily trend vote counts;
2. highest sum of their trend vote counts;
3. smallest absolute difference between pullback event timestamps;
4. highest minimum of the two known 24-hour USDT quote-turnover values (known values rank ahead of unavailable values);
5. ascending long symbol, then ascending short symbol.

A candidate remains pending if a fresh executable book is unavailable, until its normal expiry. No candidate can be reused after a successful opening. If the pair closes, only still-valid, unconsumed candidates may be considered.

## 7. Paper entry and execution

### 7.1 Timing

The paper engine checks candidates on the five-minute operating cycle. Enter on the first cycle after both candidates are confirmed and eligible, subject to fresh order books. Signal prices are not fill prices.

### 7.2 Initial capital and exposure

Each independent portfolio path starts with 100 USDT:
- equal-exposure path: 50 USDT target notional long and 50 USDT target notional short; 100 USDT gross notional (1.0x gross/NAV);
- inverse-volatility path: inverse-volatility sizing, scaled to the equal-exposure path's ex-ante pair variance using the trailing 90 completed daily returns and 2x maximum gross/NAV.

The inverse-volatility path uses the same signal pair and timestamps. Its actual risk-matching multiplier, realized gross exposure, margin estimate and whether the 2x cap prevented a full match must be reported. Do not label a capped path risk-matched.

The two paths are analytical alternatives, not additive capital. Report their equity separately.

### 7.3 Book, units and fill conditions

Fetch a fresh Bitget merge-depth snapshot for each leg immediately before simulated execution. Requirements:
- matching-engine book timestamp age no greater than 10 seconds;
- cross-leg book timestamp skew no greater than 5 seconds;
- both books have ordered, positive, non-crossed bid/ask levels;
- quantity units are confirmed against the Bitget product and contract metadata;
- enough visible depth exists to fill the entire target quantity on both legs;
- quantity rounding obeys sizeMultiplier, minTradeNum and minTradeUSDT;
- order quantity does not exceed maxMarketOrderQty;
- per-contract taker fee is known and valid.

Walk the asks for the long entry and bids for the short entry. Use fill VWAP and actual filled quantity. A pair is all-or-none: if either leg cannot be fully filled at the captured book, do not book either leg. Partial/one-leg exposure is not silently converted into a completed pair.

Round the desired quantity down to the contract's valid quantity step before walking depth, then re-check actual quote notional after rounding. Actual long and short entry notionals must differ by no more than 1.0%; otherwise reject and record the reason.

No fixed spread or turnover cutoff is added to the universe. The actual depth-walk result and execution shortfall determine whether the trade is executable.

## 8. Position management and exits

### 8.1 Primary exit

Update the daily trend ensemble after the completed UTC daily candle is available. If the long instrument has fewer than 5 active long models, or the short instrument has fewer than 5 active short models, close **both legs** at the next executable five-minute cycle.

If only one leg's trend thesis fails, the other leg is still closed. Do not turn a paired trade into an unhedged position.

### 8.2 No artificial winner cap

The primary strategy has:
- no fixed take-profit;
- no arbitrary 24-hour or 48-hour maximum holding period;
- no single-leg profit-taking rule.

A winning pair remains open while both trend majorities remain intact. This is deliberate: the strategy seeks trend continuation, not a fixed-size bounce.

No fixed percentage stop is added in v0.1. The per-horizon ratcheting Donchian stops define the daily trend exit. A separate portfolio catastrophe stop can be studied in a later, separately versioned risk experiment; it must not be added silently.

### 8.3 Daily exposure maintenance

At the first five-minute cycle after a newly completed UTC daily candle:
- mark both legs conservatively using executable-side prices;
- set the equal-exposure target notional for each leg to 50% of current path NAV;
- if either leg's absolute notional deviation from its target is at least 20% of target notional, resize both legs toward their targets using fresh book-walk fills and taker fees;
- if neither leg breaches 20%, do not trade.

The 20% no-trade band is an operational starting parameter, not a proven optimum for this paired strategy. Rebalancing may trim an oversized winner; otherwise winners are left alone. Rebalancing never resets the original signal, entry time, daily trend state or stop state.

For the inverse-volatility path, recompute the risk-matched targets at the same daily decision time and apply the same 20% relative deviation rule. If covariance or volatility data are unavailable or invalid, retain the previous holdings and mark the path's sizing state unavailable; do not invent weights.

### 8.4 Operational exits

A contract delisting, settlement-type change, maintenance restriction, or confirmed inability to trade triggers a close attempt for both legs when a valid executable book is available. Stale data alone does not create a fictional fill: mark the position valuation unavailable, raise a risk alert, and retry with fresh data.

No new pair may open while a prior pair remains open or while its closure/reconciliation is incomplete.

## 9. Funding, fees and accounting

- Entry/exit use per-contract Bitget taker fee rates from the contract catalogue. Missing fee metadata blocks entry/exit-cost estimation; never replace it with zero.
- Apply funding only when a settled funding record is observed with a settlement timestamp inside the open-position interval.
- Record Bitget fundingRate and fundingRateTimestamp exactly as returned. Positive funding conventionally means longs pay shorts; verify the venue convention in the adapter's preflight fixture before applying the cash-flow sign.
- Funding cash flow for a linear USDT contract is: -direction × position_notional_at_settlement × settled_funding_rate, where direction is +1 for long and -1 for short. Use the best available settlement-time mark and record its source and timestamp. If no settlement mark is available, mark funding valuation incomplete rather than guessing.
- Do not extrapolate current or next funding rates into realized P&L. Current rates are monitoring/forecast inputs only.
- Maintain separate gross price P&L, entry fees, exit fees, settled funding, book-walk slippage, rebalance costs, and net P&L fields.
- Use Decimal for USDT accounting and quantities after exchange precision rules; use floating-point only for research statistics/indicators.
- Every open, add/reduce, rebalance, funding settlement, exit, mark, candidate rejection, no-trade and recovery action is an idempotent event with stable event ID and UTC timestamp.
- Never forward-fill stale prices in an equity curve. Publish a valuation-quality flag and a gap where a reliable mark is missing.

## 10. Monitoring, reports and research controls

The intended system cadence:
- market monitoring and candidate pairing: best-effort every 5 minutes;
- hourly pullback and confirmation processing: once per newly completed hourly candle;
- daily trend, stop, target-size and exposure-drift evaluation: once per newly completed UTC daily candle;
- human-readable status/equity refresh: every successful cycle;
- research review: weekly, without automatic parameter changes.

Primary reports must include:
- current portfolio state, open pair and per-leg quantities/notionals;
- candidate queue counts, ages, expiries and rejection reasons;
- universe counts by product type, symbol type and status, plus history-ready/signal-ready/execution-ready counts;
- daily trend votes per position;
- starting NAV, latest equity, net P&L, return, realized/unrealized P&L and maximum drawdown;
- gross/net exposure, realized beta/correlation, gross leverage and inverse-vol risk-match status;
- trade history with event timestamps, entry/exit book timestamps, fill VWAPs, fees, funding, slippage, holding time and exit reason;
- API health, request counts, rate-limit retries, missing pages, candle gaps, funding coverage and data-age diagnostics;
- workflow run ID, source commit, strategy version and state checkpoint hash.

## 11. Research controls

Keep independent controls with the same universe, timestamps, costs and accounting:
1. Daily trend ensemble with immediate trend-entry timing (no hourly pullback overlay).
2. Full trend-pullback strategy.
3. Full strategy with synchronized-signal-only pairing.
4. Full strategy with confirmation removed.
5. Fixed holding horizons (24h, 48h, 96h) as exit comparisons against the primary structural exit.

Do not tune the primary strategy on the final chronological holdout. Report in-sample, validation and untouched out-of-sample results separately. Funding-rate history is limited by Bitget to the most recent 90 days; longer historical backtests must explicitly mark older realized funding as unavailable. Historical candles do not recreate historical executable order books; do not claim historical market-order fills or slippage are reconstructed from OHLCV.

Add a separate published-methodology reference benchmark: nine long-only Donchian submodels combined with equal-weighted sleeve contributions, each volatility-targeted to 25% annualized with a 2x cap, without the hourly pullback overlay or short leg. It is an adaptation to Bitget perpetual data and costs, not a direct replication of the published spot study. Keep the primary five-of-nine paired strategy results separate from this benchmark.

## 12. Frozen parameter table

| Setting | v0.1 |
|---|---:|
| Product category traded | USDT-FUTURES |
| Contract type | perpetual only |
| Contract status | normal only |
| Trend candles | 1Dutc, completed |
| Donchian closing-price lookbacks | 5, 10, 20, 30, 60, 90, 150, 250, 360 days |
| Directional trend threshold | 5 of 9 models |
| Pullback candles | 1H, completed |
| Return baseline | 2,160 prior hourly log returns |
| Pullback z-score threshold | -1.0 long / +1.0 short |
| Confirmation | Close above prior candle high / below prior candle low |
| Confirmation window | Next 4 completed hourly candles |
| Candidate expiration | Event time + 4 hours, inclusive boundary |
| Maximum event-time separation | 4 hours |
| Pair ranking | weaker vote count, total vote count, time gap, turnover, symbols |
| Maximum simultaneous pairs | 1 |
| Starting NAV per path | 100 USDT |
| Primary per-leg target | 50% NAV |
| Primary gross exposure | 1.0x NAV |
| Inverse-volatility history | 90 completed daily returns |
| Inverse-vol gross cap | 2.0x NAV |
| Entry book maximum age | 10 seconds |
| Maximum cross-leg book skew | 5 seconds |
| Maximum entry notional mismatch | 1.0% |
| Rebalance frequency | Once per newly completed UTC daily candle |
| Rebalance threshold | 20% relative to each leg target |
| Primary fixed take-profit | None |
| Primary fixed maximum holding period | None |
| Primary structural exit | Either leg loses its 5-of-9 directional trend majority |
| Monitoring cadence | Best-effort 5 minutes |
| Entry/exit model | Taker, executable depth walk, both legs all-or-none |

Any parameter change requires a new strategy version, a written reason, updated tests, and a comparison against the frozen v0.1 run.
