from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_meeting_ai.adapters.audio_capture.windows_wasapi import (
    WindowsWasapiCaptureBackend,
    _default_input_device,
    _default_loopback_index,
    _prefer_native_sources,
)
from local_meeting_ai.application.capture_service import _trim_duplicate_prefix
from local_meeting_ai.domain.entities import AudioCaptureSource
from local_meeting_ai.domain.errors import CapabilityUnavailableError


def _source(
    source_id: str,
    name: str,
    host_api: str,
    *,
    is_loopback: bool = False,
) -> AudioCaptureSource:
    return AudioCaptureSource(
        id=source_id,
        name=name,
        kind="system" if is_loopback else "microphone",
        backend="wasapi",
        host_api=host_api,
        channels=2,
        sample_rate=48000,
        is_loopback=is_loopback,
    )


def test_windows_source_list_prefers_wasapi_and_keeps_loopback_endpoints() -> None:
    sources = _prefer_native_sources(
        [
            _source("mme", "Studio microphone", "MME"),
            _source("directsound", "Studio microphone", "Windows DirectSound"),
            _source("wasapi", "Studio microphone", "Windows WASAPI"),
            _source("mapper", "Microsoft Sound Mapper - Input", "MME"),
            _source(
                "loopback",
                "Speakers · System audio",
                "Windows WASAPI",
                is_loopback=True,
            ),
        ]
    )

    assert [source.id for source in sources] == ["wasapi", "loopback"]


def test_invalid_windows_default_output_does_not_break_source_discovery() -> None:
    class InvalidDefaultManager:
        def get_default_wasapi_loopback(self) -> object:
            raise ValueError("`info_dict` must represent an output device")

    assert _default_loopback_index(InvalidDefaultManager()) == -1


def test_windows_default_input_prefers_wasapi_over_legacy_audio() -> None:
    manager = SimpleNamespace(
        get_default_wasapi_device=lambda **_: {"index": 9, "maxInputChannels": 2},
        get_default_input_device_info=lambda: {"index": 1},
    )
    assert _default_input_device(manager)["index"] == 9

    manager.get_default_wasapi_device = lambda **_: {"index": 10, "maxInputChannels": 0}
    assert _default_input_device(manager)["index"] == 1


def test_windows_start_reports_unavailable_audio_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class UnavailableManager:
        terminated = False

        def open(self, **_: object) -> None:
            raise OSError(-9999, "Unanticipated host error")

        def terminate(self) -> None:
            self.terminated = True

    manager = UnavailableManager()
    backend = WindowsWasapiCaptureBackend()
    source = _source("pyaudio:1", "Studio microphone", "MME")
    module = SimpleNamespace(PyAudio=lambda: manager, get_sample_size=lambda _: 2, paInt16=8)
    monkeypatch.setattr(backend, "_module", lambda: module)
    monkeypatch.setattr(backend, "list_sources", lambda: [source])
    destination = tmp_path / "test.wav"

    with pytest.raises(CapabilityUnavailableError, match=r"Studio microphone.*-9999"):
        backend.start(session_id="one", source_id=source.id, destination=destination)

    assert manager.terminated
    assert not destination.exists()
    assert backend.status() is None


def test_windows_stop_saves_audio_when_paused_stream_is_already_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = Mock()
    stream.is_stopped.side_effect = OSError(-9988, "Stream closed")
    manager = Mock()
    manager.open.return_value = stream
    module = SimpleNamespace(
        PyAudio=lambda: manager, get_sample_size=lambda _: 2,
        paInt16=8, paContinue=0, paBadStreamPtr=-9988,
    )
    backend = WindowsWasapiCaptureBackend()
    source = _source("pyaudio:9", "Studio microphone", "Windows WASAPI")
    monkeypatch.setattr(backend, "_module", lambda: module)
    monkeypatch.setattr(backend, "list_sources", lambda: [source])
    destination = tmp_path / "captured.wav"

    backend.start(session_id="one", source_id=source.id, destination=destination)
    callback = manager.open.call_args.kwargs["stream_callback"]
    pcm = b"\x01\x00\x02\x00" * 10
    callback(pcm, 10, {}, 0)
    backend.pause()
    captured = backend.stop()

    assert captured.path == destination
    assert backend.status() is None
    stream.stop_stream.assert_called_once()
    stream.close.assert_called_once()
    manager.terminate.assert_called_once()
    with wave.open(str(destination), "rb") as recording:
        assert recording.readframes(recording.getnframes()) == pcm


@pytest.mark.parametrize("resume_result", ["same_stream", "reopened", "unavailable"])
def test_windows_resume_preserves_frames_from_successful_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resume_result: str,
) -> None:
    original, replacement = Mock(), Mock()
    original.is_stopped.side_effect = OSError(-9988, "Stream closed")
    replacement.is_stopped.return_value = False
    manager = Mock()
    module = SimpleNamespace(
        PyAudio=lambda: manager, get_sample_size=lambda _: 2, paInt16=8,
        paContinue=0, paBadStreamPtr=-9988, paUnanticipatedHostError=-9999,
    )
    backend = WindowsWasapiCaptureBackend()
    source = _source("pyaudio:9", "Studio microphone", "Windows WASAPI")
    monkeypatch.setattr(backend, "_module", lambda: module)
    monkeypatch.setattr(backend, "list_sources", lambda: [source])
    destination = tmp_path / "captured.wav"
    first = b"\x01\x00\x02\x00" * 10
    second = b"\x03\x00\x04\x00" * 10
    third = b"\x05\x00\x06\x00" * 10
    failed_attempt = b"\x07\x00\x08\x00" * 10
    manager.open.return_value = original

    backend.start(session_id="one", source_id=source.id, destination=destination)
    original_callback = manager.open.call_args.kwargs["stream_callback"]
    original_callback(first, 10, {}, 0)
    backend.pause()

    def start_original():
        if resume_result == "same_stream":
            original_callback(second, 10, {}, 0)
        else:
            original_callback(failed_attempt, 10, {}, 0)
            raise OSError(-9999, "Unanticipated host error")

    def reopen(**options):
        if resume_result == "unavailable":
            options["stream_callback"](failed_attempt, 10, {}, 0)
            raise OSError(-9996, "Invalid device")
        options["stream_callback"](second, 10, {}, 0)
        return replacement

    original.start_stream.side_effect = start_original
    manager.open.side_effect = reopen
    if resume_result != "unavailable":
        resumed = backend.resume()
        assert resumed.state == "recording"
        assert resumed.session_id == "one"
        manager.open.call_args.kwargs["stream_callback"](third, 10, {}, 0)
    else:
        with pytest.raises(CapabilityUnavailableError, match=r"Could not resume.*-9996"):
            backend.resume()
        assert backend.status().state == "paused"

    if resume_result == "same_stream":
        manager.open.assert_called_once()
    else:
        first_open, second_open = (call.kwargs for call in manager.open.call_args_list)
        for key in ("input_device_index", "channels", "rate", "format"):
            assert second_open[key] == first_open[key]
    expected = first if resume_result == "unavailable" else first + second + third
    buffered = backend.drain_frames()
    assert buffered is not None
    assert buffered.pcm_s16le == expected
    assert backend.stop().path == destination
    with wave.open(str(destination), "rb") as recording:
        assert recording.readframes(recording.getnframes()) == expected
    assert backend.status() is None


def test_realtime_overlap_removes_only_the_repeated_prefix() -> None:
    assert (
        _trim_duplicate_prefix(
            "the launch is approved for Monday",
            "We agreed that the launch is approved",
        )
        == "for Monday"
    )
    assert _trim_duplicate_prefix("A new point", "Previous discussion") == "A new point"
