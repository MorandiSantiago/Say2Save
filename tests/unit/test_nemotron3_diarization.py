from __future__ import annotations

import io
import json
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_meeting_ai.adapters.diarization.nemotron3 import (
    LIBROSA_REQUIREMENT,
    MODEL_REVISION,
    RUNTIME_CHECK,
    TRANSFORMERS_REVISION,
    Nemotron3DiarizationEngine,
)
from local_meeting_ai.adapters.diarization.nemotron3_worker import audio_chunks, clip_segments
from local_meeting_ai.domain.errors import CapabilityUnavailableError, JobCancelledError


@pytest.fixture
def engine(tmp_path):
    instance = Nemotron3DiarizationEngine(tmp_path)
    yield instance
    instance._process = None
    instance.shutdown()


def test_installed_requires_matching_revisions_and_successful_cpu_check(engine):
    engine._runtime_python().parent.mkdir(parents=True)
    engine._runtime_python().touch()
    engine._marker_path().write_text(json.dumps([TRANSFORMERS_REVISION, MODEL_REVISION]))
    assert not engine.capability()["installed"]
    engine.cache_dir.mkdir(parents=True)
    (engine.cache_dir / "model.safetensors").touch()
    assert not engine.capability()["installed"]
    engine._marker_path().write_text(json.dumps([TRANSFORMERS_REVISION, MODEL_REVISION, RUNTIME_CHECK]))
    assert engine.capability()["installed"]
    engine._marker_path().write_text('["old runtime", "old model"]')
    assert not engine.capability()["installed"]


def test_legacy_runtime_repairs_only_librosa_and_reuses_weights(engine, monkeypatch):
    engine._runtime_python().parent.mkdir(parents=True)
    engine._runtime_python().touch()
    engine.cache_dir.mkdir(parents=True)
    weights = engine.cache_dir / "model.safetensors"
    weights.write_bytes(b"existing weights")
    engine._marker_path().write_text(json.dumps([TRANSFORMERS_REVISION, MODEL_REVISION]))
    prepare_environment = Mock()
    monkeypatch.setattr(engine, "_prepare_runtime_environment", prepare_environment)

    def run(command, *, offline=False):
        assert not engine.capability()["installed"]
        assert "--download" not in command

    install = Mock(side_effect=run)
    monkeypatch.setattr(engine, "_run_install", install)
    with pytest.raises(CapabilityUnavailableError, match="Install NVIDIA"):
        engine._prepare_sync({}, False)
    install.assert_not_called()

    engine._prepare_sync({"provider": "cuda"}, True)
    prepare_environment.assert_not_called()
    assert install.call_count == 2
    pip, verification = install.call_args_list
    assert pip.args[0][1:] == ["-m", "pip", "install", "--disable-pip-version-check",
                                LIBROSA_REQUIREMENT]
    assert verification.args[0][-2:] == ["--verify", str(engine.cache_dir)]
    assert verification.kwargs == {"offline": True}
    assert weights.read_bytes() == b"existing weights"
    assert engine.capability()["installed"]
    assert not engine.capability()["worker"]["model_resident"]


def test_fresh_install_retains_download_when_verification_fails(engine, monkeypatch):
    def create_environment():
        engine._runtime_python().parent.mkdir(parents=True)
        engine._runtime_python().touch()

    def run(command, *, offline=False):
        if "--download" in command:
            engine.cache_dir.mkdir(parents=True)
            (engine.cache_dir / "model.safetensors").touch()
        if "--verify" in command and install.call_count == 3:
            raise CapabilityUnavailableError("CPU verification failed")

    monkeypatch.setattr(engine, "_prepare_runtime_environment", create_environment)
    install = Mock(side_effect=run)
    monkeypatch.setattr(engine, "_run_install", install)
    with pytest.raises(CapabilityUnavailableError, match="CPU verification failed"):
        engine._prepare_sync({}, True)
    assert LIBROSA_REQUIREMENT in install.call_args_list[0].args[0]
    assert "--download" in install.call_args_list[1].args[0]
    assert not engine.capability()["installed"]
    install.reset_mock(side_effect=True)
    engine._prepare_sync({}, True)
    assert all("--download" not in call.args[0] for call in install.call_args_list)
    assert engine.capability()["installed"]


def test_install_does_not_load_model(engine, monkeypatch):
    monkeypatch.setattr(engine, "_installed", lambda: True)
    ensure = Mock()
    monkeypatch.setattr(engine, "_ensure_worker", ensure)
    engine._prepare_sync({}, True)
    ensure.assert_not_called()
    assert engine.capability()["worker"]["state"] == "idle"


def test_explicit_load_uses_selected_device(engine, monkeypatch):
    monkeypatch.setattr(engine, "_installed", lambda: True)
    monkeypatch.setattr(engine, "_ensure_worker", Mock())
    request = Mock(return_value={"ok": True})
    monkeypatch.setattr(engine, "_request_worker", request)
    engine._prepare_sync({"provider": "cuda"}, False)
    request.assert_called_once_with({"action": "load", "config": {"provider": "cuda"}})


def test_progress_messages_are_consumed_until_final_result(engine):
    engine._process = Mock(stdin=io.StringIO(), stdout=io.StringIO(
        'diagnostic\n{"progress": 0.4, "message": "30s analyzed"}\n'
        '{"progress": 0.8, "message": "60s analyzed"}\n'
        '{"ok": true, "segments": []}\n',
    ))
    progress = Mock()
    assert engine._request_worker({"action": "diarize"}, progress)["ok"]
    assert [call.args[0] for call in progress.call_args_list] == [0.4, 0.8]


def test_failure_is_visible_and_unloads_worker(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(engine, "_ensure_worker", Mock())
    monkeypatch.setattr(engine, "_request_worker", Mock(return_value={
        "ok": False, "error": "CUDA out of memory",
    }))
    unload = Mock()
    monkeypatch.setattr(engine, "unload", unload)
    with pytest.raises(CapabilityUnavailableError, match="CUDA out of memory"):
        engine._diarize_sync(tmp_path / "audio.wav", {}, Mock(), lambda: False)
    unload.assert_called()
    assert engine.capability()["worker"]["state"] == "error"


def test_cancelled_and_unsupported_speaker_count_fail_before_loading(engine, tmp_path, monkeypatch):
    ensure = Mock()
    monkeypatch.setattr(engine, "_ensure_worker", ensure)
    with pytest.raises(JobCancelledError):
        engine._diarize_sync(tmp_path / "audio.wav", {}, Mock(), lambda: True)
    with pytest.raises(CapabilityUnavailableError, match="at most 8"):
        engine._diarize_sync(tmp_path / "audio.wav", {"num_speakers": 9}, Mock(), lambda: False)
    ensure.assert_not_called()


@pytest.mark.parametrize("samples", [1, 486440, 486441, 16000 * 245, 16000 * 10800])
def test_chunk_windows_cover_recording_with_bounded_memory(samples):
    processor = SimpleNamespace(
        num_samples_first_audio_chunk=486440,
        num_samples_per_audio_chunk=486800,
        num_mel_frames_per_step=2720,
        audio_chunk_start=lambda frame: frame * 160 - 256,
    )
    chunks = list(audio_chunks(processor, samples))
    assert chunks[0][0] == 0 and chunks[0][2]
    assert chunks[-1][0] + chunks[-1][1] == samples and chunks[-1][3]
    assert all(not item[2] for item in chunks[1:])
    assert all(not item[3] for item in chunks[:-1])
    for current, following in pairwise(chunks):
        assert current[0] < following[0] < current[0] + current[1]
        assert following[1] <= 486800


def test_segments_preserve_overlap_speaker_ids_and_clip_padding():
    result = clip_segments([
        {"Start": 0.1, "End": 1.0, "Speaker": 7},
        {"Start": 0.2, "End": 1.2, "Speaker": 2},
        {"Start": 1.1, "End": 1.2, "Speaker": 0},
    ], 1050)
    assert result == [
        {"start_ms": 100, "end_ms": 1000, "speaker": 7},
        {"start_ms": 200, "end_ms": 1050, "speaker": 2},
    ]


def _write_host(engine):
    import site
    import sys
    from pathlib import Path

    private = engine.runtime_dir / "Lib" / "site-packages"
    private.mkdir(parents=True, exist_ok=True)
    (private / "meet2notes-host.pth").write_text("\n".join(site.getsitepackages()), encoding="utf-8")
    (engine.runtime_dir / "pyvenv.cfg").write_text(
        f"home = {Path(sys._base_executable).parent}\nexecutable = {sys.executable}\n", encoding="utf-8"
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_windows_kit_locks_private_runtime_and_reuses_weights(tmp_path, monkeypatch, legacy):
    from local_meeting_ai.adapters.diarization import nemotron3

    monkeypatch.setattr(nemotron3, "_windows_kit", lambda: True)
    engine = Nemotron3DiarizationEngine(tmp_path)
    inventory = Mock()
    monkeypatch.setattr(engine, "_check_windows_inventory", inventory)
    _write_host(engine)
    old = engine.legacy_marker
    assert old.parent != engine.runtime_dir
    if legacy:
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps([TRANSFORMERS_REVISION, MODEL_REVISION, RUNTIME_CHECK]))
        engine.cache_dir.mkdir(parents=True)
        (engine.cache_dir / "model.safetensors").write_bytes(b"existing")
    engine._runtime_python().parent.mkdir(parents=True, exist_ok=True)
    engine._runtime_python().touch()
    monkeypatch.setattr(engine, "_prepare_runtime_environment", Mock())
    commands = []

    def run(command, *, offline=False):
        commands.append(command)
        if "--download" in command:
            engine.cache_dir.mkdir(parents=True)
            (engine.cache_dir / "model.safetensors").touch()
        if "--verify" in command:
            assert offline

    monkeypatch.setattr(engine, "_run_install", run)
    if legacy:
        engine.upgrade_windows_runtime()
    else:
        engine._prepare_sync({}, True)
    inventory.assert_called_once()
    wheels, source, check = commands[:3]
    for command in (wheels, source):
        assert "--require-hashes" in command and "--no-deps" in command
    assert wheels[-1] == str(nemotron3.WINDOWS_LOCK)
    assert "--only-binary=:all:" in wheels
    assert "--no-build-isolation" in source
    assert source[-1].endswith(f"{TRANSFORMERS_REVISION}.zip#sha256={nemotron3.TRANSFORMERS_SHA256}")
    assert check[-1] == "check"
    assert any("--download" in cmd for cmd in commands) != legacy
    assert "--verify" in commands[-1] and engine._installed()
    if legacy:
        assert json.loads(old.read_text())[-1] == RUNTIME_CHECK
        assert (engine.cache_dir / "model.safetensors").read_bytes() == b"existing"
    commands.clear()
    engine._prepare_sync({}, True)
    assert not commands
    engine.upgrade_windows_runtime()
    assert len(commands) == 1 and "--verify" in commands[0]
    inventory.side_effect = CapabilityUnavailableError("inventory mismatch")
    with pytest.raises(CapabilityUnavailableError, match="inventory mismatch"):
        engine.upgrade_windows_runtime()
    if legacy:
        commands.clear()
        engine._uninstall_runtime_sync()
        assert old.is_file() and not engine.cache_dir.exists()
        restarted = Nemotron3DiarizationEngine(tmp_path)
        monkeypatch.setattr(restarted, "_install_runtime", Mock())
        restarted.upgrade_windows_runtime()
        restarted._install_runtime.assert_not_called()
        restarted.shutdown()
    engine.shutdown()


@pytest.mark.parametrize("stale", ["home", "executable", "pth"])
@pytest.mark.parametrize("upgrade", [True, False])
def test_windows_moved_runtime_rebuilds_separately(tmp_path, monkeypatch, stale, upgrade):
    from local_meeting_ai.adapters.diarization import nemotron3

    monkeypatch.setattr(nemotron3, "_windows_kit", lambda: True)
    engine = Nemotron3DiarizationEngine(tmp_path)
    _write_host(engine)
    engine._runtime_python().parent.mkdir(parents=True, exist_ok=True)
    engine._runtime_python().touch()
    engine.cache_dir.mkdir(parents=True)
    weights = engine.cache_dir / "model.safetensors"
    weights.write_bytes(b"existing")
    engine._write_installation_marker([TRANSFORMERS_REVISION, MODEL_REVISION, engine.runtime_check])
    assert engine._installed()
    original = engine.runtime_dir
    if stale == "pth":
        path = original / "Lib/site-packages/meet2notes-host.pth"
        path.write_text(str(tmp_path / "previous"), encoding="utf-8")
    else:
        path = original / "pyvenv.cfg"
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join(f"{stale} = previous" if line.startswith(stale) else line
                                  for line in lines), encoding="utf-8")
    before = path.read_bytes()
    assert not engine._installed()
    with pytest.raises(CapabilityUnavailableError, match="Install NVIDIA"):
        engine._prepare_sync({}, False)

    def create():
        assert engine.runtime_dir != original
        _write_host(engine)
        engine._runtime_python().parent.mkdir(parents=True, exist_ok=True)
        engine._runtime_python().touch()

    run = Mock()
    monkeypatch.setattr(engine, "_prepare_runtime_environment", create)
    monkeypatch.setattr(engine, "_run_install", run)
    monkeypatch.setattr(engine, "_check_windows_inventory", Mock())
    if upgrade:
        engine.upgrade_windows_runtime()
    else:
        engine._prepare_sync({}, True)
    assert "--verify" in run.call_args.args[0] and run.call_args.kwargs["offline"]
    assert all("--download" not in call.args[0] for call in run.call_args_list)
    assert path.read_bytes() == before and weights.read_bytes() == b"existing"
    restarted = Nemotron3DiarizationEngine(tmp_path)
    assert restarted.runtime_dir == engine.runtime_dir and restarted._installed()
    restarted.shutdown()
    original.rename(tmp_path / "previous-installation")
    reopened = Nemotron3DiarizationEngine(tmp_path)
    assert reopened.runtime_dir == engine.runtime_dir and reopened._installed()
    reopened.shutdown()
    engine.shutdown()
