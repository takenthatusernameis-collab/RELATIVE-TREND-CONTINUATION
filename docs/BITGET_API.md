# Bitget API, data quality and history policy

## Public-only endpoints

Base host: https://api.bitget.com

The current integration is intended to use Bitget's documented public market endpoints. No API key, signature, private wallet/position endpoint, or order endpoint is required.

| Purpose | Endpoint | Required parameters / notes |
|---|---|---|
| Contract catalogue and specs | GET /api/v2/mix/market/contracts | productType; request USDT-FUTURES, COIN-FUTURES and USDC-FUTURES separately |
| All tickers | GET /api/v2/mix/market/tickers | productType; one bulk response for the full selected category |
| Executable order book | GET /api/v3/market/orderbook | category=USDT-FUTURES, symbol, limit up to 1000; response fields a (asks), b (bids), ts |
| Historical OHLCV | GET /api/v2/mix/market/history-candles | symbol, productType, granularity, startTime, endTime, limit up to 200 |
| Current funding rate | GET /api/v3/market/current-fund-rate | category and/or symbol; returns fundingRate, fundingRateInterval and nextUpdate |
| Historical settled funding | GET /api/v3/market/history-fund-rate | category and symbol; only latest 90 days, cursor pagination up to 100 records/page |

Official documentation:
- Contract config and classic futures market: https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market
- Current instruments, ticker and market data: https://www.bitget.com/docs/catalog/market/market-data
- Current and historical funding: https://www.bitget.com/docs/catalog/market/derivatives

## Catalogue interpretation

The contract configuration endpoint returns symbol, baseCoin, quoteCoin, symbolType, symbolStatus, minTradeNum, sizeMultiplier, minTradeUSDT, maxMarketOrderQty, pricePlace, volumePlace, makerFeeRate, takerFeeRate and fundInterval where supplied.

Use symbolType to distinguish perpetual from delivery. Use symbolStatus to identify trading restrictions. Do not infer perpetual status from a symbol name. Persist every returned row before filtering and preserve excluded rows with reasons.

The initial trading portfolio accepts only USDT-FUTURES, perpetual, normal-status, USDT-quoted contracts. COIN-FUTURES and USDC-FUTURES are inventoried but not traded until the accounting layer supports their collateral and settlement currencies correctly.

## Candles and pagination

For the daily trend model, request 1Dutc candles so the daily decision boundary is explicitly UTC. For the pullback model request 1H candles. Only candles whose close time is at or before the captured exchange/server time may enter a signal calculation.

The V2 historical candle endpoint returns at most 200 records per request and limits the queried start/end range to 90 days. The history collector must therefore:
1. split a longer daily history into exact non-overlapping 90-day windows;
2. paginate within each window, up to 200 rows per request;
3. use exact candle-aligned millisecond boundaries;
4. sort results by timestamp and deduplicate by symbol/interval/open timestamp;
5. verify expected interval spacing and retain explicit gaps;
6. store the request parameters, retrieval time, raw-response hash and response count.

Bitget warns that an endTime even one millisecond beyond a candle boundary can cause an extra earlier candle to be returned. Boundary handling must be tested. Never treat duplicate boundary rows as independent observations.

The 360-day Donchian model uses all available completed daily candles from the contract's first available listing history so its state can be replayed chronologically. The hourly pullback z-score uses 2,160 prior completed hourly returns. If the source cannot supply the entire required history, the affected model remains unready and the symbol cannot produce a trade candidate.

## Funding history

Bitget documents that history-fund-rate returns the most recent 90 days. It returns settlement timestamps and the actual settled rate. The settlement interval varies by pair; current-fund-rate exposes fundingRateInterval and nextUpdate, and contract metadata exposes fundInterval.

Rules:
- Persist funding history before the first paper entry for a symbol where available, but never invent funding before the API's historical coverage.
- For every open position, poll/refresh settled funding history and persist newly observed fundingRateTimestamp records exactly once.
- Deduplicate by (symbol, fundingRateTimestamp).
- Apply cash flow only to settled records with timestamps within the open-position interval.
- A current or next funding rate is not a realized funding payment.
- If the settlement-time notional/mark cannot be reconstructed, record the funding record and mark its USDT cash-flow valuation incomplete; do not silently omit it or estimate a favorable mark.

Historical price data may extend farther back than historical funding. Results older than the funding-history horizon must show funding as unavailable and must not be presented as complete net-of-funding perpetual returns.

## Depth and execution

The current adapter uses Bitget V3 `/api/v3/market/orderbook` with `category=USDT-FUTURES`, `symbol` and `limit=1000`. The response has ask array `a`, bid array `b`, and exchange timestamp `ts`; each level is `[price, quantity]`. Ask levels are walked for a simulated buy; bid levels are walked for a simulated sell.

### USDT-FUTURES quantity-unit interpretation

The V3 order-book response schema labels the second level field only as `quantity`; it does not explicitly state the unit. This repository maps USDT-FUTURES book sizes to base-coin quantity on a documented cross-endpoint consistency basis:

- Bitget's V3 order-management documentation states USDT/USDC-Futures order `qty` is measured in base coin.
- Bitget's V3 public-fills documentation states `size` is in base coin for all categories other than COIN-FUTURES.
- This is consistent with the V3 futures contract metadata that expresses futures minimum/maximum order quantities in base coin and provides quantity increments.

The mapping is therefore a reasoned adapter inference aligned with how the same futures matching engine expresses order and fill quantities, not a literal unit label on the order-book response. The code and preflight output explicitly preserve this distinction. Do not apply this mapping to COIN-FUTURES; that category uses quote-coin trade/order sizes in the relevant API definitions.

The adapter must still enforce the returned contract's base-coin `minTradeNum`, `sizeMultiplier` and `maxMarketOrderQty`, as well as `minTradeUSDT` where supplied. It must not introduce a hardcoded contract multiplier. Every live public sample must be checked for positive, correctly sorted, non-crossed depth. If a future API schema or observed cross-check contradicts the inference, block fills until the mapping is resolved.

The execution adapter should:
- request the deepest available public book;
- preserve the Bitget source timestamp and local response-receive timestamp;
- accept no more than 10 seconds of age and no more than 5 seconds of exchange-clock lead relative to local receipt; reject older or further future-dated books;
- reject crossed, empty, nonpositive or incorrectly ordered books;
- quantize quantity down to sizeMultiplier;
- enforce minTradeNum, minTradeUSDT and maxMarketOrderQty;
- walk the book to compute full-fill VWAP and shortfall versus the same snapshot's midpoint;
- block a pair unless both legs are fully fillable, their timestamps are sufficiently close, and actual entry notionals match within the strategy tolerance.

A mid-price or ticker last-price is not a fill price. No fixed assumed slippage value may replace executable depth in the live paper path.

## Rate limits and resilience

The cited public market endpoints document a 20 requests/second/IP limit. The collector should use a lower configurable global rate, serialize or centrally coordinate requests, retry transient transport errors and HTTP 429/5xx with bounded exponential backoff and jitter, and respect Retry-After when supplied. Never start multiple concurrent workflows that independently consume the same IP rate budget.

Every request record should include endpoint, symbol/product, parameters, local request/receive timestamps, exchange timestamp when provided, latency, HTTP status, Bitget response code, retry count and error reason.

Do not confuse an API success response with complete universe coverage. A successful response must still pass pagination, duplicate, timestamp and schema checks.

## Source and implementation constraints

The API adapter is public-read-only. Public endpoint changes must be tested in preflight fixtures before they can affect the paper portfolio. Keep exchange parsing at the adapter boundary; strategy code consumes normalized typed models, not raw Bitget JSON. A failed parse is a visible data-quality incident, not an empty list.
