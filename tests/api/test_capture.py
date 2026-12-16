from __future__ import annotations

import asyncio
import hashlib
import io
import shutil
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from local_meeting_ai.adapters.summary.llama_cpp import LlamaCppSummaryEngine
from local_meeting_ai.api.app import create_app
from local_meeting_ai.application.rag import RagService
from local_meeting_ai.application.webhooks import WebhookService
from local_meeting_ai.config import AppSettings
from local_meeting_ai.domain.entities import (
    AudioCaptureSource,
    AudioFrameBatch,
    CapturedAudio,
    CaptureStatus,
    DiarizationSegment,
    MediaProbe,
    SegmentDraft,
    SummaryResult,
    TranscriptionEngineRequest,
    TranscriptionResult,
)
from local_meeting_ai.domain.errors import CapabilityUnavailableError
from local_meeting_ai.domain.protocols import (
    CancellationCheck,
    ProgressReporter,
    SegmentReporter,
)


class FakeCaptureBackend:
    name = "fake-capture"

    def __init__(self) -> None:
        self.source = AudioCaptureSource(
            id="fake:microphone:0",
            name="Studio microphone",
            kind="microphone",
            backend=self.name,
            host_api="Test Audio",
            channels=1,
            sample_rate=16000,
            is_default=True,
        )
        self._status: CaptureStatus | None = None
        self._frames_drained = False
        self.system_source = replace(
            self.source,
            id="fake:system:0",
            name="Headphones",
            kind="system",
            is_loopback=True,
        )

    def capability(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": True,
            "platform": "TestOS",
            "supports_microphones": True,
            "supports_system_audio": True,
            "supports_interfaces": True,
            "notes": [],
        }

    def list_sources(self) -> list[AudioCaptureSource]:
        return [self.source, self.system_source]

    def probe_level(self, source_id: str) -> float:
        assert source_id == self.source.id
        return 0.42

    def start(
        self,
        *,
        session_id: str,
        source_id: str,
        destination: Path,
        additional_source_id: str | None = None,
    ) -> CaptureStatus:
        assert source_id == self.source.id
        assert additional_source_id in {None, self.system_source.id}
        destination.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(destination), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\x00\x00" * 1600)
        self._status = CaptureStatus(
            session_id=session_id,
            state="recording",
            source=self.source,
            destination=destination,
            elapsed_ms=120,
            level=0.42,
            sources=(self.source, self.system_source) if additional_source_id else (self.source,),
            source_levels={self.source.id: 0.42, self.system_source.id: 0.3}
            if additional_source_id
            else {self.source.id: 0.42},
        )
        self._frames_drained = False
        return self._status

    def status(self) -> CaptureStatus | None:
        return self._status

    def drain_frames(self) -> AudioFrameBatch | None:
        if self._frames_drained:
            return None
        self._frames_drained = True
        return AudioFrameBatch(
            pcm_s16le=b"\x00\x00" * 1600,
            sample_rate=16000,
            channels=1,
            start_frame=0,
            end_frame=1600,
        )

    def pause(self) -> CaptureStatus:
        assert self._status is not None
        self._status = CaptureStatus(
            session_id=self._status.session_id,
            state="paused",
            source=self.source,
            destination=self._status.destination,
            elapsed_ms=180,
            level=0,
            sources=self._status.sources,
            source_levels={source.id: 0.0 for source in self._status.sources},
        )
        return self._status

    def resume(self) -> CaptureStatus:
        assert self._status is not None
        self._status = CaptureStatus(
            session_id=self._status.session_id,
            state="recording",
            source=self.source,
            destination=self._status.destination,
            elapsed_ms=220,
            level=0.36,
            sources=self._status.sources,
        )
        return self._status

    def stop(self) -> CapturedAudio:
        assert self._status is not None
        captured = CapturedAudio(
            path=self._status.destination,
            source=self.source,
            duration_ms=500,
            sample_rate=16000,
            channels=1,
            sources=self._status.sources,
        )
        self._status = None
        return captured

    def shutdown(self) -> None:
        self._status = None


class ContinuousCaptureBackend(FakeCaptureBackend):
    def start(self, **options: Any) -> CaptureStatus:
        status = super().start(**options)
        self.audio = wave.open(str(status.destination), "wb")
        self.audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        self.frames_written = 0
        self.drain_calls = 0
        return status

    def feed(self, pcm: bytes) -> None:
        status = self.status()
        assert status is not None
        if status.state == "recording":
            self.audio.writeframesraw(pcm)
            self.frames_written += len(pcm) // 2

    def drain_frames(self) -> AudioFrameBatch | None:
        self.drain_calls += 1
        raise AssertionError("Standard capture must not request live frames")

    def stop(self) -> CapturedAudio:
        self.audio.close()
        return replace(super().stop(), duration_ms=self.frames_written // 16)

    def shutdown(self) -> None:
        if self.status() is not None:
            self.audio.close()
        super().shutdown()


class FakeNormalizer:
    async def normalize_for_transcription(
        self,
        source: Path,
        destination: Path,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        is_cancelled: CancellationCheck | None = None,
    ) -> MediaProbe:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        await asyncio.sleep(0)
        return MediaProbe(
            format_name="wav",
            duration_ms=500,
            size_bytes=destination.stat().st_size,
            sample_rate=sample_rate,
            channels=channels,
            has_audio=True,
            has_video=False,
            metadata={},
        )


class FakeTranscriptionEngine:
    name = "fake-whisper"

    def capability(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "available": True,
            "cuda_available": False,
            "installed_models": ["small"],
        }

    async def prepare(
        self,
        profile: Any,
        *,
        allow_model_download: bool,
    ) -> None:
        del profile, allow_model_download
        await asyncio.sleep(0)

    async def transcribe(
        self,
        request: TranscriptionEngineRequest,
        progress: ProgressReporter,
        is_cancelled: CancellationCheck,
        segment_ready: SegmentReporter,
    ) -> TranscriptionResult:
        draft = SegmentDraft(
            index=0,
            start_ms=0,
            end_ms=500,
            text="Captured locally.",
            confidence=0.97,
        )
        segment_ready(draft)
        progress(1, "Captured")
        await asyncio.sleep(0)
        return TranscriptionResult(
            language="en",
            language_probability=0.99,
            duration_ms=500,
            segments=[draft],
        )

    def shutdown(self) -> None:
        return None

    def unload(self) -> None:
        return None


class FakeDiarizationEngine:
    name = "fake-diarization"

    def capability(self) -> dict[str, Any]:
        return {"engine": self.name, "available": True, "installed": True}

    async def prepare(
        self,
        config: dict[str, Any],
        *,
        allow_model_download: bool,
    ) -> None:
        del config, allow_model_download

    async def diarize(
        self,
        audio_path: Path,
        config: dict[str, Any],
        progress: ProgressReporter,
        is_cancelled: CancellationCheck,
    ) -> list[DiarizationSegment]:
        del config
        assert audio_path.is_file()
        assert not is_cancelled()
        progress(1, "Speakers identified")
        return [DiarizationSegment(start_ms=0, end_ms=500, speaker=0)]

    def shutdown(self) -> None:
        return None

    def unload(self) -> None:
        return None


class FakeSummaryEngine:
    name = "fake-summary"

    def __init__(self, expected_template_name: str = "General Meeting") -> None:
        self.expected_template_name = expected_template_name

    def capability(self) -> dict[str, Any]:
        return {"engine": self.name, "available": True, "installed": True}

    async def prepare(
        self,
        config: dict[str, Any],
        *,
        allow_model_download: bool,
    ) -> None:
        del config, allow_model_download

    async def summarize(
        self,
        transcript: str,
        config: dict[str, Any],
        progress: ProgressReporter,
        is_cancelled: CancellationCheck,
    ) -> SummaryResult:
        if config.get("summary_scope") == "speaker":
            assert "Captured locally." in transcript
            assert config["speaker_name"] == "Esteban"
        else:
            assert "Captured locally." in transcript
            assert config["summary_template"]["name"] == self.expected_template_name
            assert config["summary_template"]["sections"]
        assert not is_cancelled()
        progress(1, "Notes generated")
        return SummaryResult(content_markdown="# Summary\n\nCaptured locally.")

    def shutdown(self) -> None:
        return None

    def unload(self) -> None:
        return None


class FakeAudioRangeExporter:
    def __init__(
        self,
        expected_ranges: tuple[tuple[int, int], ...] = ((0, 500),),
        *,
        expected_source: Path | None = None,
    ) -> None:
        self.expected_ranges = expected_ranges
        self.expected_source = expected_source

    async def export_audio_ranges(
        self,
        source: Path,
        destination: Path,
        ranges: list[tuple[int, int]],
        *,
        output_format: str,
        join_gap_ms: int = 180,
    ) -> None:
        assert source.is_file()
        if self.expected_source is not None:
            assert source == self.expected_source
        assert tuple(ranges) == self.expected_ranges
        assert output_format in {"wav", "mp3", "flac"}
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"speaker-audio")


def _wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * 1600)
    return buffer.getvalue()


def _wait_for_job(client: TestClient, job_uuid: str) -> dict[str, Any]:
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_uuid}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    raise AssertionError("Job did not reach a terminal state")


def test_combined_capture_api_keeps_both_sources_through_pause_and_save(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            AppSettings(data_dir=tmp_path / "combined", testing=True, open_browser=False),
            transcription_engine=FakeTranscriptionEngine(),
            audio_normalizer=FakeNormalizer(),
            audio_capture_backend=FakeCaptureBackend(),
            diarization_engine=FakeDiarizationEngine(),
            summary_engine=FakeSummaryEngine(),
        )
    ) as client:
        response = client.post(
            "/api/capture/sessions",
            json={
                "source_ids": ["fake:microphone:0", "fake:system:0"],
                "title": "Video call",
            },
        )
        assert response.status_code == 201, response.text
        session = response.json()
        assert [source["kind"] for source in session["sources"]] == ["microphone", "system"]
        assert len(session["source_levels"]) == 2
        root = f"/api/capture/sessions/{session['session_id']}"
        assert len(client.post(f"{root}/pause").json()["sources"]) == 2
        assert len(client.post(f"{root}/resume").json()["sources"]) == 2
        saved = client.post(
            f"{root}/stop",
            json={
                "postprocess_options": {"diarization": False, "summary": False},
            },
        )
        assert saved.status_code == 200, saved.text
        assert len(saved.json()["session"]["sources"]) == 2
        metadata = saved.json()["recording"]["metadata"]
        assert len(metadata["capture_sources"]) == 2
        assert metadata["capture_sources"][1]["name"] == "Headphones"


def test_say2save_standard_flow_keeps_optional_workers_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = FakeSummaryEngine()
    summary_prepare = AsyncMock()
    summary_run = AsyncMock()
    summary_capability = Mock()
    assistant_prepare = AsyncMock()
    assistant_run = AsyncMock()
    rag_preload = AsyncMock()
    rag_rebuild = AsyncMock()
    webhook_worker = AsyncMock()
    engine = FakeTranscriptionEngine()
    engine.name = "faster-whisper"
    engine_prepare = AsyncMock(wraps=engine.prepare)
    engine_run = AsyncMock(wraps=engine.transcribe)
    diarizer = FakeDiarizationEngine()
    diarizer_prepare = AsyncMock(wraps=diarizer.prepare)
    diarizer_run = AsyncMock(wraps=diarizer.diarize)
    backend = ContinuousCaptureBackend()
    monkeypatch.setattr(engine, "prepare", engine_prepare)
    monkeypatch.setattr(engine, "transcribe", engine_run)
    monkeypatch.setattr(diarizer, "prepare", diarizer_prepare)
    monkeypatch.setattr(diarizer, "diarize", diarizer_run)
    monkeypatch.setattr(summary, "prepare", summary_prepare)
    monkeypatch.setattr(summary, "summarize", summary_run)
    monkeypatch.setattr(summary, "capability", summary_capability)
    monkeypatch.setattr(LlamaCppSummaryEngine, "prepare", assistant_prepare)
    monkeypatch.setattr(LlamaCppSummaryEngine, "summarize", assistant_run)
    monkeypatch.setattr(RagService, "preload_default", rag_preload)
    monkeypatch.setattr(RagService, "start_rebuild", rag_rebuild)
    monkeypatch.setattr(WebhookService, "_run", webhook_worker)
    settings = AppSettings(
        data_dir=tmp_path / "say2save-capture",
        models_dir=tmp_path / "models",
        testing=True,
        open_browser=False,
        log_level="WARNING",
    )
    with TestClient(
        create_app(
            settings,
            transcription_engine=engine,
            audio_normalizer=FakeNormalizer(),
            audio_capture_backend=backend,
            diarization_engine=diarizer,
            summary_engine=summary,
        )
    ) as client:
        container = client.app.state.container
        voice_match = AsyncMock(return_value={})
        container.diarization_service.profile_matcher = Mock(
            match=voice_match, capability=Mock(return_value={}),
        )
        container.speaker_profiles.create(
            name="Synthetic profile", sample_path=str(tmp_path / "synthetic.wav"),
        )
        assert client.get("/?new=1").status_code == 200
        assert client.get("/settings").status_code == 200
        assert client.get("/api/capabilities").json()["features"]["summaries"] == "disabled"
        assert client.get("/api/sidebar-system").is_success
        started = client.post("/api/capture/sessions", json={"source_id": "fake:microphone:0"})
        assert started.status_code == 201
        session = started.json()
        assert session["transcription_id"] is None
        assert session["realtime_status"] == "recording_only"
        meeting_id = session["meeting_id"]
        assert client.get(f"/api/meetings/{meeting_id}").json()["language"] == "es"
        root = f"/api/capture/sessions/{session['session_id']}"
        first = b"\x01\x00" * 3200
        second = b"\x02\x00" * 4800
        backend.feed(first)
        assert client.post(f"{root}/pause").json()["state"] == "paused"
        backend.feed(b"\xff\x7f" * 1600)
        assert client.post(f"{root}/resume").json()["state"] == "recording"
        backend.feed(second)
        settings_update = client.put(
            "/api/settings",
            json={"faster_whisper": {"cpu_threads": 2}, "diarization": {"num_threads": 2}},
        )
        assert settings_update.is_success, settings_update.text
        assert client.app.state.background_tasks == set()
        for operation in (engine_prepare, engine_run, diarizer_prepare, diarizer_run):
            operation.assert_not_awaited()
        stopped = client.post(f"{root}/stop", json={"final_transcription": False})
        assert stopped.status_code == 200
        assert backend.drain_calls == 0
        transcription_job = stopped.json()["transcription_job"]
        assert transcription_job["payload"]["postprocess"] is True
        assert transcription_job["payload"]["postprocess_options"]["summary"] is False
        assert not transcription_job["payload"].get("skip_final_pass")
        recording = container.recordings.get(stopped.json()["recording"]["id"])
        assert recording is not None
        path = Path(recording.local_path)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == recording.sha256
        with wave.open(str(path), "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
            assert wav.getnframes() == 8000
            assert wav.readframes(wav.getnframes()) == first + second

        imported_meeting = client.post(
            "/api/meetings", json={"title": "Synthetic import", "source_type": "imported"},
        ).json()["id"]
        imported = client.post(
            f"/api/meetings/{imported_meeting}/import",
            files={"file": ("sample.wav", _wav_bytes(), "audio/wav")},
        )
        assert imported.status_code == 202
        response = client.post(
            f"/api/meetings/{imported_meeting}/transcriptions", json={"postprocess": True},
        )
        assert response.status_code == 202
        import_job = response.json()["job"]

        workflows = [(meeting_id, transcription_job), (imported_meeting, import_job)]
        for current_meeting, job in workflows:
            assert _wait_for_job(client, job["uuid"])["status"] == "completed"
            for _ in range(100):
                jobs = client.get(f"/api/jobs?meeting_id={current_meeting}").json()
                diarization = next((item for item in jobs if item["job_type"] == "diarize"), None)
                if diarization and diarization["status"] == "completed":
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("Diarization did not finish")
            assert {item["job_type"] for item in jobs} == {"import_media", "transcribe", "diarize"}
            assert client.get(f"/api/meetings/{current_meeting}/summaries").json() == []
            assert client.get(f"/?meeting={current_meeting}").is_success
            assert client.get(f"/api/meetings/{current_meeting}/transcript").is_success

        assert client.get("/meetings").is_success
        assert client.post("/api/transcriptions/search", json={"query": "locally"}).is_success
        assert container.live_assistant_service._worker_task is None
        assert container.webhook_service._task is None
        assert engine_run.await_count == diarizer_run.await_count == 2
        for call in engine_run.await_args_list:
            assert call.args[0].allow_model_download is False
            assert call.args[0].keep_model_loaded is False
        for call in diarizer_run.await_args_list:
            assert call.args[1]["keep_model_loaded"] is False
            assert call.args[1]["embedding_model"] == "3d-speaker"
        assert voice_match.await_count == 2
        for call in voice_match.await_args_list:
            assert call.args[3]["embedding_model"] == "nemo-titanet"
            assert call.args[3]["profile_match_threshold"] == 0.72

    summary_capability.assert_not_called()
    for operation in (
        summary_prepare, summary_run, assistant_prepare, assistant_run,
        rag_preload, rag_rebuild, webhook_worker,
    ):
        operation.assert_not_awaited()


@pytest.mark.parametrize("failing_stage", ["transcribe", "diarize"])
def test_standard_capture_retains_wav_for_retry_after_processing_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_stage: str
) -> None:
    backend = ContinuousCaptureBackend()
    engine = FakeTranscriptionEngine()
    diarizer = FakeDiarizationEngine()
    component = engine if failing_stage == "transcribe" else diarizer
    original_worker = getattr(component, failing_stage)
    should_fail = True

    async def fail_once(*args: Any, **kwargs: Any) -> Any:
        nonlocal should_fail
        if should_fail:
            should_fail = False
            raise CapabilityUnavailableError("Synthetic model failure")
        return await original_worker(*args, **kwargs)

    monkeypatch.setattr(component, failing_stage, fail_once)
    if failing_stage == "transcribe":
        capability = engine.capability
        monkeypatch.setattr(
            engine, "capability",
            lambda: {**capability(), "installed_models": []} if should_fail else capability(),
        )
    with TestClient(
        create_app(
            AppSettings(data_dir=tmp_path / "failed-capture", testing=True, open_browser=False),
            transcription_engine=engine,
            audio_normalizer=FakeNormalizer(),
            audio_capture_backend=backend,
            diarization_engine=diarizer,
        )
    ) as client:
        started = client.post("/api/capture/sessions", json={"source_id": backend.source.id})
        assert started.status_code == 201, started.text
        session = started.json()
        backend.feed(b"\x01\x00" * 8000)
        stopped = client.post(f"/api/capture/sessions/{session['session_id']}/stop")
        assert stopped.status_code == 200, stopped.text
        meeting_id = session["meeting_id"]
        container = client.app.state.container
        recording = container.recordings.get(stopped.json()["recording"]["id"])
        assert recording is not None
        path = Path(recording.local_path)
        capture_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        assert capture_hash == recording.sha256
        for _ in range(100):
            jobs = client.get(f"/api/jobs?meeting_id={meeting_id}").json()
            if any(j["job_type"] == failing_stage and j["status"] == "failed" for j in jobs):
                break
            time.sleep(0.02)
        else:
            raise AssertionError(f"{failing_stage} failed job was not recorded")
        assert client.get("/api/capture/session").json() is None

        retry = client.post(f"/api/meetings/{meeting_id}/transcriptions", json={"postprocess": True})
        assert retry.status_code == 202, retry.text
        retry_id = retry.json()["transcription"]["id"]
        assert _wait_for_job(client, retry.json()["job"]["uuid"])["status"] == "completed"
        for _ in range(100):
            jobs = client.get(f"/api/jobs?meeting_id={meeting_id}").json()
            if any(
                j["job_type"] == "diarize" and j["status"] == "completed"
                and j["payload"]["transcription_id"] == retry_id
                for j in jobs
            ):
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Retried diarization did not finish")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == capture_hash


def test_live_capture_pause_stop_and_transcribe(
    tmp_path: Path, simulated_generation, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = FakeTranscriptionEngine()
    engine.name = "faster-whisper"
    capability = engine.capability()
    monkeypatch.setattr(engine, "capability", lambda: {
        **capability, "installed_models": ["base", "turbo"],
    })
    run = AsyncMock(wraps=engine.transcribe)
    monkeypatch.setattr(engine, "transcribe", run)
    backend = FakeCaptureBackend()
    control_threads: list[int] = []

    def track_control_thread(method):
        def tracked(*args, **kwargs):
            control_threads.append(threading.get_ident())
            return method(*args, **kwargs)

        return tracked

    for operation in ("start", "pause", "resume", "stop"):
        monkeypatch.setattr(backend, operation, track_control_thread(getattr(backend, operation)))
    settings = AppSettings(
        data_dir=tmp_path / "capture-data",
        testing=True,
        open_browser=False,
        log_level="WARNING",
    )
    with TestClient(
        create_app(
            settings,
            transcription_engine=engine,
            audio_normalizer=FakeNormalizer(),
            audio_capture_backend=backend,
            diarization_engine=FakeDiarizationEngine(),
            summary_engine=FakeSummaryEngine(),
            audio_range_exporter=FakeAudioRangeExporter(),
        )
    ) as client:
        saved = client.put("/api/settings", json={
            "summary_engine": {"provider": "local"},
            "final_transcription_engine": "faster-whisper",
            "final_transcription_profile": "whisper-turbo",
        })
        assert saved.is_success
        sources = client.get("/api/audio/sources")
        assert sources.status_code == 200
        assert sources.json()["capability"]["platform"] == "TestOS"
        assert sources.json()["sources"][0]["name"] == "Studio microphone"
        level = client.get("/api/audio/sources/fake:microphone:0/level")
        assert level.status_code == 200
        assert level.json() == {"source_id": "fake:microphone:0", "level": 0.42}

        started = client.post(
            "/api/capture/sessions",
            json={
                "source_id": "fake:microphone:0",
                "title": "Customer interview",
                "profile_id": "whisper-base",
                "language": "en",
                "live_transcription": True,
            },
        )
        assert started.status_code == 201, started.text
        session = started.json()
        assert session["state"] == "recording"
        assert session["title"] == "Customer interview"
        assert session["transcription_id"] > 0
        live_meeting = client.get(f"/api/meetings/{session['meeting_id']}").json()
        assert live_meeting["started_at"] is not None

        for _ in range(100):
            current = client.get("/api/capture/session")
            assert current.status_code == 200
            if current.json()["segment_count"] > 0:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Live segment did not appear during capture")
        assert current.json()["level"] == 0.42
        assert current.json()["realtime_status"] == "live"
        live_detail = client.get(f"/api/transcriptions/{session['transcription_id']}").json()
        assert live_detail["transcription"]["status"] == "running"
        assert live_detail["transcription"]["model"] == "base"
        assert live_detail["segments"][0]["text"] == "Captured locally."
        assert live_detail["segments"][0]["is_final"] is False
        assert run.await_args.args[0].keep_model_loaded is True

        paused = client.post(f"/api/capture/sessions/{session['session_id']}/pause")
        assert paused.status_code == 200
        assert paused.json()["state"] == "paused"

        resumed = client.post(f"/api/capture/sessions/{session['session_id']}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["state"] == "recording"

        stopped = client.post(f"/api/capture/sessions/{session['session_id']}/stop")
        assert stopped.status_code == 200
        assert len(control_threads) == 4
        assert len(set(control_threads)) == 1
        payload = stopped.json()
        assert payload["session"]["state"] == "stopped"
        assert payload["recording"]["metadata"]["capture_source_name"] == "Studio microphone"
        assert payload["transcription"]["title"] == "Customer interview"
        assert payload["transcription"]["id"] == session["transcription_id"]
        stopped_meeting = client.get(f"/api/meetings/{session['meeting_id']}").json()
        assert stopped_meeting["ended_at"] is not None
        assert stopped_meeting["duration_ms"] == 500
        assert len(client.get(f"/api/meetings/{session['meeting_id']}/transcriptions").json()) == 1

        terminal = _wait_for_job(client, payload["transcription_job"]["uuid"])
        assert terminal["status"] == "completed"
        assert terminal["payload"]["postprocess"] is True
        assert run.await_args.args[0].keep_model_loaded is False
        assert run.await_args.args[0].model == "turbo"
        for _ in range(100):
            workflow_jobs = client.get(f"/api/jobs?meeting_id={session['meeting_id']}").json()
            summary_job = next(
                (job for job in workflow_jobs if job["job_type"] == "summarize"),
                None,
            )
            if summary_job and summary_job["status"] in {"completed", "failed"}:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Post-processing did not reach the summary stage")
        assert summary_job["status"] == "completed"
        rebuilt = client.post(
            f"/api/transcriptions/{payload['transcription']['id']}/diarize",
            json={"speaker_count": 1},
        )
        assert rebuilt.status_code == 202
        assert rebuilt.json()["payload"]["speaker_count"] == 1
        assert rebuilt.json()["payload"]["postprocess"] is False
        assert _wait_for_job(client, rebuilt.json()["uuid"])["status"] == "completed"
        invalid_rebuild = client.post(
            f"/api/transcriptions/{payload['transcription']['id']}/diarize",
            json={"speaker_count": 21},
        )
        assert invalid_rebuild.status_code == 422
        plugin_runs = client.get("/api/plugins/executions").json()
        assert any(
            run["plugin_id"] == "meet2notes.analysis-cleanup"
            and run["hook"] == "analysis.before"
            and run["status"] == "completed"
            for run in plugin_runs
        )
        assert any(job["job_type"] == "diarize" for job in workflow_jobs)
        detail = client.get(f"/api/transcriptions/{payload['transcription']['id']}").json()
        assert detail["transcription"]["model"] == "turbo"
        assert detail["transcription"]["settings"]["profile_id"] == "whisper-turbo"
        assert detail["transcription"]["settings"]["live_profile_id"] == "whisper-base"
        assert detail["segments"][0]["text"] == "Captured locally."
        assert detail["segments"][0]["speaker_id"] is not None
        summaries = client.get(f"/api/meetings/{session['meeting_id']}/summaries").json()
        assert summaries[0]["content_markdown"].startswith("# Summary")

        # A stopped capture must release the backend so the source picker can
        # be opened immediately for the next transcription.
        refreshed_sources = client.get("/api/audio/sources")
        assert refreshed_sources.status_code == 200
        assert refreshed_sources.json()["sources"][0]["id"] == "fake:microphone:0"


def test_rebuild_speakers_splits_timed_words_and_preserves_edits(tmp_path: Path) -> None:
    class MixedTurns(FakeDiarizationEngine):
        async def diarize(self, audio_path, config, progress, is_cancelled):
            assert audio_path.is_file()
            return [
                DiarizationSegment(0, 1100, 0),
                DiarizationSegment(700, 3000, 1),
                DiarizationSegment(3500, 4600, 1),
                DiarizationSegment(4500, 5100, 0),
            ]

    path = tmp_path / "normalized.wav"
    settings = AppSettings(data_dir=tmp_path / "capture-data", testing=True, open_browser=False)
    setup = create_app(
        settings,
        diarization_engine=MixedTurns(),
        audio_range_exporter=FakeAudioRangeExporter(
            ((700, 1500), (3500, 4600)), expected_source=path,
        ),
    )
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(6 * 16000 * 2))
    words = [
        {"word": " Sí,", "start": 0.1, "end": 0.6},
        {"word": " espera.", "start": 0.7, "end": 1.3},
        {"word": " Otra", "start": 1.5, "end": 1.9},
        {"word": " frase.", "start": 2.0, "end": 2.6},
    ]
    edited_words = [{"word": " Borrador", "start": 3.6, "end": 4.1}]

    with TestClient(setup) as client:
        meeting = client.post("/api/meetings", json={"title": "Synthetic rebuild"}).json()
        container = client.app.state.container
        recording = container.recordings.create(
            meeting_id=meeting["id"], role="normalized", local_path=str(path),
            original_filename=path.name, media_type="audio/wav", size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        transcription = container.transcriptions.create(
            meeting_id=meeting["id"], title="Synthetic version", engine="test", model="test",
            language="es", settings={},
        )
        original = "  Sí, espera. Otra frase.  "
        container.transcriptions.complete(
            transcription.id, language="es", normalized_recording_id=recording.id,
            segments=[
                SegmentDraft(0, 0, 3000, original, metadata={"words": words}),
                SegmentDraft(
                    1, 3500, 5000, "Edición del usuario", metadata={"words": edited_words},
                ),
            ],
        )
        before = container.transcriptions.segments(transcription.id)
        endpoint = f"/api/transcriptions/{transcription.id}"

        def rebuild() -> dict[str, Any]:
            response = client.post(f"{endpoint}/diarize", json={})
            assert response.status_code == 202, response.text
            job = _wait_for_job(client, response.json()["uuid"])
            assert job["status"] == "completed", job
            assert job["result"]["assigned_segments"] == 3
            return client.get(endpoint).json()

        first = rebuild()
        assert first["transcription"]["normalized_recording_id"] == recording.id
        assert first["transcription"]["diarization_recording_id"] == recording.id
        segments = first["segments"]
        assert [segment["segment_index"] for segment in segments] == [0, 1, 2, 3]
        assert [(segment["start_ms"], segment["end_ms"]) for segment in segments] == [
            (0, 600), (700, 1300), (1500, 3000), (3500, 5000),
        ]
        assert "".join(segment["text"] for segment in segments[:3]) == original
        assert [word for segment in segments[:3] for word in segment["metadata"]["words"]] == words
        assert segments[0]["id"] == before[0].id and segments[3]["id"] == before[1].id
        assert segments[3]["text"] == "Edición del usuario"
        assert segments[3]["metadata"]["words"] == edited_words
        assert segments[1]["speaker_id"] is None
        assert segments[0]["speaker_id"] != segments[2]["speaker_id"]
        assert segments[2]["speaker_id"] == segments[3]["speaker_id"]

        speaker_id = segments[2]["speaker_id"]
        profile = container.speaker_profiles.create(name="Voz confirmada", sample_path=None)
        identity = client.patch(
            f"{endpoint}/speakers/{speaker_id}/identity", json={"profile_id": profile.id},
        )
        assert identity.is_success
        rebuilt = rebuild()
        assert [segment["id"] for segment in rebuilt["segments"]] == [s["id"] for s in segments]
        assert rebuilt["segments"][1]["speaker_id"] is None
        speaker = next(
            s for s in rebuilt["speakers"] if s["id"] == rebuilt["segments"][2]["speaker_id"]
        )
        assert (speaker["display_name"], speaker["profile_id"]) == ("Voz confirmada", profile.id)

        pending, assigned = rebuilt["segments"][1:3]
        pending_url = f"/api/transcript-segments/{pending['id']}/speaker"
        assigned_url = f"/api/transcript-segments/{assigned['id']}/speaker"
        assert client.patch(pending_url, json={"speaker_id": 999999}).status_code == 422
        assert client.patch(pending_url, json={}).status_code == 422
        rejected = client.patch(
            pending_url, json={"speaker_id": speaker["id"]},
            headers={"Origin": "https://untrusted.example"},
        )
        assert rejected.status_code == 403
        corrected = client.patch(pending_url, json={"speaker_id": speaker["id"]})
        assert corrected.is_success, corrected.text
        assert corrected.json()["speaker_id"] == speaker["id"]
        cleared = client.patch(assigned_url, json={"speaker_id": None})
        assert cleared.is_success and cleared.json()["speaker_id"] is None
        speaker_a_url = f"{endpoint}/speakers/{rebuilt['segments'][0]['speaker_id']}"
        speaker_b_url = f"{endpoint}/speakers/{speaker['id']}"
        text_a = client.get(f"{speaker_a_url}/text")
        text_b = client.get(f"{speaker_b_url}/text")
        assert text_a.is_success and text_b.is_success
        assert "espera." not in text_a.text and text_b.text.count("espera.") == 1
        assert "Otra frase." not in text_a.text + text_b.text
        assert client.get(f"{speaker_a_url}/audio-ranges").json() == [
            {"start_ms": 0, "end_ms": 700},
            {"start_ms": 4500, "end_ms": 5100},
        ]
        assert client.get(f"{speaker_b_url}/audio-ranges").json() == [
            {"start_ms": 700, "end_ms": 1500},
            {"start_ms": 3500, "end_ms": 4600},
        ]
        newer = tmp_path / "newer.wav"
        newer.write_bytes(_wav_bytes())
        container.recordings.create(
            meeting_id=meeting["id"], role="normalized", local_path=str(newer),
            original_filename=newer.name, media_type="audio/wav", size_bytes=newer.stat().st_size,
            sha256=hashlib.sha256(newer.read_bytes()).hexdigest(),
        )
        download = client.get(f"{speaker_b_url}/audio")
        assert download.is_success and download.content == b"speaker-audio"
        assert client.get(endpoint).json()["speaker_turns"] == rebuilt["speaker_turns"]
        after = rebuild()
        corrected_after, cleared_after = after["segments"][1:3]
        assert corrected_after["speaker_id"] == after["segments"][3]["speaker_id"]
        assert cleared_after["speaker_id"] is None
        for original_segment, saved in ((pending, corrected_after), (assigned, cleared_after)):
            for key in ("id", "text", "start_ms", "end_ms"):
                assert saved[key] == original_segment[key]
            assert saved["metadata"]["words"] == original_segment["metadata"]["words"]


def test_stop_releases_capture_while_live_transcription_is_pending(tmp_path: Path) -> None:
    class BlockingTranscriptionEngine(FakeTranscriptionEngine):
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def transcribe(
            self,
            request: TranscriptionEngineRequest,
            progress: ProgressReporter,
            is_cancelled: CancellationCheck,
            segment_ready: SegmentReporter,
        ) -> TranscriptionResult:
            self.started.set()
            await self.release.wait()
            return await super().transcribe(request, progress, is_cancelled, segment_ready)

    engine = BlockingTranscriptionEngine()
    backend = FakeCaptureBackend()
    app = create_app(
        AppSettings(data_dir=tmp_path / "capture-data", testing=True, open_browser=False),
        transcription_engine=engine,
        audio_normalizer=FakeNormalizer(),
        audio_capture_backend=backend,
    )
    with TestClient(app) as client:
        started = client.post(
            "/api/capture/sessions",
            json={"source_id": backend.source.id, "live_transcription": True},
        )
        assert started.status_code == 201
        session_id = started.json()["session_id"]

        async def stop_while_transcribing() -> str:
            await asyncio.wait_for(engine.started.wait(), timeout=5)
            service = app.state.container.capture_service
            stop = asyncio.create_task(service.stop(session_id, final_transcription=False))
            try:
                await asyncio.sleep(0)
                assert backend.status() is None
                assert not stop.done()
                finalizing = service.status()
                assert finalizing is not None
                assert finalizing.state == "stopped"
                assert finalizing.realtime_status == "finalizing"
                assert finalizing.elapsed_ms == 500
                assert finalizing.level == 0.0
                assert finalizing.source_levels == {backend.source.id: 0.0}
            finally:
                engine.release.set()
                stopped, _, _, _, transcription_job = await stop
            assert stopped.state == "stopped"
            assert stopped.segment_count == 1
            return transcription_job.uuid

        assert client.portal is not None
        job_id = client.portal.call(stop_while_transcribing)
        assert client.get("/api/capture/session").json() is None
        assert _wait_for_job(client, job_id)["status"] == "completed"


def test_live_capture_can_be_discarded_before_postprocessing(tmp_path: Path) -> None:
    settings = AppSettings(
        data_dir=tmp_path / "discard-live-capture-data",
        testing=True,
        open_browser=False,
        log_level="WARNING",
    )
    with TestClient(
        create_app(
            settings,
            transcription_engine=FakeTranscriptionEngine(),
            audio_normalizer=FakeNormalizer(),
            audio_capture_backend=FakeCaptureBackend(),
            diarization_engine=FakeDiarizationEngine(),
            summary_engine=FakeSummaryEngine(),
            audio_range_exporter=FakeAudioRangeExporter(),
        )
    ) as client:
        started = client.post(
            "/api/capture/sessions",
            json={"source_id": "fake:microphone:0", "title": "Discard this meeting",
                  "live_transcription": True},
        )
        assert started.status_code == 201
        session = started.json()

        discarded = client.post(f"/api/capture/sessions/{session['session_id']}/discard")

        assert discarded.status_code == 204
        assert client.get("/api/capture/session").json() is None
        assert client.get(f"/api/meetings/{session['meeting_id']}").status_code == 404

        restarted = client.post(
            "/api/capture/sessions",
            json={"source_id": "fake:microphone:0", "title": "Fresh meeting",
                  "live_transcription": True},
        )
        assert restarted.status_code == 201
        assert restarted.json()["meeting_id"] != session["meeting_id"]


def test_live_capture_can_keep_the_live_text_without_postprocessing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = FakeTranscriptionEngine()
    engine.name = "faster-whisper"
    unload = Mock(wraps=engine.unload)
    monkeypatch.setattr(engine, "unload", unload)
    settings = AppSettings(
        data_dir=tmp_path / "capture-without-final-pass-data",
        testing=True,
        open_browser=False,
        log_level="WARNING",
    )
    with TestClient(
        create_app(
            settings,
            transcription_engine=engine,
            audio_normalizer=FakeNormalizer(),
            audio_capture_backend=FakeCaptureBackend(),
            diarization_engine=FakeDiarizationEngine(),
            summary_engine=FakeSummaryEngine(),
            audio_range_exporter=FakeAudioRangeExporter(),
        )
    ) as client:
        started = client.post(
            "/api/capture/sessions",
            json={"source_id": "fake:microphone:0", "title": "Quick note",
                  "live_transcription": True},
        )
        assert started.status_code == 201
        session = started.json()
        for _ in range(100):
            live = client.get("/api/capture/session").json()
            if live["segment_count"]:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Live segment did not appear during capture")

        live_detail = client.get(f"/api/transcriptions/{session['transcription_id']}").json()
        stopped = client.post(
            f"/api/capture/sessions/{session['session_id']}/stop",
            json={
                "final_transcription": False,
                "postprocess_options": {
                    "diarization": False,
                    "speaker_count": None,
                    "summary": False,
                },
            },
        )
        assert stopped.status_code == 200
        job = _wait_for_job(client, stopped.json()["transcription_job"]["uuid"])
        assert job["status"] == "completed"
        assert job["payload"]["skip_final_pass"] is True
        unload.assert_called_once()
        assert job["payload"]["postprocess_options"] == {
            "diarization": False,
            "speaker_count": None,
            "summary": False,
            "summary_template_id": None,
        }
        jobs = client.get(f"/api/jobs?meeting_id={session['meeting_id']}").json()
        assert {item["job_type"] for item in jobs} == {"import_media", "transcribe"}
        detail = client.get(f"/api/transcriptions/{session['transcription_id']}").json()
        assert detail["transcription"]["status"] == "completed"
        assert detail["transcription"]["model"] == live_detail["transcription"]["model"]
        assert detail["transcription"]["settings"] == live_detail["transcription"]["settings"]
        assert detail["segments"][0]["is_final"] is True


def test_imported_media_runs_complete_meeting_pipeline(
    tmp_path: Path, simulated_generation
) -> None:
    settings = AppSettings(
        data_dir=tmp_path / "import-pipeline-data",
        testing=True,
        open_browser=False,
        log_level="WARNING",
    )
    summary_engine = FakeSummaryEngine(expected_template_name="Daily Stand-up")
    with TestClient(
        create_app(
            settings,
            transcription_engine=FakeTranscriptionEngine(),
            audio_normalizer=FakeNormalizer(),
            diarization_engine=FakeDiarizationEngine(),
            summary_engine=summary_engine,
            audio_range_exporter=FakeAudioRangeExporter(),
        )
    ) as client:
        saved = client.put("/api/settings", json={"summary_engine": {"provider": "local"}})
        assert saved.is_success
        daily_format = next(
            item
            for item in client.get("/api/summary-templates").json()
            if item["name"] == "Daily Stand-up"
        )
        meeting = client.post(
            "/api/meetings",
            json={"title": "Imported interview", "source_type": "imported"},
        ).json()
        imported = client.post(
            f"/api/meetings/{meeting['id']}/import",
            files={"file": ("interview.wav", _wav_bytes(), "audio/wav")},
        )
        assert imported.status_code == 202

        started = client.post(
            f"/api/meetings/{meeting['id']}/transcriptions",
            json={
                "profile_id": "balanced",
                "language": "en",
                "postprocess": True,
                "postprocess_options": {
                    "diarization": True,
                    "speaker_count": None,
                    "summary": True,
                    "summary_template_id": daily_format["id"],
                },
            },
        )
        assert started.status_code == 202
        transcription_job = started.json()["job"]
        assert transcription_job["payload"]["postprocess"] is True

        for _ in range(150):
            workflow_jobs = client.get(f"/api/jobs?meeting_id={meeting['id']}").json()
            summary_job = next(
                (job for job in workflow_jobs if job["job_type"] == "summarize"),
                None,
            )
            if summary_job and summary_job["status"] in {"completed", "failed"}:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Imported media pipeline did not finish")

        assert summary_job["status"] == "completed"
        assert summary_job["payload"]["summary_template"]["name"] == "Daily Stand-up"
        assert {job["job_type"] for job in workflow_jobs} >= {
            "import_media",
            "transcribe",
            "diarize",
            "summarize",
        }
        assert all(
            job["payload"].get("postprocess")
            for job in workflow_jobs
            if job["job_type"] in {"transcribe", "diarize", "summarize"}
        )
        detail = client.get(f"/api/transcriptions/{started.json()['transcription']['id']}").json()
        assert detail["segments"][0]["speaker_id"] is not None
        assert detail["speakers"][0]["display_name"] == "Speaker 1"
        assert detail["speakers"][0]["talk_time_ms"] == 500
        assert detail["speaker_turns"][0]["start_ms"] == 0
        speaker_id = detail["speakers"][0]["id"]
        renamed = client.patch(
            f"/api/speakers/{speaker_id}",
            json={"display_name": "Esteban"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["display_name"] == "Esteban"
        refreshed = client.get(
            f"/api/transcriptions/{started.json()['transcription']['id']}"
        ).json()
        assert refreshed["speakers"][0]["display_name"] == "Esteban"
        speaker_audio = client.get(
            f"/api/transcriptions/{started.json()['transcription']['id']}"
            f"/speakers/{speaker_id}/audio?format=mp3"
        )
        assert speaker_audio.status_code == 200
        assert speaker_audio.content == b"speaker-audio"
        assert speaker_audio.headers["content-type"].startswith("audio/mpeg")
        speaker_text = client.get(
            f"/api/transcriptions/{started.json()['transcription']['id']}"
            f"/speakers/{speaker_id}/text"
        )
        assert speaker_text.status_code == 200
        assert speaker_text.text == "Esteban\n\nCaptured locally.\n"
        speaker_summary = client.post(
            f"/api/transcriptions/{started.json()['transcription']['id']}"
            f"/speakers/{speaker_id}/summary"
        )
        assert speaker_summary.status_code == 202
        speaker_summary_job = _wait_for_job(
            client,
            speaker_summary.json()["job"]["uuid"],
        )
        assert speaker_summary_job["status"] == "completed"
        summarized = client.get(
            f"/api/transcriptions/{started.json()['transcription']['id']}"
        ).json()["speakers"][0]
        assert summarized["summary_status"] == "completed"
        assert summarized["summary_markdown"].startswith("# Summary")
        summaries = client.get(f"/api/meetings/{meeting['id']}/summaries").json()
        assert summaries[0]["status"] == "completed"
        edited_notes = "# Edited notes\n\n- Added by the meeting owner."
        edited = client.patch(
            f"/api/summaries/{summaries[0]['id']}",
            json={"content_markdown": edited_notes},
        )
        assert edited.status_code == 200
        assert edited.json()["content_markdown"] == edited_notes
        assert edited.json()["structured"]["manual_edit"]["original_content_markdown"].startswith(
            "# Summary"
        )
        assert edited.json()["structured"]["manual_edit"]["edited_at"]

        rebuilt = client.post(
            f"/api/transcriptions/{started.json()['transcription']['id']}/summaries",
            json={"template_id": daily_format["id"]},
        )
        assert rebuilt.status_code == 202
        assert rebuilt.json()["summary"]["template_id"] == daily_format["id"]
        rebuilt_job = _wait_for_job(client, rebuilt.json()["job"]["uuid"])
        assert rebuilt_job["status"] == "completed"
        rebuilt_summaries = client.get(f"/api/meetings/{meeting['id']}/summaries").json()
        assert rebuilt_summaries[0]["id"] == rebuilt.json()["summary"]["id"]
        assert rebuilt_summaries[0]["content_markdown"].startswith("# Summary")
        assert any(item["content_markdown"] == edited_notes for item in rebuilt_summaries)

        saved_meeting = client.get(f"/api/meetings/{meeting['id']}").json()
        assert saved_meeting["started_at"] is not None
        library = client.get("/meetings")
        assert f'data-local-time="{saved_meeting["started_at"]}"' in library.text


def test_graceful_close_during_synthetic_capture(tmp_path):
    settings = AppSettings(data_dir=tmp_path / "library", testing=True,
                           open_browser=False, log_level="WARNING")
    backend = ContinuousCaptureBackend()

    def app(audio):
        return create_app(
            settings, transcription_engine=FakeTranscriptionEngine(),
            audio_normalizer=FakeNormalizer(), audio_capture_backend=audio,
            diarization_engine=FakeDiarizationEngine(),
        )

    with TestClient(app(backend)) as client:
        reply = client.post("/api/capture/sessions", json={
            "source_id": backend.source.id, "title": "Cierre sintetico",
            "live_transcription": False,
        })
        assert reply.status_code == 201
        original_id = reply.json()["meeting_id"]
        destination = Path(backend.status().destination)
        for _ in range(2):
            backend.feed(b"\x01\x00" * 16000)

    assert backend.status() is None
    with wave.open(str(destination), "rb") as wav:
        assert wav.getnframes() == 2 * 16000
        assert wav.getframerate() == 16000

    replacement = FakeCaptureBackend()
    with TestClient(app(replacement)) as client:
        assert client.get("/api/capture/session").json() is None
        container = client.app.state.container
        with container.database.read() as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            rows = connection.execute(
                "SELECT local_path, duration_ms FROM recordings WHERE meeting_id=?",
                (original_id,),
            ).fetchall()
            assert len(rows) == 1
            assert Path(rows[0][0]) == destination and rows[0][1] == 2000
        assert client.get(f"/api/meetings/{original_id}").json()["status"] == "ready"
        reply = client.post("/api/capture/sessions", json={
            "source_id": replacement.source.id, "title": "Nueva captura",
            "live_transcription": False,
        })
        assert reply.status_code == 201
        assert reply.json()["meeting_id"] != original_id
