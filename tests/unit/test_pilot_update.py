import hashlib
import json
import sys

import pytest
from scripts.windows_pilot import pilot_update as update


def make_kit(folder, number):
    wheel = f"meet2notes-{number}-py3-none-any.whl"
    hashes = {}
    for name in (*update.FILES, wheel):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"{number} {name}".encode())
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    info = {
        "schema": 1,
        "profile": "say2save-pilot-cpu",
        "desktop": True,
        "wheel": wheel,
        "files": hashes,
        "wheel_sha256": hashes[wheel],
        "requirements_sha256": hashes["requirements-windows.txt"],
    }
    (folder / "pilot-lock.json").write_text(json.dumps(info))
    return info


def snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    root, kit = tmp_path / "old pilot", tmp_path / "new pilot"
    old = make_kit(root, "0.9.1")
    (root / "Say2Save.exe").rename(root / "Meet2Notes.exe")
    for name in ("Actualizar.bat", "pilot_update.py", "actualizar.ps1"):
        (root / name).unlink()
    for name in (update.PYTHON, "data/app.db", "models/weight", "data/meetings/a.wav"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic")
    new = make_kit(kit, "0.9.2")
    commands = []
    monkeypatch.setattr(update, "run", lambda root, *args: commands.append(args))
    return root, kit, tmp_path / "backup", old, new, commands


def test_failure_restores_old_launcher_environment_and_manifest(pilot, monkeypatch):
    root, kit, backup, old, new, commands = pilot
    before = snapshot(root)

    def broken_start(*args):
        raise RuntimeError("startup failed")

    monkeypatch.setattr(update, "verify", broken_start)
    with pytest.raises(RuntimeError, match="startup failed"):
        update.apply(root, kit, backup, old, new, root / "data")
    assert snapshot(root) == before
    assert "--require-hashes" in commands[0]
    assert "--no-index" in commands[1]
    assert (backup / "restored.json").is_file()


def test_interrupted_upgrade_can_be_recovered(pilot, monkeypatch):
    root, kit, backup, old, new, _ = pilot
    before = snapshot(root)
    monkeypatch.setattr(update, "verify", lambda *args: None)
    update.apply(root, kit, backup, old, new, root / "data")
    assert (root / "Say2Save.exe").is_file()
    assert (root / "data/app.db").read_bytes() == b"synthetic"
    assert (root / "models/weight").read_bytes() == b"synthetic"
    (backup / "complete.json").rename(backup / "pending.json")
    update.restore(root, backup)
    assert snapshot(root) == before


def test_altered_launcher_rejected_before_replacement(pilot):
    root, kit, backup, old, new, _ = pilot
    before = snapshot(root)
    (kit / "Say2Save.exe").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Huella"):
        update.apply(root, kit, backup, old, new, root / "data")
    assert snapshot(root) == before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows lock")
def test_running_pilot_blocks_update(tmp_path):
    lock = tmp_path / update.LOCK
    with update.exclusive(lock), pytest.raises(RuntimeError), update.exclusive(lock):
        pytest.fail("acquired twice")


def test_update_checks_runtime_on_disposable_database(pilot, monkeypatch):
    root, kit, backup, old, new, commands = pilot
    monkeypatch.setattr(update.subprocess, "run", lambda *args, **kwargs: None)
    (backup / "data").mkdir(parents=True)
    (backup / "data/app.db").write_bytes(b"synthetic")
    update.verify(root, backup, new["wheel"])
    assert commands[-1] == ("prepare-pilot.py", "--update-runtime", str(backup / "check.db"))
    assert not (backup / "check.db").exists()
