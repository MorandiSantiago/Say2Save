"""Score the local transcription benchmark. These functions need only synthetic tokens and times."""

from __future__ import annotations

import re
import unicodedata

from local_meeting_ai.application.capture_service import LiveCaptureService
from local_meeting_ai.domain.entities import SegmentDraft


def tokens(value):
    value = "".join(
        c for c in unicodedata.normalize("NFD", value.lower()) if not unicodedata.combining(c)
    )
    numbers = {"10": "diez", "15": "quince"}
    return [numbers.get(w, w) for w in re.findall(r"[a-z0-9]+", value)]


def alignment(ref, hyp):
    n, m = len(ref), len(hyp)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(
                d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1])
            )
    pairs = []
    i, j = n, m
    while i and j:
        if ref[i - 1] == hyp[j - 1] and d[i][j] == d[i - 1][j - 1]:
            pairs.append(j - 1)
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j - 1] + 1:
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    return d[n][m], pairs


def score_saved_words(reference, words, expected_speaker):
    """Score one annotated, single-speaker interval; ASR errors stay in the WER."""
    if expected_speaker is None or not reference:
        raise ValueError("An independent speaker and text reference are required")
    hypothesis = [(token, speaker) for word, speaker in words for token in tokens(word)]
    edits, matched = alignment(reference, [token for token, _ in hypothesis])
    labels = [hypothesis[index][1] for index in matched]
    return {
        "reference_words": len(reference),
        "recognized_correctly": len(labels),
        "word_edits": edits,
        "hypothesis_tokens": len(hypothesis),
        "assigned_tokens": sum(label is not None for _, label in hypothesis),
        "correct_speaker": labels.count(expected_speaker),
        "wrong_speaker": sum(label is not None and label != expected_speaker for label in labels),
        "pending_speaker": labels.count(None),
    }


class TimedReplayCapture(LiveCaptureService):
    """Expose the actual source offset while the benchmark receives a publication."""

    window_start_ms: int

    def _commit_live_segments(
        self,
        transcription_id: int,
        segments: list[SegmentDraft],
        *,
        start_frame: int,
    ) -> None:
        self.window_start_ms = round(1000 * start_frame / self._live_sample_rate)
        super()._commit_live_segments(transcription_id, segments, start_frame=start_frame)


def published_words(draft: SegmentDraft, window_start_ms: int) -> list[tuple[int, int, str]]:
    """Use the suffix actually published after live prefix deduplication."""
    timed = [
        (
            window_start_ms + round(word["start"] * 1000),
            window_start_ms + round(word["end"] * 1000),
            token,
        )
        for word in (draft.metadata or {}).get("words") or ()
        for token in tokens(word["word"])
    ]
    kept = tokens(draft.text)
    if not kept:
        return []
    suffix = timed[-len(kept) :]
    if [word for _, _, word in suffix] != kept:
        raise ValueError("Published text does not match the timed word suffix")
    return suffix
