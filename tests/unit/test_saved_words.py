from types import SimpleNamespace

import pytest
from scripts.evaluate_saved_words import TimedReplayCapture, published_words, score_saved_words

from local_meeting_ai.domain.entities import AudioFrameBatch, SegmentDraft


def test_presence_of_an_assignment_does_not_count_as_a_correct_speaker():
    ref = ["uno", "dos", "tres", "cuatro"]
    before = score_saved_words(ref, zip(ref, [1, 1, 2, 1], strict=True), 1)
    assert before == {
        "reference_words": 4,
        "recognized_correctly": 4,
        "word_edits": 0,
        "hypothesis_tokens": 4,
        "assigned_tokens": 4,
        "correct_speaker": 3,
        "wrong_speaker": 1,
        "pending_speaker": 0,
    }
    after = score_saved_words(ref, zip(ref, [1] * 4, strict=True), 1)
    assert after["correct_speaker"] == 4
    partial = score_saved_words(ref, [("uno", None), ("dos", 1), ("otro", 1)], 1)
    assert partial["word_edits"] == 2
    assert partial["recognized_correctly"] == 2
    assert (partial["correct_speaker"], partial["pending_speaker"]) == (1, 1)


@pytest.mark.asyncio
async def test_replay_uses_source_frames_and_only_published_suffix_at_chunk_boundaries():
    # Start after a gap so deriving the offset from the window ordinal would fail.
    batch = AudioFrameBatch(bytes(7400), 1000, 1, 500, 4200)
    observed = []
    windows = []

    class SyntheticCapture(TimedReplayCapture):
        async def _transcribe_window(self, pcm, start_frame):
            windows.append((start_frame, len(pcm) // 2))
            words = (
                [(2.7, 3.0, "uno")] if len(windows) == 1 else [(0.7, 1.0, "uno"), (1.0, 1.4, "dos")]
            )
            draft = SegmentDraft(
                0,
                round(words[0][0] * 1000),
                round(words[-1][1] * 1000),
                " ".join(word for _, _, word in words),
                metadata={"words": [{"start": a, "end": b, "word": w} for a, b, w in words]},
            )
            self._commit_live_segments(1, [draft], start_frame=start_frame)

    def receive(_, draft, *, is_final):
        assert not is_final
        observed.extend(published_words(draft, capture.window_start_ms))

    capture = SyntheticCapture(
        backend=SimpleNamespace(drain_frames=lambda: batch),
        transcriptions=SimpleNamespace(append_segment=receive),
        meetings=None,
        import_service=None,
        transcription_service=None,
        preferences=None,
        storage=None,
    )
    await capture._process_available_audio(force=True)
    assert windows == [(500, 3000), (2500, 1700)]
    assert observed == [(3200, 3500, "uno"), (3500, 3900, "dos")]
