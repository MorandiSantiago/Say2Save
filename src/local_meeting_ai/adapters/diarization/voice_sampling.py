"""Bounded, distributed sampling and conservative cosine voice matching."""
from __future__ import annotations

import importlib
import math
from typing import Any

from local_meeting_ai.domain.diarization import exclusive_ranges as exclusive_ranges
from local_meeting_ai.domain.voice_samples import MAX_GROUPED_MS, MIN_TURN_MS, TURN_TRIM_MS

DEFAULT_MATCH_THRESHOLD = 0.72
FRAGMENT_VOTE_THRESHOLD = 0.67
INITIAL_FRAGMENTS = 5
MAX_FRAGMENTS = 10
FRAGMENT_MS = 6000
MIN_FRAGMENT_MS = 1500


def conversation_windows(
    ranges: list[tuple[int, int]], duration_ms: int,
) -> list[list[tuple[int, int]]]:
    """Distribute short exclusive turns across disjoint votes, before PCM trimming."""
    turns = []
    total = 0
    for start, end in ranges:
        end = min(end, duration_ms)
        if end - start <= MIN_TURN_MS:
            continue
        length = end - start - 2 * TURN_TRIM_MS
        total += length
        if length >= FRAGMENT_MS or total > MAX_GROUPED_MS:
            return []
        turns.append((start, end))
    # Leave sparse groups and continuous speech to the existing sampler.
    if total < FRAGMENT_MS:
        return []
    count = max(2, math.ceil(total / 8000))
    windows = [turns[i::count] for i in range(count)]
    for window in windows:
        length = sum(end - start - 2 * TURN_TRIM_MS for start, end in window)
        if len(window) < 2 or not MIN_FRAGMENT_MS <= length <= 10_000:
            return []
    return windows


def sample_ranges(
    ranges: list[tuple[int, int]], duration_ms: int, *, turn_boundaries: bool = True,
) -> list[tuple[int, int]]:
    candidates: list[tuple[int, int]] = []
    extra: list[tuple[int, int]] = []
    short = []
    for start, end in ranges:
        start, end = max(0, start), min(duration_ms, end)
        if turn_boundaries:
            if end - start < 9200:
                length = min(FRAGMENT_MS, end - start - 200)
                if length >= MIN_FRAGMENT_MS:
                    middle = (start + end) // 2
                    short.append((middle - length // 2, middle - length // 2 + length))
                continue
            start, end = start + 3000, end - 200
        first = True
        for offset in range(start, end, FRAGMENT_MS):
            stop = min(end, offset + FRAGMENT_MS)
            if stop - offset >= MIN_FRAGMENT_MS:
                (candidates if first or not turn_boundaries else extra).append((offset, stop))
                first = False
    # Prefer distinct long interventions. Add interior windows if there are too
    # few; short centered turns are the last resort, never shifted past their end.
    if len(candidates) < INITIAL_FRAGMENTS:
        candidates.extend(extra)
    if len(candidates) < INITIAL_FRAGMENTS:
        candidates.extend(short)
    candidates.sort()
    if not candidates:
        return []
    # Five evenly distributed windows first; expansion fills the largest gaps.
    selected = sorted({round(i * (len(candidates) - 1) / 4) for i in range(5)})
    remaining = set(range(len(candidates))) - set(selected)
    while remaining and len(selected) < MAX_FRAGMENTS:
        index = max(sorted(remaining), key=lambda i: min(abs(i - j) for j in selected))
        selected.append(index)
        remaining.remove(index)
    return [candidates[index] for index in selected]


def unit_vector(value: Any) -> Any | None:
    np = importlib.import_module("numpy")
    vector = np.asarray(value, dtype=np.float32)
    if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
        return None
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 1e-8 else None


def centroid(vectors: list[Any]) -> Any | None:
    np = importlib.import_module("numpy")
    return unit_vector(np.mean(vectors, axis=0)) if vectors else None


def identify(vectors: list[Any], profiles: list[Any], threshold: float) -> tuple[int | None, bool]:
    """Require cosine threshold, separation from runner-up and fragment agreement."""
    np = importlib.import_module("numpy")
    query = centroid(vectors)
    if query is None or not profiles:
        return None, False
    matrix = np.stack(profiles)
    scores = matrix @ query
    winner = int(np.argmax(scores))
    best = float(scores[winner])
    gap = best - float(np.partition(scores, -2)[-2]) if len(profiles) > 1 else 1.0
    per_fragment = np.stack(vectors) @ matrix.T
    # Short fragments vary more than the centroid. Preserve explicit custom thresholds.
    vote_threshold = FRAGMENT_VOTE_THRESHOLD if threshold == DEFAULT_MATCH_THRESHOLD else threshold
    votes = sum(int(np.argmax(row)) == winner and float(row[winner]) >= vote_threshold
                for row in per_fragment)
    accepted = best >= threshold and gap >= 0.04 and votes >= math.ceil(len(vectors) * 0.6)
    return (winner if accepted else None), (not accepted and best >= threshold - 0.1)
