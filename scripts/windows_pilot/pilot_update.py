"""Upgrade a verified Windows pilot from a separate, extracted desktop kit."""

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

KIT = Path(__file__).resolve().parent
PYTHON = ".venv/Scripts/python.exe"
LOCK = "meet2notes.instance.lock"
# Sólo se trasladan al respaldo al actualizar instalaciones anteriores.
RETIRED = (
    "scripts/meeting_sync.py",
    "scripts/meeting_package.py",
    "scripts/profile_package.py",
)
FILES = (
    "Instalar.exe",
    "Say2Save.exe",
    "install.bat",
    "install.ps1",
    "start.bat",
    "LICENSE",
    "LEEME.txt",
    "requirements-windows.txt",
    "pilot-setup.ps1",
    "prepare-pilot.py",
    "Actualizar.bat",
    "actualizar.ps1",
    "pilot_update.py",
)


def version(wheel):
    match = re.fullmatch(r"meet2notes-(\d+\.\d+\.\d+)-py3-none-any\.whl", wheel)
    if not match:
        raise ValueError("Formato de versión incompatible")
    return tuple(map(int, match[1].split(".")))


def manifest(folder, *, new=False):
    info = json.loads((folder / "pilot-lock.json").read_text(encoding="utf8"))
    profiles = {"say2save-pilot-cpu"}
    if info["schema"] != 1 or info["profile"] not in profiles or info["desktop"] is not True:
        raise ValueError("Se requiere el piloto gráfico compatible")
    wheel = info["wheel"]
    version(wheel)
    hashes = {wheel: info["wheel_sha256"], "requirements-windows.txt": info["requirements_sha256"]}
    if new:
        if set(info["files"]) != {*FILES, wheel} or not hashes.items() <= info["files"].items():
            raise ValueError("Inventario de actualización incompatible")
        hashes = info["files"]
    for name, expected in hashes.items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Huella incorrecta en {name}")
    return info


@contextmanager
def exclusive(path):
    import msvcrt

    with path.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("Hay otra actualización o la aplicación está abierta") from error
        yield


def run(root, *args):
    result = subprocess.run(
        [root / PYTHON, "-I", *args],
        cwd=root,
        check=True,
        stdout=subprocess.PIPE,
        encoding="utf8",
        errors="replace",
        timeout=3600 if args[:2] == ("prepare-pilot.py", "--update-runtime") else 900,
    )
    return result.stdout.strip()


def installed_data(root, wheel):
    output = run(
        root,
        "-c",
        """
import json
from local_meeting_ai import __version__
from local_meeting_ai.config import AppSettings
from local_meeting_ai.paths import AppPaths
print(json.dumps([__version__, str(AppPaths.from_settings(AppSettings()).root)]))
""",
    )
    current, directory = json.loads(output)
    if wheel != f"meet2notes-{current}-py3-none-any.whl":
        raise ValueError("La versión instalada difiere del manifiesto")
    return Path(directory).resolve()


def verify(root, backup, wheel):
    subprocess.run([root / "Say2Save.exe", "--check-runtime"], cwd=root, check=True, timeout=30)
    run(root, "-m", "pip", "check")
    # Migrate a disposable database. Keep both the backup and live data untouched.
    test = backup / "check.db"
    for suffix in ("", "-wal", "-journal"):
        source = backup / "data" / ("app.db" + suffix)
        if source.exists():
            shutil.copyfile(source, test.with_name(test.name + suffix))
    run(
        root,
        "-c",
        """
import asyncio
import sys
from pathlib import Path
from local_meeting_ai import __version__
from local_meeting_ai.api.app import create_app
from local_meeting_ai.config import AppSettings
from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.database.migrations import MigrationRunner
import ctranslate2, onnxruntime, sherpa_onnx, av
if sys.argv[1] != f"meet2notes-{__version__}-py3-none-any.whl":
    raise RuntimeError("Unexpected application version")
db = Database(Path(sys.argv[2]))
MigrationRunner(db).apply()
with db.read() as conn:
    if conn.execute("pragma quick_check").fetchone()[0] != "ok" or conn.execute(
        "pragma foreign_key_check"
    ).fetchone():
        raise RuntimeError("Database check failed")
async def smoke():
    folder = Path(sys.argv[2]).parent / "smoke"
    app = create_app(AppSettings(data_dir=folder, models_dir=folder / "models", testing=True))
    async with app.router.lifespan_context(app):
        pass
asyncio.run(smoke())
""",
        wheel,
        str(test),
    )
    print("Comprobando Nemotron. La primera preparación puede tardar varios minutos.", flush=True)
    run(root, "prepare-pilot.py", "--update-runtime", str(test))
    test.unlink()


def managed_files(old, new):
    version(old)
    version(new)
    return [".venv", *FILES, *RETIRED, "Meet2Notes.exe", old, new, "pilot-lock.json"]


def restore(root, backup):
    state = json.loads((backup / "pending.json").read_text())
    names = managed_files(state["old"], state["new"])
    for name in reversed(names):
        saved = backup / "previous" / name
        live = root / name
        if saved.exists() or name in state["absent"]:
            if live.exists():
                failed = backup / "failed" / name
                failed.parent.mkdir(parents=True, exist_ok=True)
                live.rename(failed)
            if saved.exists():
                saved.rename(live)
    (backup / "pending.json").rename(backup / "restored.json")


def apply(root, kit, backup, old, new, data):
    names = managed_files(old["wheel"], new["wheel"])
    state = {
        "old": old["wheel"],
        "new": new["wheel"],
        "data": str(data),
        "absent": [name for name in names if not (root / name).exists()],
    }
    staged = backup / "staged"
    shutil.copytree(root / ".venv", staged / ".venv")
    for name in (*FILES, new["wheel"], "pilot-lock.json"):
        target = staged / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(kit / name, target)
    if manifest(staged, new=True) != new:
        raise ValueError("El paquete cambió durante la copia")
    journal = backup / "pending.json"
    temp = backup / "preparing.json"
    temp.write_text(json.dumps(state))
    temp.rename(journal)
    try:
        for name in names:
            live = root / name
            if live.exists():
                saved = backup / "previous" / name
                saved.parent.mkdir(parents=True, exist_ok=True)
                live.rename(saved)
            if (staged / name).exists():
                (staged / name).rename(live)
        pip = ("-m", "pip", "--isolated", "install", "--disable-pip-version-check")
        if old["requirements_sha256"] != new["requirements_sha256"]:
            run(
                root,
                *pip,
                "--require-hashes",
                "--only-binary=:all:",
                "-r",
                "requirements-windows.txt",
            )
        run(root, *pip, "--no-index", "--no-deps", "--force-reinstall", new["wheel"])
        verify(root, backup, new["wheel"])
        journal.rename(backup / "complete.json")
    except BaseException:
        restore(root, backup)
        raise


def update(root, kit):
    if root == kit or root in kit.parents or kit in root.parents:
        raise ValueError("Extraé el ZIP en otra carpeta fuera de la instalación")
    new = manifest(kit, new=True)
    with exclusive(root / ".say2save-update.lock"):
        for journal in root.glob(".s2s-backup-*/pending.json"):
            data = Path(json.loads(journal.read_text())["data"])
            with exclusive(data / LOCK):
                restore(root, journal.parent)
            print("Versión anterior recuperada. Repetí la actualización.")
            return False
        old = manifest(root)
        current, target = version(old["wheel"]), version(new["wheel"])
        if current < (0, 9, 1) or target <= current or current[:2] != target[:2]:
            raise ValueError("Se requiere una versión posterior de la misma serie")
        marker = root / ".meet2notes-data-location.json"
        if marker.exists() and json.loads(marker.read_text(encoding="utf8")).get("pending"):
            raise ValueError("Abrí la aplicación para terminar el traslado de datos y cerrala")
        data = installed_data(root, old["wheel"])
        if (
            not (data / "app.db").is_file()
            or data == root
            or data in root.parents
            or data.is_relative_to((root / ".venv").resolve())
        ):
            raise ValueError("Revisá la ubicación de la biblioteca antes de actualizar")
        with exclusive(data / LOCK):
            backup = Path(tempfile.mkdtemp(prefix=".s2s-backup-", dir=root))
            print(f"Copia privada en {backup}", flush=True)
            shutil.copytree(data, backup / "data", ignore=shutil.ignore_patterns(LOCK))
            apply(root, kit, backup, old, new, data)
    print("Say2Save actualizado a", ".".join(map(str, target)))
    return True


if __name__ == "__main__":
    sys.exit(0 if update(Path(sys.argv[1]).resolve(), KIT) else 1)
