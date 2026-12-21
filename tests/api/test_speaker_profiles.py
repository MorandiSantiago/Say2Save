import asyncio
import io
import shutil
import subprocess
import time
import wave
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from local_meeting_ai.api.routes import export_meeting_audio, export_speaker_audio
from local_meeting_ai.domain.entities import DiarizationSegment, SegmentDraft, SummaryResult
from local_meeting_ai.domain.enums import SourceType
from local_meeting_ai.domain.errors import ValidationError
from local_meeting_ai.infrastructure.ffmpeg import FFmpegClient
from local_meeting_ai.infrastructure.voiceprint_cache import voiceprint_cache_path


def test_microphone_sample_requires_local_origin_and_consent(client):
    endpoint = "/api/speaker-profiles"
    files = {"file": ("voice.webm", b"synthetic fixture", "audio/webm")}
    assert client.post(endpoint, data={"name": "Test voice"}, files=files).status_code == 403
    assert client.post(
        endpoint, data={"name": "Test voice", "microphone_consent": "true"},
        files=files, headers={"Origin": "https://example.invalid"},
    ).status_code == 403
    assert client.post(
        endpoint, data={"name": "Test voice"}, files=files,
        headers={"Origin": "http://testserver"},
    ).status_code == 422
    assert client.get(endpoint).json() == []


def test_microphone_sample_normalizes_without_a_meeting(client):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is required to encode a synthetic WebM sample")
    webm = subprocess.check_output([
        ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:a", "libopus", "-f", "webm", "pipe:1",
    ])
    result = client.post(
        "/api/speaker-profiles",
        data={"name": "Synthetic voice", "microphone_consent": "true"},
        files={"file": ("voice.webm", webm, "audio/webm")},
        headers={"Origin": "http://testserver"},
    )
    assert result.status_code == 201, result.text
    created = result.json()
    assert created["meeting_count"] == 0
    audio = client.get(f"/api/speaker-profiles/{created['id']}/audio")
    assert audio.status_code == 200
    with wave.open(io.BytesIO(audio.content)) as sample:
        assert (sample.getframerate(), sample.getnchannels()) == (16000, 1)
        assert sample.getnframes() == 16000
    profiles_dir = client.app.state.container.paths.root / "speaker_profiles"
    assert not list((profiles_dir / "uploads").iterdir())


def test_profile_name_lookup_requires_local_origin_and_json(client):
    endpoint = "/api/speaker-profiles/candidates"
    container = client.app.state.container
    voice = container.speaker_profiles.create(name="Synthetic voice", sample_path=None)
    body = {"name": "  synthetic VOICE "}
    local = {"Origin": "http://testserver"}

    assert client.get(endpoint).status_code == 405
    assert client.post(endpoint, json=body).status_code == 403
    assert client.post(
        endpoint, json=body, headers={"Origin": "https://example.invalid"},
    ).status_code == 403
    assert client.post(endpoint, json={"name": ""}, headers=local).status_code == 422

    response = client.post(endpoint, json=body, headers=local)
    assert response.status_code == 200
    assert not response.request.url.query
    assert [item["id"] for item in response.json()] == [voice.id]
    assert client.get("/api/speaker-profiles").json() == response.json()


def test_unicode_candidates_and_reject_homonyms_on_upload_and_rename(client, monkeypatch):
    container = client.app.state.container
    original = container.speaker_profiles.create(name="José\u00a0Straße", sample_path=None)
    name = "JOSE\u0301  STRASSE"
    endpoint = "/api/speaker-profiles"
    files = {"file": ("voice.wav", b"synthetic sample", "audio/wav")}

    def copy_sample(source, destination, **kwargs):
        destination.write_bytes(source.read_bytes())

    normalize = AsyncMock(side_effect=copy_sample)
    monkeypatch.setattr(
        container.speaker_service.normalizer, "normalize_for_transcription", normalize,
    )

    local = {"Origin": "http://testserver"}
    matches = client.post(f"{endpoint}/candidates", json={"name": name}, headers=local)
    assert matches.status_code == 200
    assert [item["id"] for item in matches.json()] == [original.id]
    assert client.post(endpoint, data={"name": name}, files=files).status_code == 409
    normalize.assert_not_awaited()

    homonym = client.post(endpoint, data={"name": name, "allow_homonym": "true"}, files=files)
    assert homonym.status_code == 409
    normalize.assert_not_awaited()

    third = container.speaker_profiles.create(name="Otra persona", sample_path=None)
    assert client.patch(f"{endpoint}/{third.id}", json={"name": name}).status_code == 409
    updated = client.patch(f"{endpoint}/{third.id}", json={"name": name, "allow_homonym": True})
    assert updated.status_code == 422
    assert container.speaker_profiles.get(third.id).name == third.name
    matches = client.post(
        f"{endpoint}/candidates", json={"name": "josé strasse"}, headers=local,
    ).json()
    assert {item["id"] for item in matches} == {original.id}
    assert container.speaker_profiles.get(original.id).name == "José\u00a0Straße"


@pytest.fixture
def speaker_versions(client):
    container = client.app.state.container
    meeting = container.meetings.create(
        title="Synthetic meeting", description=None, source_type=SourceType.IMPORTED, language=None,
    )
    recording = new_recording(container, meeting.id)

    def make_version(*, audio_id=recording.id, turns=None, recognized_profiles=None, segments=None):
        if turns is None:
            turns = [DiarizationSegment(0, 2000, 0), DiarizationSegment(3000, 5000, 1)]
        transcription = container.transcriptions.create(
            meeting_id=meeting.id, title="Synthetic", engine="fake", model="fake",
            language=None, settings={},
        )
        container.transcriptions.complete(
            transcription.id, language=None, normalized_recording_id=audio_id,
            segments=segments if segments is not None else [
                SegmentDraft(0, 0, 2000, "First"), SegmentDraft(1, 3000, 5000, "Second"),
            ],
        )
        container.transcriptions.assign_diarization(
            meeting_id=meeting.id, transcription_id=transcription.id, recording_id=audio_id,
            diarization=turns, minimum_overlap_ratio=0.15, recognized_profiles=recognized_profiles,
        )
        return transcription.id

    return container, meeting, recording, make_version


def new_recording(container, meeting_id, path="synthetic.wav"):
    return container.recordings.create(
        meeting_id=meeting_id, role="normalized", local_path=path,
        original_filename="synthetic.wav", media_type="audio/wav", size_bytes=1, sha256="unused",
    )


def test_speaker_wav_omits_manually_excluded_samples(client, speaker_versions, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is required to verify the downloaded WAV")
    source = tmp_path / "three-regions.wav"
    before = b"\x10\x00" * 7200
    excluded = b"\x20\x00" * 1600
    after = b"\x30\x00" * 7200
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(before + excluded + after)

    container, meeting, _, make_version = speaker_versions
    recording = new_recording(container, meeting.id, path=str(source))
    version = make_version(
        audio_id=recording.id, turns=[DiarizationSegment(0, 1000, 0)],
        segments=[SegmentDraft(0, 450, 550, "Middle")],
    )
    speaker = container.transcriptions.speakers_for_transcription(version)[0]
    segment = container.transcriptions.segments(version)[0]
    client.patch(f"/api/transcript-segments/{segment.id}/speaker",
                 json={"speaker_id": None}).raise_for_status()
    response = client.get(f"/api/transcriptions/{version}/speakers/{speaker.id}/audio?format=wav")
    response.raise_for_status()
    with wave.open(io.BytesIO(response.content)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
        assert wav.readframes(wav.getnframes()) == before + after


def test_each_audio_download_uses_its_version(client, speaker_versions, monkeypatch):
    container, meeting, first, make_version = speaker_versions
    second = new_recording(container, meeting.id, path="second.wav")
    cases = []
    for duration, recording in [(5000, first), (6000, second)]:
        container.recordings.update_probe(
            recording.id, duration_ms=duration, sample_rate=16000, channels=1,
            size_bytes=None, metadata={},
        )
        version = make_version(audio_id=recording.id)
        speaker = container.transcriptions.speakers_for_transcription(version)[0]
        cases.append((version, speaker.id, recording, duration))

    destinations = set()

    async def export(source, destination, intervals, *, output_format, join_gap_ms=180):
        assert destination not in destinations
        destinations.add(destination)
        destination.write_bytes(f"{source.name} {intervals}".encode())

    monkeypatch.setattr(container.speaker_service.exporter, "export_audio_ranges", export)
    for version, speaker_id, recording, duration in cases + cases[::-1]:
        for route, end in [("audio", duration), (f"speakers/{speaker_id}/audio", 2000)]:
            response = client.get(f"/api/transcriptions/{version}/{route}")
            assert response.status_code == 200
            assert response.content == f"{Path(recording.local_path).name} {[(0, end)]}".encode()
    assert all(not path.exists() for path in destinations)


@pytest.mark.parametrize("start_fails", [True, False], ids=["start-failure", "cancel-encoding"])
def test_incomplete_export_removes_temporary_files(tmp_path, monkeypatch, start_fails):
    destination = tmp_path / "export.wav"
    encoder = FFmpegClient()
    encoder.ffmpeg_path = "synthetic-encoder"
    process = AsyncMock()
    process.returncode = None
    process.communicate.side_effect = [asyncio.CancelledError(), (b"", b"")]

    def kill():
        process.returncode = -1

    process.kill = kill

    async def start(*args, **kwargs):
        if start_fails:
            raise OSError("Synthetic startup failure")
        destination.write_bytes(b"partial")
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    with pytest.raises(OSError if start_fails else asyncio.CancelledError):
        asyncio.run(encoder.export_audio_ranges(
            tmp_path / "source.wav", destination, [(0, 100)], output_format="wav",
        ))
    if not start_fails:
        assert process.returncode == -1 and process.communicate.await_count == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("by_speaker", [False, True], ids=["meeting", "speaker"])
def test_audio_download_cleans_up_after_range_or_interruption(
    client, speaker_versions, monkeypatch, by_speaker,
):
    container, _, recording, make_version = speaker_versions
    container.recordings.update_probe(
        recording.id, duration_ms=5000, sample_rate=16000, channels=1,
        size_bytes=None, metadata={},
    )
    version = make_version()
    speaker = container.transcriptions.speakers_for_transcription(version)[0]
    payload = b"synthetic audio"
    destinations = []

    async def export(source, destination, intervals, **kwargs):
        destination.write_bytes(payload)
        destinations.append(destination)

    monkeypatch.setattr(container.speaker_service.exporter, "export_audio_ranges", export)
    route = f"/api/transcriptions/{version}"
    if by_speaker:
        route += f"/speakers/{speaker.id}"
    for header, status in [("bytes=0-2", 206), ("invalid", 400), ("bytes=99-", 416)]:
        response = client.get(route + "/audio", headers={"Range": header})
        assert response.status_code == status
        if status == 206:
            assert response.content == payload[:3]
        assert not destinations[-1].exists()

    async def interrupt_transfer(error):
        if by_speaker:
            response = await export_speaker_audio(version, speaker.id, container, "wav")
        else:
            response = await export_meeting_audio(version, container, "wav")
        response.chunk_size = 3
        scope = {
            "type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"},
            "extensions": {"http.response.pathsend": {}},
        }

        async def send(message):
            if message["type"] != "http.response.start":
                assert message["type"] == "http.response.body"
                assert message["body"] == payload[:3] and message["more_body"]
                assert destinations[-1].is_file()
                raise error()

        with pytest.raises(error):
            await response(scope, AsyncMock(), send)
        assert not destinations[-1].exists()

    for error in (OSError, asyncio.CancelledError):
        asyncio.run(interrupt_transfer(error))


def test_identity_uses_ids_and_rejects_invalid_or_unrelated_requests(client, speaker_versions):
    container, _, _, make_version = speaker_versions
    first = make_version()
    second = make_version()
    speaker = container.transcriptions.speakers_for_transcription(first)[0]
    original = container.speaker_profiles.create(name="Shared name", sample_path=None)
    other = container.speaker_profiles.create(
        name="Other name", sample_path=None,
    )
    # Historical homonyms remain independently addressable by ID.
    with container.speaker_profiles.database.transaction() as connection:
        connection.execute(
            "UPDATE speaker_profiles SET name=? WHERE id=?", (original.name, other.id),
        )
    other = container.speaker_profiles.get(other.id)
    endpoint = f"/api/transcriptions/{first}/speakers/{speaker.id}/identity"
    assert client.patch(endpoint, json={}).status_code == 422
    assert client.patch(endpoint, json={"profile_id": 999}).status_code == 404
    wrong = f"/api/transcriptions/{second}/speakers/{speaker.id}/identity"
    assert client.patch(wrong, json={"profile_id": original.id}).status_code == 404
    refused = client.patch(endpoint, json={"profile_id": other.id}, headers={"Origin": "null"})
    assert refused.status_code == 403
    assert container.transcriptions.get_speaker(speaker.id).profile_id is None

    linked = client.patch(endpoint, json={"profile_id": other.id})
    assert linked.status_code == 200
    assert linked.json()["id"] == speaker.id
    assert linked.json()["profile_id"] == other.id
    assert linked.json()["display_name"] == other.name
    assert linked.json()["identity_manual"]
    detail = client.get(f"/api/transcriptions/{first}").json()
    assert detail["segments"][0]["speaker_id"] == linked.json()["id"]
    assert detail["speaker_turns"][0]["speaker_id"] == linked.json()["id"]

    unlinked = client.patch(endpoint, json={"profile_id": None})
    assert unlinked.status_code == 200
    assert unlinked.json()["profile_id"] is None
    assert unlinked.json()["display_name"] == "Speaker 1"
    assert unlinked.json()["identity_manual"]


@pytest.fixture
def shared_versions(speaker_versions):
    container, _, _, make_version = speaker_versions
    first = make_version()
    second = make_version()
    shared = container.transcriptions.speakers_for_transcription(first)[0]
    recent = container.transcriptions.speakers_for_transcription(second)[0]
    with container.transcriptions.database.transaction() as connection:
        for table in ("speaker_turns", "transcript_segments"):
            connection.execute(
                f"UPDATE {table} SET speaker_id = ? WHERE transcription_id = ? AND speaker_id = ?",
                (shared.id, second, recent.id),
            )
    return container, first, second, shared


def run_test_summary(client, endpoint, container, monkeypatch):
    engine = container.summary_service.engine
    monkeypatch.setattr(engine, "capability", lambda: {"available": True, "installed": True})
    summarize = AsyncMock(return_value=SummaryResult("New summary"))
    monkeypatch.setattr(engine, "summarize", summarize)
    client.put("/api/settings", json={"summary_engine": {"provider": "local"}}).raise_for_status()
    response = client.post(endpoint + "/summary")
    assert response.status_code == 202
    for _ in range(100):
        job = client.get(f"/api/jobs/{response.json()['job']['uuid']}").json()
        if job["status"] in {"completed", "failed"}:
            break
        time.sleep(0.02)
    assert job["status"] == "completed", job
    return summarize


@pytest.mark.parametrize("action", ["rename", "summary"])
def test_editing_shared_speaker_is_scoped_to_version(
    client, shared_versions, simulated_generation, monkeypatch, action,
):
    container, first, second, shared = shared_versions
    container.transcriptions.complete_speaker_summary(shared.id, "Earlier summary")
    if action == "rename":
        url = f"/api/speakers/{shared.id}"
        body = {"display_name": "Edited"}
        assert client.patch(url, json=body).status_code == 422
        response = client.patch(url, params={"transcription_id": second}, json=body)
        assert response.is_success
        expected_name, expected_summary = "Edited", "Earlier summary"
    else:
        endpoint = f"/api/transcriptions/{second}/speakers/{shared.id}"
        summarize = run_test_summary(client, endpoint, container, monkeypatch)
        assert "First" in summarize.await_args.args[0]
        expected_name, expected_summary = shared.display_name, "New summary"
    for version, name, summary in [
        (first, shared.display_name, "Earlier summary"), (second, expected_name, expected_summary),
    ]:
        detail = client.get(f"/api/transcriptions/{version}").json()
        target_id = detail["segments"][0]["speaker_id"]
        assert (target_id == shared.id) == (version == first)
        speaker = next(s for s in detail["speakers"] if s["id"] == target_id)
        assert (speaker["display_name"], speaker["summary_markdown"]) == (name, summary)


def test_corrected_text_order_in_download_and_summary(
    client, speaker_versions, simulated_generation, monkeypatch,
):
    container, meeting, recording, _ = speaker_versions
    repo = container.transcriptions
    version = repo.create(
        meeting_id=meeting.id, title="Order", engine="fake", model="fake",
        language=None, settings={},
    )
    repo.complete(version.id, language=None, normalized_recording_id=recording.id, segments=[
        SegmentDraft(i, i * 1000, (i + 1) * 1000, word) for i, word in enumerate("ABC")
    ])
    repo.assign_diarization(
        meeting_id=meeting.id, transcription_id=version.id, recording_id=recording.id,
        diarization=[DiarizationSegment(0, 3000, 0)], minimum_overlap_ratio=0.15,
    )
    speaker = repo.speakers_for_transcription(version.id)[0]
    middle = repo.segments(version.id)[1]
    client.patch(f"/api/transcript-segments/{middle.id}/speaker",
                 json={"speaker_id": speaker.id}).raise_for_status()
    endpoint = f"/api/transcriptions/{version.id}/speakers/{speaker.id}"
    assert client.get(endpoint + "/text").text.splitlines()[2:] == list("ABC")
    summarize = run_test_summary(client, endpoint, container, monkeypatch)
    assert summarize.await_args.args[0].splitlines() == ["[0.0s] A", "[1.0s] B", "[2.0s] C"]


def test_scoped_identity_does_not_edit_a_legacy_shared_speaker(client, shared_versions):
    container, first, second, shared = shared_versions
    profile = container.speaker_profiles.create(name="Second version only", sample_path=None)
    endpoint = f"/api/transcriptions/{second}/speakers/{shared.id}/identity"

    linked = client.patch(endpoint, json={"profile_id": profile.id})

    assert linked.status_code == 200
    changed_id = linked.json()["id"]
    assert changed_id != shared.id
    assert linked.json()["profile_id"] == profile.id
    assert container.transcriptions.get_speaker(shared.id).profile_id is None
    assert container.transcriptions.speaker_turns(first)[0].speaker_id == shared.id
    assert container.transcriptions.segments(first)[0].speaker_id == shared.id
    assert container.transcriptions.speaker_turns(second)[0].speaker_id == changed_id
    assert container.transcriptions.segments(second)[0].speaker_id == changed_id


@pytest.mark.parametrize(("query", "expected_name"), [
    ("", "Stored name"), ("?history=clear", "Speaker 1"),
])
def test_deleting_profile_keeps_or_clears_historical_labels(
    client, speaker_versions, query, expected_name,
):
    container, _, _, make_version = speaker_versions
    profile = container.speaker_profiles.create(name="Stored name", sample_path=None)
    first = make_version(recognized_profiles={0: profile})
    second = make_version(recognized_profiles={0: profile})
    before = [container.transcriptions.speaker_turns(item) for item in (first, second)]

    endpoint = f"/api/speaker-profiles/{profile.id}"
    assert client.delete(endpoint + query, headers={"Origin": "null"}).status_code == 403
    assert client.delete(endpoint + query).status_code == 204
    assert container.speaker_profiles.get(profile.id) is None
    for index, transcription_id in enumerate((first, second)):
        speaker = container.transcriptions.get_speaker(before[index][0].speaker_id)
        assert (speaker.display_name, speaker.profile_id, speaker.identity_manual) == (
            expected_name, None, True,
        )
        assert container.transcriptions.speaker_turns(transcription_id) == before[index]


@pytest.mark.parametrize("draft_name", [None, "Voz de prueba"])
def test_remember_rejects_homonyms_before_extracting_voice(
    client, speaker_versions, monkeypatch, draft_name,
):
    container, _, _, make_version = speaker_versions
    transcription_id = make_version()
    speaker = container.transcriptions.speakers_for_transcription(transcription_id)[0]
    first = container.speaker_profiles.create(
        name=draft_name or speaker.display_name, sample_path=None,
    )

    def write_sample(transcription_id, speaker_id, destination):
        destination.write_bytes(b"synthetic sample")

    export = AsyncMock(side_effect=write_sample)
    monkeypatch.setattr(container.speaker_service, "export_voice_sample", export)
    endpoint = f"/api/transcriptions/{transcription_id}/speakers/{speaker.id}/remember"
    assert client.post(endpoint, headers={"Origin": "null"}).status_code == 403
    payload = {"json": {"display_name": draft_name}} if draft_name else {}
    assert client.post(endpoint, **payload).status_code == 409
    export.assert_not_awaited()
    assert container.transcriptions.get_speaker(speaker.id) == speaker

    remembered = client.post(endpoint, params={"allow_homonym": "true"}, **payload)
    assert remembered.status_code == 409
    assert container.speaker_profiles.get(first.id).name == first.name
    assert container.transcriptions.get_speaker(speaker.id) == speaker
    export.assert_not_awaited()


def test_remember_draft_keeps_original_label_if_sample_fails(client, speaker_versions, monkeypatch):
    container, _, _, make_version = speaker_versions
    transcription_id = make_version()
    speaker = container.transcriptions.speakers_for_transcription(transcription_id)[0]
    detail_url = f"/api/transcriptions/{transcription_id}"
    previous_detail = client.get(detail_url).json()
    previous_profiles = client.get("/api/speaker-profiles").json()
    export = AsyncMock(side_effect=ValidationError("Synthetic failure"))
    monkeypatch.setattr(container.speaker_service, "export_voice_sample", export)
    result = client.post(f"{detail_url}/speakers/{speaker.id}/remember", json={
        "display_name": "Voz de prueba",
    })
    assert result.status_code == 422
    assert client.get(detail_url).json() == previous_detail
    assert client.get("/api/speaker-profiles").json() == previous_profiles


def test_remember_uses_the_audio_of_that_diarization(client, speaker_versions, monkeypatch):
    container, meeting, recording, make_version = speaker_versions
    version = make_version(turns=[DiarizationSegment(0, 20000, 0)])
    speaker = container.transcriptions.speakers_for_transcription(version)[0]
    new_recording(container, meeting.id, path="other.wav")

    def write_sample(source, destination, ranges, **kwargs):
        assert source == Path(recording.local_path)
        assert ranges
        destination.write_bytes(b"synthetic sample")

    export = AsyncMock(side_effect=write_sample)
    monkeypatch.setattr(container.speaker_service.exporter, "export_audio_ranges", export)
    endpoint = f"/api/transcriptions/{version}/speakers/{speaker.id}/remember"
    assert client.post(endpoint).status_code == 201
    export.assert_awaited_once()


def test_manual_rename_checks_origin_and_marks_identity(client, speaker_versions):
    container, _, _, make_version = speaker_versions
    version = make_version()
    speaker = container.transcriptions.speakers_for_transcription(version)[0]
    endpoint = f"/api/speakers/{speaker.id}"
    assert client.patch(endpoint, json={"display_name": "Changed"}, headers={
        "Origin": "null",
    }).status_code == 403
    assert not container.transcriptions.get_speaker(speaker.id).identity_manual
    chosen = client.patch(endpoint, json={"display_name": "Changed"})
    assert chosen.status_code == 200
    assert chosen.json()["identity_manual"]
    second = make_version(turns=[DiarizationSegment(0, 2000, 4)])
    new = container.transcriptions.speakers_for_transcription(second)[0]
    assert (new.display_name, new.identity_manual) == ("Changed", True)


def test_delete_profile_leaves_files_outside_managed_directory(client, tmp_path):
    container = client.app.state.container
    outside = tmp_path / "extra.wav"
    outside.write_bytes(b"outside the profile directory")
    cache = voiceprint_cache_path(outside)
    cache.write_bytes(b"outside cache")
    profile = container.speaker_profiles.create(name="External file", sample_path=str(outside))

    assert client.delete(f"/api/speaker-profiles/{profile.id}").status_code == 204
    assert outside.is_file()
    assert cache.is_file()
    assert container.speaker_profiles.get(profile.id) is None


def test_delete_profile_can_retry_failed_managed_file_cleanup(client, monkeypatch):
    container = client.app.state.container
    profile = container.speaker_profiles.create(name="Retry cleanup", sample_path=None)
    sample = container.storage.speaker_profile_path(profile.id)
    sample.write_bytes(b"synthetic sample")
    cache = voiceprint_cache_path(sample)
    cache.write_bytes(b"synthetic cache")
    container.speaker_profiles.update(profile.id, sample_path=str(sample))
    endpoint = f"/api/speaker-profiles/{profile.id}"
    unlink = Path.unlink

    def busy(path, *args, **kwargs):
        if path == sample:
            raise PermissionError("synthetic lock")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", busy)
        assert client.delete(endpoint).status_code == 503
    assert container.speaker_profiles.get(profile.id) is None
    assert sample.is_file()
    assert client.delete(endpoint).status_code == 204
    assert not sample.exists() and not cache.exists()


def test_reprocessing_transfers_manual_link_and_unlink_by_time_only(client, speaker_versions):
    container, meeting, recording, make_version = speaker_versions
    manual = container.speaker_profiles.create(name="Manual match", sample_path=None)
    automatic = container.speaker_profiles.create(name="Automatic match", sample_path=None)
    first = make_version(recognized_profiles={1: automatic})
    previous = container.transcriptions.speakers_for_transcription(first)
    for speaker, profile in zip(previous, (manual.id, None), strict=True):
        result = client.patch(
            f"/api/transcriptions/{first}/speakers/{speaker.id}/identity",
            json={"profile_id": profile},
        )
        assert result.status_code == 200
    original = client.get(f"/api/transcriptions/{first}").json()

    turns = [DiarizationSegment(20, 1980, 8), DiarizationSegment(3040, 4980, 3)]
    second = make_version(turns=turns, recognized_profiles={8: automatic, 3: automatic})
    result = client.get(f"/api/transcriptions/{second}").json()
    by_id = {speaker["id"]: speaker for speaker in result["speakers"]}
    linked, unlinked = (by_id[turn["speaker_id"]] for turn in result["speaker_turns"])
    assert (linked["profile_id"], linked["display_name"], linked["identity_manual"]) == (
        manual.id, manual.name, True,
    )
    assert (unlinked["profile_id"], unlinked["display_name"], unlinked["identity_manual"]) == (
        None, "Speaker 4", True,
    )

    container.transcriptions.assign_diarization(
        meeting_id=meeting.id, transcription_id=second, recording_id=recording.id,
        diarization=[DiarizationSegment(20, 1980, 2)], minimum_overlap_ratio=0.15,
        recognized_profiles={2: automatic},
    )
    current = client.get(f"/api/transcriptions/{second}").json()
    assert current["speakers"][0]["profile_id"] == manual.id
    assert current["segments"][1]["speaker_id"] is None
    historical = client.get(f"/api/transcriptions/{first}").json()
    assert historical["speakers"] == original["speakers"]
    assert historical["segments"] == original["segments"]
    assert historical["speaker_turns"] == original["speaker_turns"]


def test_reprocessing_abstains_on_ambiguous_or_unverified_audio(speaker_versions):
    container, meeting, _, make_version = speaker_versions
    profile = container.speaker_profiles.create(name="Manual match", sample_path=None)
    first = make_version()
    speaker = container.transcriptions.speakers_for_transcription(first)[0]
    container.speaker_service.set_identity(first, speaker.id, profile.id)
    ambiguous = make_version(turns=[
        DiarizationSegment(0, 2000, 4), DiarizationSegment(500, 1900, 5),
    ])
    wrong_audio = new_recording(container, meeting.id)
    other = make_version(audio_id=wrong_audio.id)
    for transcription_id in (ambiguous, other):
        speakers = container.transcriptions.speakers_for_transcription(transcription_id)
        assert all(
            speaker.profile_id is None and not speaker.identity_manual for speaker in speakers
        )


def test_extra_voice_take_needs_manual_link_consent_and_unchanged_preview(
    client, speaker_versions, tmp_path,
):
    container, meeting, _, make_version = speaker_versions
    path = tmp_path / "mic.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(b"\x10\x01" * 80000)
    audio = new_recording(container, meeting.id, str(path))
    tid = make_version(audio_id=audio.id)
    speaker = container.transcriptions.speakers_for_transcription(tid)[0]
    profile = container.speaker_profiles.create(name="Test", sample_path=None)
    original = container.storage.speaker_profile_path(profile.id)
    original.write_bytes(path.read_bytes())
    container.speaker_profiles.update(profile.id, sample_path=str(original))
    base = f"/api/transcriptions/{tid}/speakers/{speaker.id}"
    take = f"{base}/takes/{profile.id}"
    directory = f"/api/speaker-profiles/{profile.id}/takes"
    headers = {"Origin": str(client.base_url).rstrip("/")}
    assert client.post(take + "/preview", headers=headers).status_code == 422
    assert client.patch(base + "/identity", json={"profile_id": profile.id}).is_success
    assert client.post(take + "/preview").status_code == 403
    preview = client.post(take + "/preview", headers=headers)
    assert preview.is_success, preview.text[:100]
    with wave.open(io.BytesIO(preview.content)) as wav:
        assert wav.getnframes() == 1840 * 16
    assert client.get(directory).json() == []
    assert container.transcriptions.get_speaker(speaker.id).profile_id == profile.id
    payload = dict(consent=True, digest=preview.headers["X-Sample-Digest"])
    assert client.post(take, json=payload).status_code == 403
    for bad in (dict(payload, consent=False), dict(payload, digest="0" * 64)):
        assert client.post(take, headers=headers, json=bad).status_code == 422
    assert client.get(directory).json() == []
    assert client.post(take, headers=headers, json=payload).status_code == 204
    assert client.post(take, headers=headers, json=payload).status_code == 422
    assert client.get(directory).json() == [meeting.id]
    other = make_version(audio_id=audio.id)
    other_speaker = container.transcriptions.speakers_for_transcription(other)[0]
    link = f"/api/transcriptions/{other}/speakers/{other_speaker.id}"
    assert client.patch(link + "/identity", json={"profile_id": profile.id}).is_success
    assert client.post(f"{link}/takes/{profile.id}/preview", headers=headers).status_code == 422
    item = f"{directory}/{meeting.id}"
    assert client.get(item).content == preview.content
    assert client.delete(item).status_code == 403
    assert client.delete(item, headers=headers).status_code == 204
    assert original.read_bytes() == path.read_bytes()
    assert client.get(directory).json() == []
    assert client.get(item).status_code == 404
    for number in (1001, 1002):
        original.with_suffix(f".extra-{number}.wav").write_bytes(preview.content)
    assert client.post(take + "/preview", headers=headers).status_code == 422
    original.with_suffix(".extra-1002.wav").unlink()
    assert client.post(take, headers=headers, json=payload).status_code == 204
    container.speaker_service.delete_profile(profile.id)
    assert not list(original.parent.glob(f"voice-{profile.id}.*"))


@pytest.mark.parametrize(("language", "label"), [("es", "Hablante 1"), ("en", "Speaker 1")])
def test_speaker_downloads_follow_ui_language(
    client, speaker_versions, monkeypatch, language, label,
):
    container, _, _, make_version = speaker_versions
    version = make_version()
    speaker = container.transcriptions.speakers_for_transcription(version)[0]
    endpoint = f"/api/transcriptions/{version}/speakers/{speaker.id}"
    client.put("/api/settings", json={"ui_language": language}).raise_for_status()

    async def export(source, destination, ranges, **options):
        destination.write_bytes(b"synthetic audio")

    monkeypatch.setattr(container.speaker_service.exporter, "export_audio_ranges", export)
    for route, extension in [("text", "txt"), ("audio", "wav")]:
        response = client.get(f"{endpoint}/{route}")
        assert response.is_success
        assert response.headers["content-disposition"] == (
            f'attachment; filename="{label.replace(" ", "-")}.{extension}"'
        )
        if route == "text":
            assert response.text.splitlines() == [label, "", "First"]

    client.patch(
        f"/api/speakers/{speaker.id}", params={"transcription_id": version},
        json={"display_name": "Speaker 4"},
    ).raise_for_status()
    renamed = container.transcriptions.speakers_for_transcription(version)[0]
    response = client.get(f"/api/transcriptions/{version}/speakers/{renamed.id}/text")
    assert response.text.splitlines()[0] == "Speaker 4"
    assert 'filename="Speaker-4.txt"' in response.headers["content-disposition"]

def test_direct_take_upload_is_private_removable_and_bounded(client, monkeypatch):
    container = client.app.state.container
    profile = container.speaker_profiles.create(name="Demo", sample_path=None)
    original = container.storage.speaker_profile_path(profile.id)
    container.speaker_profiles.update(profile.id, sample_path=str(original))
    url = f"/api/speaker-profiles/{profile.id}/takes"
    headers = {"Origin": "http://testserver"}

    def sample(value):
        data = io.BytesIO()
        with wave.open(data, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(bytes([value, 0]) * 32000)
        return data.getvalue()

    original.write_bytes(sample(1))
    normalize = AsyncMock(side_effect=lambda src, dst, **kw: dst.write_bytes(src.read_bytes()))
    monkeypatch.setattr(
        container.speaker_service.normalizer, "normalize_for_transcription", normalize,
    )

    def send(value, *, consent=True, origin=headers, filename="demo.wav"):
        return client.post(url, files={"file": (filename, sample(value))},
                           headers=origin, data={"consent": str(consent)})

    assert send(2, origin={}).status_code == 403
    assert send(2, consent=False).status_code == 422
    assert send(2, filename="bad.txt").status_code == 422
    normalize.assert_not_awaited()
    assert send(0).status_code == 422
    assert send(1).status_code == 422
    result = send(2)
    assert result.status_code == 201, result.text
    key = result.json()
    assert key < 0 and client.get(url).json() == [key]
    assert client.get(f"{url}/{key}").content == sample(2)
    assert send(2).status_code == 422
    assert send(3).status_code == 201
    assert send(4).status_code == 422
    assert client.delete(f"{url}/{key}", headers=headers).status_code == 204
    assert client.get(f"{url}/{key}").status_code == 404
    assert original.read_bytes() == sample(1)
    assert not list((original.parent / "uploads").iterdir())
    assert len(container.speaker_profiles.list()) == 1
    assert client.delete(f"/api/speaker-profiles/{profile.id}", headers=headers).status_code == 204
    assert not list(original.parent.glob("*.wav"))

def test_direct_mp3_normalizes_without_importing_meeting(client):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is required for the synthetic MP3")
    headers = {"Origin": "http://testserver"}

    def clip(hz):
        return subprocess.check_output([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration=2",
            "-f", "mp3", "pipe:1",
        ])

    url = "/api/speaker-profiles"
    first = client.post(url, data={"name": "Demo"}, files={"file": ("first.mp3", clip(440))})
    assert first.status_code == 201, first.text
    directory = f"{url}/{first.json()['id']}/takes"
    result = client.post(directory, headers=headers, data={"consent": "true"},
                         files={"file": ("second.mp3", clip(540))})
    assert result.status_code == 201, result.text
    with wave.open(io.BytesIO(client.get(f"{directory}/{result.json()}").content)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
    assert client.get(url).json()[0]["meeting_count"] == 0
