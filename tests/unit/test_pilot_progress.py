import hashlib
import runpy
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

PILOT = Path(__file__).resolve().parents[2] / "scripts/windows_pilot"


@pytest.mark.parametrize(
    "primary,secondary", [(False, False), (False, True), (True, False), (True, True)]
)
def test_parallel_models_and_retry(tmp_path, primary, secondary):
    main = runpy.run_path(str(PILOT / "prepare-pilot.py"))["main"]
    scope = main.__globals__
    prepare = scope["prepare_models"]
    preferences = Mock()
    preferences.get_all.return_value = {"voice_recognition_model": "existing"}
    paths = SimpleNamespace(models=tmp_path, database=tmp_path / "test.db", ensure=Mock())
    lines = []
    overlap = Barrier(2, timeout=5)
    release = Event()
    finished = Event()

    def record(message, *, flush):
        assert flush
        lines.append(message)
        if sum(line.startswith("Say2Save - Preparando Nemotron (") for line in lines) == 2:
            release.set()

    async def download(models, recognition):
        assert (models, recognition) == (tmp_path, None)
        overlap.wait()
        assert release.wait(5)
        finished.set()
        if secondary:
            raise RuntimeError("secondary")

    def whisper(models, model, revision):
        if model == "base":
            overlap.wait()
            if primary:
                raise RuntimeError("primary")

    scope.update(
        check_decoder=Mock(),
        AppPaths=Mock(from_settings=Mock(return_value=paths)),
        AppSettings=Mock(),
        Database=Mock(),
        MigrationRunner=Mock(),
        SettingsRepository=Mock(return_value=preferences),
        print=record,
        prepare_models=lambda models: prepare(models, interval=0.005),
        prepare_whisper=whisper,
        prepare_titanet=lambda models: "cached",
        download_default_diarization=download,
    )
    if primary or secondary:
        with pytest.raises(RuntimeError, match="primary" if primary else "secondary"):
            main()
        assert finished.is_set()
        preferences.update.assert_not_called()
        assert ("M2N_WAIT:nemotron" in lines) == primary
        assert ("Say2Save - Nemotron listo." in lines) != secondary
        assert lines[-1].startswith("M2N_TIMING:models-total:failed:")
        status = "failed" if secondary else "ok"
        assert any(line.startswith(f"M2N_TIMING:nemotron:{status}:") for line in lines)
        lines.clear()
        release.clear()
        finished.clear()
        primary = secondary = False

    main()
    assert finished.is_set()
    preferences.update.assert_called_once()
    assert "voice_recognition_model" not in preferences.update.call_args.args[0]
    assert [line for line in lines if line.startswith("M2N_STEP:")] == [
        "M2N_STEP:5",
        "M2N_STEP:6",
        "M2N_STEP:7",
        "M2N_STEP:8",
    ]
    assert "M2N_WAIT:nemotron" not in lines
    assert lines.index("M2N_STEP:8") < next(
        i for i, line in enumerate(lines) if line.startswith("Say2Save - Preparando Nemotron (")
    )
    assert lines[-2] == "Say2Save - Nemotron listo."
    assert lines[-1].startswith("M2N_TIMING:models-total:ok:")


def test_titanet_atomic_download_and_offline_validation(tmp_path):
    prepare = runpy.run_path(str(PILOT / "prepare-pilot.py"))["prepare_titanet"]
    scope = prepare.__globals__
    weight = tmp_path / "diarization" / "sherpa-onnx" / scope["EMBEDDING_FILES"]["nemo-titanet"]
    weight.parent.mkdir(parents=True)
    weight.write_bytes(b"old")
    loads = []

    class Matcher:
        def __init__(self, models):
            assert models == tmp_path

        async def prepare(self, config, *, allow_model_download):
            assert config == {"embedding_model": "nemo-titanet"}
            assert not allow_model_download
            loads.append(weight.read_bytes())

        def shutdown(self):
            loads.append("closed")

    download = Mock(side_effect=lambda url, path: path.write_bytes(b"new"))
    scope.update(_download=download, SherpaOnnxSpeakerProfileMatcher=Matcher)
    with pytest.raises(RuntimeError, match="huella"):
        prepare(tmp_path)
    assert weight.read_bytes() == b"old"
    assert list(weight.parent.iterdir()) == [weight]
    assert not loads
    scope["TITANET_HASH"] = hashlib.sha256(b"new").hexdigest()
    download.reset_mock()
    assert prepare(tmp_path) == "downloaded"
    assert prepare(tmp_path) == "cached"
    download.assert_called_once()
    assert loads == [b"new", "closed"] * 2


def test_console_keeps_pip_errors_and_reports_installed_version():
    setup = (PILOT / "pilot-setup.ps1").read_text(encoding="utf-8")
    wheel = next(line for line in setup.splitlines() if "--force-reinstall" in line)
    assert "Invoke-Checked" in wheel and '"--quiet"' in wheel and ">" not in wheel
    assert setup.index("Instalando Say2Save") < setup.index(wheel) < setup.index('"pip","check"')
    assert "print('Say2Save ' + version('meet2notes')" in setup
