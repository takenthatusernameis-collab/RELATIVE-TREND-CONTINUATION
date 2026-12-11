# Next agent task — Stage 3: full-universe Bitget history ingestion

**Repository:** takenthatusernameis-collab/RELATIVE-TREND-CONTINUATION  
**Branch:** main  
**Strategy version:** v0.1 (frozen)  
**Objective:** implement an incremental, resumable, public-read-only historical candle collector and per-symbol source manifests for every eligible Bitget USDT-FUTURES perpetual. This is a data-pipeline task only.

## Mission

Build and validate the point-in-time-capable OHLCV history acquisition layer for the complete eligible universe. The last verified catalogue contains 926 active, normal-status, USDT-margined perpetual contracts. Do not cap the universe at 256, Top-N, or a hand-picked sample. New contracts must remain inventoried as soon as the catalogue reports them, even when they are not yet warm enough to produce signals.

The existing BitgetPublicClient, universe classifier, strategy models and frozen v0.1 specification are the starting point. Reuse the current API adapter unless an official API verification demonstrates that it is incorrect. Keep Bitget response parsing at the adapter boundary.

## Required data

For every currently eligible contract:

1. Daily UTC candles from the earliest official history available, or at least enough history to replay the 360-day Donchian state causally. A first 360-day breakout decision requires 360 prior completed closes plus the current completed close: **361 completed 1Dutc candles**.
2. Hourly candles for the 90-day pullback z-score and crossing detection. The signal implementation uses 2,160 prior completed hourly returns, a latest return, and a previous-bar z-score for threshold crossing. Retain at least **2,163 completed 1H candles** to calculate both current and previous z-scores without shortening the baseline.
3. Full contract catalogue snapshots with symbol identity, status, settlement and quantity/fee metadata as returned. Preserve every row and its exclusion or readiness reason.
4. Funding records are not a substitute for candles and must stay a separate data stream. Bitget's official v3 historical funding endpoint covers only the latest 90 days. Never fabricate older settled funding; longer live-paper capture is prospective.

## Official Bitget API constraints

The current classic futures history endpoint is:

GET /api/v2/mix/market/history-candles

Parameters:
- productType=USDT-FUTURES
- granularity=1H or 1Dutc
- symbol
- startTime and endTime in Unix milliseconds
- limit no greater than 200

Each history request is limited to a maximum 90-day time range and a maximum 200 returned candles. The endpoint returns completed K-lines only. Round boundaries to the interval. Bitget warns that an endTime even one millisecond beyond a candle boundary may cause an extra earlier candle to be returned. Deduplicate by (product_type, symbol, granularity, open_timestamp_ms) and never treat an overlapping boundary row as a second observation.

The official API documents 20 requests/second/IP for this history endpoint. Keep a single configurable global collector rate below the limit, use bounded exponential backoff and jitter for 429/5xx/transient failures, and do not let separate jobs or worker processes independently exceed the shared IP budget.

Official docs: https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market

## Implementation requirements

### A. Resumable collection
- Build exact non-overlapping 90-day windows, then page through each window to completion. Do not assume one request covers a window.
- Maintain a durable cursor per (symbol, interval, window) so a failed run resumes rather than restarts or marks a partial series complete.
- Use deterministic batching over all eligible symbols. A time-limited GitHub runner must stop cleanly at a batch boundary and persist progress.
- Enforce one serialized writer for canonical state. Do not introduce a concurrent scheduled paper cycle.
- Make the collector idempotent: rerunning an already-collected window must not duplicate candles or corrupt manifests.

### B. Data integrity
- Parse timestamps as integer milliseconds and prices/volumes as finite positive/nonnegative decimals or lossless source strings before normalization.
- Reject non-object API rows, malformed candle rows, duplicate timestamps with conflicting values, out-of-order page boundaries and invalid OHLC.
- Verify UTC daily alignment and exact hourly spacing.
- Record every missing interval as a gap. Do not forward-fill, fabricate, interpolate or silently drop gaps.
- Distinguish an empty response for a newly listed contract from an API/schema failure.
- Preserve raw response bytes or a canonical raw-response hash and the request parameters used to obtain each page.

### C. Source manifests and readiness
Create a manifest for every symbol and interval with at least:
- native symbol and product type;
- earliest/latest candle timestamps;
- candle count and expected count;
- duplicate and gap counts, plus examples;
- query-window/page count and response hashes;
- last successful retrieval timestamp;
- data-quality result and the reason for any failure or incompleteness;
- current readiness state.

Readiness must be explicit and separate:
- INVENTORIED
- HISTORY_PENDING
- HISTORY_PARTIAL
- HISTORY_READY
- SIGNAL_READY
- EXECUTION_READY
- EXCLUDED_WITH_REASON

A symbol is SIGNAL_READY only when its required 1H and 1Dutc warm-up and timestamp-quality checks pass. Never lower the 2,160-return, 360-day model or 5-of-9 thresholds to make a new listing appear ready. EXECUTION_READY remains blocked until the Bitget merge-depth quantity-unit ambiguity is resolved in a separately reviewed task.

### D. Storage and reporting
- Use a compact durable local store (SQLite is the default unless an evidence-backed reason justifies another format).
- Keep source code and human-readable reports on main; persist large canonical market history and resumable cursor state on a dedicated data/state branch or another documented durable store. Do not commit thousands of raw page files individually.
- Publish a coverage summary with counts for the full catalogue, eligible USDT perpetuals, each readiness state, history gaps, and last collection freshness.
- Keep per-symbol failures visible. A failed symbol must not stop successful symbols from being committed, but must not be reported as ready.
- Update STATUS.md and the implementation plan with observed counts, actual workflow IDs, source commit and checkpoint hashes.

### E. Validation
Add deterministic fixture tests for:
- page boundaries and overlapping candle rows;
- a full 90-day window requiring multiple pages;
- interval alignment and UTC daily bars;
- gaps, duplicates, conflicting duplicate values and malformed records;
- a failed page followed by exact resume;
- newly listed instruments with insufficient history;
- idempotent reruns and checkpoint recovery;
- full-universe batching with no arbitrary symbol cap;
- rate limiting/backoff behavior using mocked time/network.

The pipeline must run on all eligible symbols without a hardcoded maximum symbol count. It must not issue orders, create paper positions, infer profitability or generate historical execution fills.

## Explicit non-goals

Do not:
- change the frozen v0.1 signal parameters;
- change the existing Quantitative Finance Research or Trend Quality repositories;
- change any automation schedule in those repositories;
- activate a five-minute paper-trading workflow;
- create live or testnet orders, credentials, or account calls;
- treat current funding rates as realized cash flows;
- infer historic order-book depth/slippage from OHLCV;
- claim the strategy works before the controlled evaluation stage.

## Acceptance criteria

Stage 3 is complete only when:
1. All 926 currently eligible USDT perpetuals have a persistent inventory/readiness record.
2. Every eligible symbol has either a complete, validated warm-up dataset or a visible per-symbol failure/insufficient-history status.
3. Every candle request page and every 90-day window is accounted for in a source manifest.
4. Repeated and interrupted runs are idempotent and resumable.
5. CI passes all existing and new tests.
6. A full-universe coverage report, data-store checkpoint and GitHub Actions evidence artifact are linked from STATUS.md.
7. The paper runner remains disabled.

After Stage 3 passes, the next task is to verify the Bitget merge-depth quantity convention and contract-unit mapping with official documentation plus a documented live-data cross-check. Only after that verification should the next agent implement the durable event-sourced paper ledger and portfolio engine described in docs/IMPLEMENTATION_PLAN.md.
