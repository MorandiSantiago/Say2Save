from __future__ import annotations

from collections.abc import Sequence

from local_meeting_ai.domain.entities import SpeakerTurn, TranscriptSegment


def speaker_audio_ranges(
    turns: Sequence[SpeakerTurn], segments: Sequence[TranscriptSegment], speaker_id: int,
) -> list[tuple[int, int]]:
    """Apply manual block assignments to the playback ranges without modifying the turns."""
    ranges = [(turn.start_ms, turn.end_ms) for turn in turns]
    manual = sorted(
        (segment for segment in segments if segment.metadata.get("speaker_manual")
         and segment.start_ms < segment.end_ms),
        key=lambda segment: segment.start_ms,
    )
    if not manual:
        return ranges
    ranges.extend((s.start_ms, s.end_ms) for s in manual if s.speaker_id == speaker_id)
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))

    # Unassigned blocks and conflicting manual labels take precedence over a turn.
    excluded = [(s.start_ms, s.end_ms) for s in manual if s.speaker_id != speaker_id]
    output: list[tuple[int, int]] = []
    first = 0
    for start, end in merged:
        while first < len(excluded) and excluded[first][1] <= start:
            first += 1
        index = first
        while index < len(excluded) and excluded[index][0] < end:
            cut_start, cut_end = excluded[index]
            if cut_start > start:
                output.append((start, cut_start))
            start = max(start, cut_end)
            index += 1
            if start >= end:
                break
        if start < end:
            output.append((start, end))
    return output
