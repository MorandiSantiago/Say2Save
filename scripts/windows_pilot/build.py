"""Build the Windows online pilot ZIP using only first-party files."""

import argparse
import hashlib
import json
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def build(wheel: Path, output: Path, desktop: Path | None = None):
    with (ROOT / "pyproject.toml").open("rb") as config:
        version = tomllib.load(config)["project"]["version"]
    if wheel.name != f"meet2notes-{version}-py3-none-any.whl":
        raise ValueError("Se requiere la rueda de la version actual de Say2Save")
    files = {
        name: (ROOT / name).read_bytes()
        for name in (
            "install.bat",
            "install.ps1",
            "start.bat",
            "LICENSE",
            "scripts/meeting_sync.py",
            "scripts/profile_package.py",
            "scripts/meeting_package.py",
        )
    }
    for name in ("pilot-setup.ps1", "prepare-pilot.py", "requirements-windows.txt", "LEEME.txt"):
        files[name] = (HERE / name).read_bytes()
    files[wheel.name] = wheel.read_bytes()
    if desktop is not None:
        for name in ("Instalar.exe", "Say2Save.exe"):
            files[name] = (desktop / name).read_bytes()
        for name in ("Actualizar.bat", "actualizar.ps1", "pilot_update.py"):
            files[name] = (HERE / name).read_bytes()
    lock = {
        "schema": 1,
        "profile": "say2save-pilot-cpu",
        "wheel": wheel.name,
        "wheel_sha256": hashlib.sha256(files[wheel.name]).hexdigest(),
        "requirements_sha256": hashlib.sha256(files["requirements-windows.txt"]).hexdigest(),
        "desktop": desktop is not None,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    files["pilot-lock.json"] = json.dumps(lock, indent=2).encode("ascii")
    with output.open("xb") as target:
        try:
            with ZipFile(target, "w") as archive:
                for name, data in sorted(files.items()):
                    archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
        except BaseException:
            target.close()
            output.unlink()
            raise
    return hashlib.sha256(output.read_bytes()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--desktop", type=Path)
    options = parser.parse_args()
    print(build(options.wheel, options.output, options.desktop), options.output)
