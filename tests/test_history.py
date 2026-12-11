from relative_trend.history import (
    DAILY_PAGE_CANDLES,
    DAY_MS,
    HOUR_MS,
    HOURLY_PAGE_CANDLES,
    _group_missing,
    extract_listing_timestamp_ms,
    latest_completed_open,
    split_candle_ranges,
)


def test_latest_completed_open_never_uses_current_incomplete_candle():
    assert latest_completed_open(10 * HOUR_MS + 23, HOUR_MS) == 9 * HOUR_MS
    assert latest_completed_open(10 * DAY_MS + 1, DAY_MS) == 9 * DAY_MS
    # At the exact boundary, the candle that just closed is the latest usable bar.
    assert latest_completed_open(10 * HOUR_MS, HOUR_MS) == 9 * HOUR_MS
    assert latest_completed_open(10 * DAY_MS, DAY_MS) == 9 * DAY_MS


def test_history_ranges_are_aligned_non_overlapping_and_bounded():
    start = 100 * HOUR_MS
    end = start + 401 * HOUR_MS
    ranges = split_candle_ranges(
        start, end, interval_ms=HOUR_MS, max_candles=HOURLY_PAGE_CANDLES
    )
    assert ranges == [
        (start, start + 180 * HOUR_MS),
        (start + 180 * HOUR_MS, start + 360 * HOUR_MS),
        (start + 360 * HOUR_MS, end),
    ]
    assert all((right - left) // HOUR_MS <= HOURLY_PAGE_CANDLES
               for left, right in ranges)
    assert ranges[0][1] == ranges[1][0]


def test_daily_page_span_is_smaller_than_exchange_ninety_day_limit():
    ranges = split_candle_ranges(
        DAY_MS, DAY_MS + 361 * DAY_MS,
        interval_ms=DAY_MS, max_candles=DAILY_PAGE_CANDLES,
    )
    assert len(ranges) == 5
    assert max((end - start) // DAY_MS for start, end in ranges) <= 80


def test_missing_candles_are_grouped_without_gaps_or_overlap():
    missing = [1 * HOUR_MS, 2 * HOUR_MS, 3 * HOUR_MS, 8 * HOUR_MS, 9 * HOUR_MS]
    assert _group_missing(missing, HOUR_MS, 3) == [
        (HOUR_MS, 3 * HOUR_MS),
        (8 * HOUR_MS, 9 * HOUR_MS),
    ]


def test_missing_groups_respect_page_size():
    missing = [n * DAY_MS for n in range(1, 84)]
    grouped = _group_missing(missing, DAY_MS, 80)
    assert len(grouped) == 2
    assert (grouped[0][1] - grouped[0][0]) // DAY_MS + 1 == 80
    assert (grouped[1][1] - grouped[1][0]) // DAY_MS + 1 == 3


def test_listing_timestamp_accepts_seconds_or_milliseconds_only():
    assert extract_listing_timestamp_ms({"launchTime": "1700000000"}) == 1_700_000_000_000
    assert extract_listing_timestamp_ms({"launchTime": "1700000000000"}) == 1_700_000_000_000
    assert extract_listing_timestamp_ms({"launchTime": "bad"}) is None
    assert extract_listing_timestamp_ms({"unverifiedField": "1700000000000"}) is None
