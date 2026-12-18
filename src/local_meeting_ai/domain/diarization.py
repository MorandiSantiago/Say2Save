from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from local_meeting_ai.domain.entities import DiarizationSegment, TranscriptSegment


def exclusive_ranges(
    turns: Sequence[DiarizationSegment], *, overlaps: list[tuple[int, int]] | None = None,
) -> dict[int, list[tuple[int, int]]]:
    """Return the ranges where exactly one group is speaking."""
    events: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for turn in turns:
        start, end = max(0, turn.start_ms), turn.end_ms
        if end > start:
            events[start].append((turn.speaker, 1))
            events[end].append((turn.speaker, -1))
    active: dict[int, int] = {}
    result: dict[int, list[tuple[int, int]]] = defaultdict(list)
    previous = 0
    for instant, changes in sorted(events.items()):
        if instant > previous and len(active) == 1:
            ranges = result[next(iter(active))]
            if ranges and ranges[-1][1] == previous:
                ranges[-1] = (ranges[-1][0], instant)
            else:
                ranges.append((previous, instant))
        if overlaps is not None and instant > previous and len(active) > 1:
            overlaps.append((previous, instant))
        for speaker, delta in changes:
            count = active.get(speaker, 0) + delta
            if count:
                active[speaker] = count
            else:
                active.pop(speaker, None)
        previous = instant
    return dict(result)


@dataclass(frozen=True, slots=True)
class AttributedRun:
    speaker: int | None
    start_ms: int
    end_ms: int
    text: str
    words: list[dict[str, Any]]


class SpeakerTimeline:
    def __init__(self, turns: Sequence[DiarizationSegment]) -> None:
        self.overlaps: list[tuple[int, int]] = []
        self.ranges = sorted(
            (start, end, speaker)
            for speaker, ranges in exclusive_ranges(turns, overlaps=self.overlaps).items()
            for start, end in ranges
        )
        self.overlap_ends = [end for _, end in self.overlaps]
        self.ends = [end for _, end, _ in self.ranges]

    def _word_speaker(self, start_ms: int, end_ms: int) -> int | None:
        covered: dict[int, int] = defaultdict(int)
        index = bisect_right(self.ends, start_ms)
        while index < len(self.ranges):
            start, end, speaker = self.ranges[index]
            if start >= end_ms:
                break
            covered[speaker] += min(end, end_ms) - max(start, start_ms)
            if 2 * covered[speaker] > end_ms - start_ms:
                return speaker
            index += 1
        # A word timestamp can include the pause before speech resumes. Only
        # recover its label if a single voice continues beyond the word.
        duration = end_ms - start_ms
        if len(covered) == 1 and duration <= 1500:
            speaker, speech_ms = next(iter(covered.items()))
            overlap = bisect_right(self.overlap_ends, start_ms)
            if overlap < len(self.overlaps) and self.overlaps[overlap][0] < end_ms:
                return None
            if (speech_ms >= 80 and speech_ms * 100 >= duration * 15
                    and self.ranges[index - 1][1] >= end_ms + 200):
                return speaker
        return None

    def attribute(self, segment: TranscriptSegment) -> list[AttributedRun] | None:
        """Use word timing when it still describes the entire saved segment."""
        words = segment.metadata.get("words") if segment.is_final else None
        if not isinstance(words, list) or not words:
            return None
        times: list[tuple[int, int]] = []
        pieces: list[str] = []
        previous = segment.start_ms
        for word in words:
            if not isinstance(word, dict) or not isinstance(piece := word.get("word"), str):
                return None
            seconds = (word.get("start"), word.get("end"))
            if not piece.strip() or not all(
                isinstance(value, (float, int)) and 0 <= value <= (segment.end_ms + 1) / 1000
                for value in seconds
            ):
                return None
            start, end = (round(value * 1000) for value in seconds)
            if start < segment.start_ms - 1:
                return None
            start, end = max(segment.start_ms, start), min(segment.end_ms, end)
            if start < previous or end <= start:
                return None
            times.append((start, end))
            pieces.append(piece)
            previous = end

        joined = "".join(pieces)
        if joined.strip() != segment.text.strip():
            return None
        # Translate offsets in the engine's words to the saved text's whitespace.
        offset = ((len(segment.text) - len(segment.text.lstrip()))
                  - (len(joined) - len(joined.lstrip())))
        runs: list[AttributedRun] = []
        word_index = text_index = 0
        labels = (self._word_speaker(start, end) for start, end in times)
        for speaker, group in groupby(labels):
            stop = word_index + sum(1 for _ in group)
            next_text_index = text_index + sum(len(piece) for piece in pieces[word_index:stop])
            last = stop == len(words)
            runs.append(AttributedRun(
                speaker,
                times[word_index][0] if runs else segment.start_ms,
                segment.end_ms if last else times[stop - 1][1],
                segment.text[text_index + offset if runs else 0:
                             len(segment.text) if last else next_text_index + offset],
                words[word_index:stop],
            ))
            word_index, text_index = stop, next_text_index
        return runs
