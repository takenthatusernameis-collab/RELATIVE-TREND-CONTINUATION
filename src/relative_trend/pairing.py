"""Deterministic, asynchronous long/short candidate pairing."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import inf

from .models import Candidate, CandidatePair

MAX_PAIR_EVENT_GAP_MS = 4 * 60 * 60 * 1000


def select_candidate_pair(
    long_candidates: Sequence[Candidate],
    short_candidates: Sequence[Candidate],
    *,
    now_ms: int,
    current_long_votes: Mapping[str, int] | None = None,
    current_short_votes: Mapping[str, int] | None = None,
    max_event_gap_ms: int = MAX_PAIR_EVENT_GAP_MS,
) -> CandidatePair | None:
    """Return the single best valid pair using the frozen v0.1 tie-break order."""
    if now_ms <= 0 or max_event_gap_ms < 0:
        raise ValueError("invalid pairing timestamp or maximum event gap")

    valid_longs = [
        candidate
        for candidate in long_candidates
        if candidate.direction == "long"
        and candidate.is_valid_at(now_ms)
        and (
            current_long_votes is None
            or current_long_votes.get(candidate.symbol, 0) >= 5
        )
    ]
    valid_shorts = [
        candidate
        for candidate in short_candidates
        if candidate.direction == "short"
        and candidate.is_valid_at(now_ms)
        and (
            current_short_votes is None
            or current_short_votes.get(candidate.symbol, 0) >= 5
        )
    ]

    choices: list[tuple[tuple[object, ...], Candidate, Candidate]] = []
    for long_candidate in valid_longs:
        for short_candidate in valid_shorts:
            if long_candidate.symbol == short_candidate.symbol:
                continue
            gap = abs(
                long_candidate.event_timestamp_ms
                - short_candidate.event_timestamp_ms
            )
            if gap > max_event_gap_ms:
                continue
            if long_candidate.quote_turnover_24h_usdt is None or (
                short_candidate.quote_turnover_24h_usdt is None
            ):
                liquidity_rank = inf
            else:
                liquidity_rank = -min(
                    long_candidate.quote_turnover_24h_usdt,
                    short_candidate.quote_turnover_24h_usdt,
                )
            key = (
                -min(long_candidate.trend_votes, short_candidate.trend_votes),
                -(long_candidate.trend_votes + short_candidate.trend_votes),
                gap,
                liquidity_rank,
                long_candidate.symbol,
                short_candidate.symbol,
            )
            choices.append((key, long_candidate, short_candidate))

    if not choices:
        return None
    _, long_candidate, short_candidate = min(choices, key=lambda row: row[0])
    return CandidatePair(
        long_candidate=long_candidate,
        short_candidate=short_candidate,
        selected_timestamp_ms=now_ms,
    )


def discard_expired_candidates(
    candidates: Sequence[Candidate],
    *,
    now_ms: int,
) -> tuple[list[Candidate], list[Candidate]]:
    """Return (still valid, expired) without modifying the input sequence."""
    active: list[Candidate] = []
    expired: list[Candidate] = []
    for candidate in candidates:
        if now_ms <= candidate.expiry_timestamp_ms:
            active.append(candidate)
        else:
            expired.append(candidate)
    return active, expired
