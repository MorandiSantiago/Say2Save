from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from local_meeting_ai.domain.entities import SpeakerTurn, TranscriptSegment


def speaker_turn_text(
    segments: Sequence[TranscriptSegment],
    turns: Sequence[SpeakerTurn],
    *,
    speaker_id: int | None = None,
) -> list[tuple[int, str]]:
    """Return manual corrections and text clipped to the remaining diarized turns.

    Word timestamps are used when available so a turn that starts or ends in the
    middle of a transcription segment only receives the words actually spoken in
    that audio range. Segment-level speaker assignment remains the fallback for
    older transcriptions without word timestamps.
    """
    speaker_ids = {speaker_id} if speaker_id is not None else {turn.speaker_id for turn in turns}
    fragments: list[tuple[int, str]] = [
        (segment.start_ms, segment.text.strip())
        for segment in segments
        if segment.metadata.get("speaker_manual")
        and segment.speaker_id in speaker_ids
        and segment.text.strip()
    ]
    # A manually inserted block can fall between two automatic pieces of one turn.
    interleave_manual = bool(fragments)
    ordered_segments = sorted(
        (segment for segment in segments if not segment.metadata.get("speaker_manual")),
        key=lambda segment: segment.start_ms,
    )
    for turn in sorted(turns, key=lambda item: item.start_ms):
        pieces: list[str] = []
        for segment in ordered_segments:
            if segment.end_ms <= turn.start_ms:
                continue
            if segment.start_ms >= turn.end_ms:
                break
            piece = ""
            raw_words = segment.metadata.get("words")
            if isinstance(raw_words, list) and raw_words:
                piece = "".join(
                    str(word.get("word", ""))
                    for word in raw_words
                    if isinstance(word, dict) and _word_overlaps(word, turn)
                ).strip()
            elif segment.speaker_id == turn.speaker_id and segment.text.strip():
                piece = segment.text.strip()
            if piece:
                if interleave_manual:
                    fragments.append((max(turn.start_ms, segment.start_ms), piece))
                else:
                    pieces.append(piece)
        text = " ".join(pieces).strip()
        if text:
            fragments.append((turn.start_ms, text))
    return sorted(fragments, key=lambda fragment: fragment[0])


def _word_overlaps(word: dict[str, Any], turn: SpeakerTurn) -> bool:
    try:
        start_ms = float(word["start"]) * 1000
        end_ms = float(word["end"]) * 1000
    except (KeyError, TypeError, ValueError):
        return False
    return end_ms > turn.start_ms and start_ms < turn.end_ms
