import json
import runpy
import shutil
import subprocess
import sys
import tomllib
from zipfile import ZipFile

import pytest
from scripts import build_say2save_bundle as packaging
from scripts.windows_pilot.build import build as build_online_pilot


@pytest.fixture
def candidate(tmp_path):
    config = tomllib.loads((packaging.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = config["project"]["version"]
    staging = tmp_path / "stage"
    manifest = {
        "schema": 1,
        "profile": "say2save-base",
        "target": "windows-amd64",
        "voice_profile": None,
        "app_version": version,
        "app_revision": "a" * 40,
        "python_version": "3.12.10",
        "components": [],
    }

    def add(name, version):
        path = staging / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        manifest["components"].append({
            "path": name,
            "source": "https://example.invalid/" + name,
            "version": version,
            "license": "MIT (synthetic test)",
            "sha256": packaging.sha256_file(path),
            "redistribution": "approved",
            "notices": [] if name.startswith("notices/") else ["notices/license.txt"],
        })

    add("python/python-3.12.10-amd64.exe", "3.12.10")
    add("ffmpeg/ffmpeg.exe", "7.1.1")
    add("ffmpeg/ffprobe.exe", "7.1.1")
    add(f"wheelhouse/meet2notes-{version}-py3-none-any.whl", version)
    add("wheelhouse/numpy-2.3.5-cp312-cp312-win_amd64.whl", "2.3.5")
    add("wheelhouse/PyAudioWPatch-0.2.12.9-cp312-cp312-win_amd64.whl", "0.2.12.9")
    add("notices/license.txt", "1")

    def build():
        inventory = tmp_path / "inventory.json"
        inventory.write_text(json.dumps(manifest), encoding="utf-8")
        output = tmp_path / "bundle.zip"
        packaging.build_bundle(staging, inventory, output)
        return output

    return staging, manifest, add, build


def test_archive_includes_only_declared_components_and_launchers(candidate):
    staging, manifest, _, build = candidate
    (staging / ".env").write_text("TEST_SENTINEL", encoding="utf-8")
    with ZipFile(build()) as bundle:
        stored = json.loads(bundle.read("bundle-manifest.json"))
        assert stored["components"] == manifest["components"]
        assert set(stored["launcher_sha256"]) == set(packaging.PUBLIC_FILES)
        assert set(bundle.namelist()) == {
            "bundle-manifest.json", *packaging.PUBLIC_FILES,
            *("payload/" + item["path"] for item in manifest["components"]),
        }
        assert bundle.testzip() is None


def test_pilot_decodes_synthetic_audio_before_downloading_models():
    pilot = runpy.run_path(str(packaging.ROOT / "scripts/windows_pilot/prepare-pilot.py"))
    pilot["check_decoder"]()


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell required")
@pytest.mark.parametrize("complete", [True, False])
def test_pilot_extracts_private_python_without_system_installer(tmp_path, complete):
    folder = tmp_path / "pilot with spaces"
    folder.mkdir()
    old = tmp_path / ".python"
    old.mkdir()
    (old / "python.exe").write_bytes(b"previous installation")
    with ZipFile(folder / "package.zip", "w") as archive:
        archive.writestr("tools/Lib/test.py", b"sample")
        if complete:
            archive.writestr("tools/python.exe", b"private")
    shutil.copy(packaging.ROOT / "scripts/windows_pilot/pilot-setup.ps1", folder)
    # Never run the synthetic executable. Observe every invocation instead.
    probe = r"""
$ErrorActionPreference = "Stop"
. .\pilot-setup.ps1
$InstallerRoot = (Get-Location).Path
$EnvironmentRoot = Join-Path $InstallerRoot ".venv"
$EnvironmentPython = Join-Path $EnvironmentRoot "Scripts\python.exe"
function Start-Process { throw "Unexpected system installer" }
function Invoke-Checked { param($Command, $Arguments) Write-Output $Command }
Initialize-PilotPython (Join-Path $InstallerRoot "package.zip")
"""
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", probe],
        cwd=folder, text=True, capture_output=True, timeout=30,
    )
    assert (old / "python.exe").read_bytes() == b"previous installation"
    if complete:
        assert result.returncode == 0, result.stderr
        private = folder / ".python-3.12.10" / "python.exe"
        assert private.read_bytes() == b"private"
        assert result.stdout.splitlines() == [
            str(private), str(private), str(folder / ".venv" / "Scripts" / "python.exe")
        ]
    else:
        assert result.returncode != 0 and "tools/python.exe" in result.stderr


def test_desktop_pilot_packages_only_the_two_launchers(tmp_path):
    version = tomllib.loads((packaging.ROOT / "pyproject.toml").read_text())["project"]["version"]
    wheel = tmp_path / f"meet2notes-{version}-py3-none-any.whl"
    wheel.write_bytes(b"test wheel")
    archive = tmp_path / "desktop.zip"
    (tmp_path / "Instalar.exe").write_bytes(b"installer")
    (tmp_path / "Say2Save.exe").write_bytes(b"host")
    (tmp_path / "WebView2Loader.dll").write_bytes(b"excluded")
    (tmp_path / "app.db").write_bytes(b"excluded")
    build_online_pilot(wheel, archive, tmp_path)
    with ZipFile(archive) as bundle:
        assert json.loads(bundle.read("pilot-lock.json"))["desktop"] is True
        assert bundle.read("Instalar.exe") == b"installer"
        assert bundle.read("Say2Save.exe") == b"host"
        assert not {"WebView2Loader.dll", "app.db"} & set(bundle.namelist())
        assert {"Actualizar.bat", "actualizar.ps1", "pilot_update.py"} <= set(bundle.namelist())
        prompt = b'Read-Host "Ruta de la carpeta donde ya instalaste Say2Save"'
        assert prompt in bundle.read("actualizar.ps1")
        inventory = json.loads(bundle.read("pilot-lock.json"))["files"]
        assert set(inventory) == set(bundle.namelist()) - {"pilot-lock.json"}


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell required")
def test_pilot_verification_rejects_changed_script_and_pending_update(tmp_path):
    version = tomllib.loads((packaging.ROOT / "pyproject.toml").read_text())["project"]["version"]
    wheel = tmp_path / f"meet2notes-{version}-py3-none-any.whl"
    wheel.write_bytes(b"synthetic wheel")
    archive = tmp_path / "pilot.zip"
    build_online_pilot(wheel, archive)
    folder = tmp_path / "test pilot"
    with ZipFile(archive) as bundle:
        bundle.extractall(folder)
    command = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(folder / "install.ps1"), "-BundleOnly", "-VerifyOnly",
    ]
    (folder / "prepare-pilot.py").write_text("changed")
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0 and "inventario" in result.stderr
    backup = folder / ".s2s-backup-test"
    backup.mkdir()
    (backup / "pending.json").write_text("{}")
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0 and "Actualizacion pendiente" in result.stderr
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "start.bat"], cwd=folder, capture_output=True, text=True, timeout=10
    )
    assert result.returncode != 0 and "pendiente" in result.stdout
    assert not (folder / ".venv").exists()


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell required")
def test_online_pilot_is_repeatable_and_checks_locked_dependencies(tmp_path):
    version = tomllib.loads((packaging.ROOT / "pyproject.toml").read_text())["project"]["version"]
    wheel = tmp_path / f"meet2notes-{version}-py3-none-any.whl"
    wheel.write_bytes(b"synthetic wheel for verifier")
    archive = tmp_path / "pilot.zip"
    assert build_online_pilot(wheel, archive) == build_online_pilot(wheel, tmp_path / "repeat.zip")
    folder = tmp_path / "pilot with spaces"
    with ZipFile(archive) as bundle:
        bundle.extractall(folder)
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(folder / "install.ps1"), "-BundleOnly", "-VerifyOnly"]
    verified = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert verified.returncode == 0, verified.stderr
    assert "Paquete de prueba verificado" in verified.stdout
    (folder / "requirements-windows.txt").write_bytes(b"changed")
    rejected = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert rejected.returncode != 0 and "Cambiaron la aplicacion o sus dependencias" in rejected.stderr
    assert not (folder / ".venv").exists()


@pytest.mark.parametrize("wheel", ["fastembed", "litellm", "llama_cpp_python", "torch"])
def test_archive_rejects_nonstandard_wheels(candidate, wheel):
    _, _, add, build = candidate
    add(f"wheelhouse/{wheel}-1-py3-none-any.whl", "1")
    with pytest.raises(ValueError, match="Excluded or duplicate wheel"):
        build()


@pytest.mark.parametrize(("field", "value", "message"), [
    ("sha256", "f" * 64, "SHA-256 does not match"),
    ("redistribution", "pending", "Missing source, license, approval or SHA-256"),
    ("path", "../outside.exe", "Unsafe or duplicate artifact path"),
    ("notices", ["notices/missing.txt"], "Every redistribution notice"),
])
def test_archive_rejects_invalid_inventory(candidate, field, value, message):
    staging, manifest, _, build = candidate
    manifest["components"][0][field] = value
    with pytest.raises(ValueError, match=message):
        build()
    assert not (staging.parent / "bundle.zip").exists()


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell required")
def test_windows_verifier_detects_tampering_without_installing(candidate, tmp_path):
    _, _, _, build = candidate
    extracted = tmp_path / "Say2Save!"
    with ZipFile(build()) as bundle:
        bundle.extractall(extracted)
    command = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        str(extracted / "install.ps1"), "-BundleOnly", "-VerifyOnly",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "Paquete verificado" in result.stdout
    assert not (extracted / ".venv").exists()
    assert not (extracted / ".python").exists()

    (extracted / "payload" / "ffmpeg" / "ffmpeg.exe").write_bytes(b"changed")
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode != 0
    assert "El SHA-256 no coincide: ffmpeg/ffmpeg.exe" in result.stderr


def test_standard_dependencies_keep_optional_packages_out():
    config = tomllib.loads((packaging.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = config["project"]["optional-dependencies"]
    for dependency in ["litellm", "fastembed", "torch", "llama-cpp-python", "sqlite-vec"]:
        assert not any(req.startswith(dependency) for req in config["project"]["dependencies"])
        assert not any(req.startswith(dependency) for req in extras["capture"])
    assert any(req.startswith("fastembed") for req in extras["rag-local"])
    assert any(req.startswith("litellm") for req in extras["remote-ai"])


def test_base_starts_with_text_search_and_mcp_without_optional_packages(tmp_path):
    probe = """
import sys
from pathlib import Path

sys.modules['fastembed'] = None
sys.modules['litellm'] = None

from fastapi.testclient import TestClient
from local_meeting_ai.api.app import create_app
from local_meeting_ai.config import AppSettings

root = Path(sys.argv[1])
settings = AppSettings(data_dir=root, models_dir=root / 'models', testing=True, open_browser=False)
with TestClient(create_app(settings)) as client:
    assert client.get('/api/health').is_success
    search = client.post('/api/transcriptions/search', json={'query': 'prueba'})
    assert search.json()['results'] == []
    assert client.get('/api/mcp/status').json()['enabled'] is True
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", probe, str(tmp_path)],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_pilot_recovers_from_interrupted_and_corrupt_downloads(tmp_path):
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            "tests/windows/PilotDownload.ps1",
            str(tmp_path),
        ],
        check=True,
        timeout=30,
    )
