from __future__ import annotations

import numpy as np
import pytest

from local_meeting_ai.adapters.diarization.voice_sampling import identify
from local_meeting_ai.domain.diarization import SpeakerTimeline
from local_meeting_ai.domain.entities import DiarizationSegment, TranscriptSegment


def symmetric_pair(score):
    off = np.sqrt(1 - score**2)
    return [np.array([score, off]), np.array([score, -off])]


def test_fragment_votes_do_not_relax_centroid_margin_or_custom_threshold():
    profile = np.array([1.0, 0.0])
    pair = symmetric_pair(0.67)
    assert identify(pair, [profile], 0.72)[0] == 0
    assert identify(symmetric_pair(0.669), [profile], 0.72)[0] is None
    assert identify([pair[0]] * 4, [profile], 0.72)[0] is None
    assert identify(pair, [profile, symmetric_pair(0.98)[0]], 0.72)[0] is None
    assert identify(pair, [profile], 0.8)[0] is None


def test_three_of_five_votes_and_four_of_six_are_required():
    profile = np.array([1.0, 0.0])
    good, bad = symmetric_pair(0.69), symmetric_pair(0.62)
    assert identify(good + bad + [profile], [profile], 0.72)[0] == 0
    assert identify(good + bad + [profile, bad[0]], [profile], 0.72)[0] is None
    assert identify(good + good + bad, [profile], 0.72)[0] == 0


@pytest.mark.parametrize(("turns", "expected"), [
    ([(250, 1500, 0)], 0),  # exactly half the word, then the same voice continues
    ([(400, 1500, 2)], 2),
    ([(0, 90, 1), (400, 1500, 1)], 1),
    ([(0, 90, 1), (400, 1500, 2)], None),
    ([(300, 1500, 1), (300, 360, 2)], None),
    ([(450, 1500, 1)], None),
    ([(300, 520, 1)], None),
    ([(510, 1500, 1)], None),
    ([(0, 400, 0), (400, 1500, 1)], 0),  # existing majority still wins
])
def test_word_boundary_requires_one_continuing_voice(turns, expected):
    timeline = SpeakerTimeline([DiarizationSegment(*turn) for turn in turns])
    assert timeline._word_speaker(0, 500) == expected


def test_recovered_word_stays_in_the_same_run_without_changing_text():
    words = [{"start": 0, "end": 0.5, "word": " Una"},
             {"start": 0.5, "end": 1.0, "word": " prueba."}]
    segment = TranscriptSegment(1, 1, 0, 0, 1000, "Una prueba.", None, None, True, {"words": words})
    runs = SpeakerTimeline([DiarizationSegment(400, 1200, 1)]).attribute(segment)
    assert runs and len(runs) == 1
    assert runs[0].speaker == 1 and runs[0].text == segment.text
    assert runs[0].words == words and (runs[0].start_ms, runs[0].end_ms) == (0, 1000)
