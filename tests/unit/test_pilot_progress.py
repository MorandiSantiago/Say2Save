import asyncio
import runpy
from pathlib import Path

import pytest

PILOT = Path(__file__).resolve().parents[2] / "scripts/windows_pilot"


@pytest.mark.parametrize("failure", [True, False])
def test_nemotron_reports_until_completion(monkeypatch, tmp_path, failure):
    prepare = runpy.run_path(str(PILOT / "prepare-pilot.py"))["prepare_nemotron"]
    lines = []

    async def download(models, recognition):
        assert (models, recognition) == (tmp_path, "nemo-titanet")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if len(lines) >= 2:
                break
        assert len(lines) >= 2
        if failure:
            raise RuntimeError("test failure")

    def record(message, *, flush):
        assert flush
        lines.append(message)

    monkeypatch.setitem(prepare.__globals__, "print", record)
    monkeypatch.setitem(prepare.__globals__, "download_default_diarization", download)
    if failure:
        with pytest.raises(RuntimeError, match="test failure"):
            prepare(tmp_path, interval=0.005)
    else:
        prepare(tmp_path, interval=0.005)
    assert lines[0] == "Say2Save - Preparando Nemotron (0 s)"
    assert lines[1].startswith("Say2Save - Preparando Nemotron (")
    assert (lines[-1] == "Say2Save - Nemotron listo.") is not failure
    installer = (PILOT / "Installer.cs").read_text(encoding="utf-8")
    assert 'StartsWith("Say2Save - Preparando Nemotron ("' in installer
    assert "ProgressBarStyle.Marquee" in installer


def test_console_keeps_pip_errors_and_reports_installed_version():
    setup = (PILOT / "pilot-setup.ps1").read_text(encoding="utf-8")
    wheel = next(line for line in setup.splitlines() if "--force-reinstall" in line)
    assert "Invoke-Checked" in wheel and '"--quiet"' in wheel and ">" not in wheel
    assert setup.index("Instalando Say2Save") < setup.index(wheel) < setup.index('"pip","check"')
    assert "print('Say2Save ' + version('meet2notes')" in setup
