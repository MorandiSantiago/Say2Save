"""Package reviewed Windows artifacts without contacting their sources."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_FILES = ("install.bat", "install.ps1", "start.bat", "LICENSE",
                "docs/DISTRIBUCION_WINDOWS.md")
EXCLUDED_WHEELS = frozenset({
    "accelerate", "fastembed", "llama-cpp-python", "litellm", "pyannote-audio",
    "sqlite-vec", "torch", "torchaudio", "transformers",
})
SAFE_PATH = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*/[a-zA-Z0-9][a-zA-Z0-9_.+-]*")
WINDOWS_DEVICES = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", re.I)


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def build_bundle(staging: Path, inventory: Path, output: Path) -> None:
    manifest = json.loads(inventory.read_text(encoding="utf-8"))
    files = validate_inventory(manifest, staging.resolve())
    manifest["launcher_sha256"] = {path: sha256_file(ROOT / path) for path in PUBLIC_FILES}
    # Exclusive creation preserves any existing bundle. Write only the reviewed
    # files, independent of anything else present in the checkout or staging.
    with output.open("xb") as target:
        try:
            with ZipFile(target, "w", ZIP_DEFLATED) as bundle:
                for path in PUBLIC_FILES:
                    bundle.write(ROOT / path, path)
                bundle.writestr("bundle-manifest.json", json.dumps(manifest, indent=2) + "\n")
                for name, source in files.items():
                    bundle.write(source, "payload/" + name)
        except BaseException:
            target.close()
            output.unlink()
            raise


def validate_inventory(manifest: dict[str, Any], staging: Path) -> dict[str, Path]:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    if (
        manifest.get("schema") != 1
        or manifest.get("target") != "windows-amd64"
        or manifest.get("profile") != "say2save-base"
        or manifest.get("voice_profile") is not None
        or manifest.get("app_version") != version
        or not re.fullmatch(r"3\.12\.\d+", manifest.get("python_version", ""))
        or not re.fullmatch(r"[0-9a-f]{40}", manifest.get("app_revision", ""))
    ):
        raise ValueError("Expected a Say2Save base inventory for this application and Python 3.12")

    files: dict[str, Path] = {}
    seen: set[str] = set()
    wheels: set[str] = set()
    notices: set[str] = set()
    referenced_notices: set[str] = set()
    media: dict[str, str] = {}
    python = f"python/python-{manifest['python_version']}-amd64.exe"
    for item in manifest["components"]:
        name = item["path"]
        if (
            not SAFE_PATH.fullmatch(name)
            or any(part.endswith(".") or WINDOWS_DEVICES.fullmatch(part)
                   for part in name.split("/"))
            or name.lower() in seen
        ):
            raise ValueError(f"Unsafe or duplicate artifact path: {name}")
        source = (staging / name).resolve()
        if not source.is_relative_to(staging) or not source.is_file():
            raise ValueError(f"Missing artifact or path outside staging: {name}")
        origin = urlsplit(item["source"])
        if (
            origin.scheme != "https" or not origin.hostname or origin.username is not None
            or origin.query or origin.fragment or item["redistribution"] != "approved"
            or not item["license"].strip() or not item["version"].strip()
            or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
        ):
            raise ValueError(f"Missing source, license, approval or SHA-256: {name}")
        if sha256_file(source) != item["sha256"]:
            raise ValueError(f"SHA-256 does not match: {name}")
        files[name] = source
        seen.add(name.lower())

        if name.startswith("notices/"):
            notices.add(name)
            continue
        if not isinstance(item["notices"], list) or not item["notices"]:
            raise ValueError(f"Missing license and redistribution notices: {name}")
        referenced_notices.update(item["notices"])
        if name == python and item["version"] == manifest["python_version"]:
            continue
        if name in {"ffmpeg/ffmpeg.exe", "ffmpeg/ffprobe.exe"}:
            media[name] = item["version"]
            continue
        parts = name.removeprefix("wheelhouse/").split("-")
        if (
            not name.startswith("wheelhouse/")
            or not name.endswith(("-win_amd64.whl", "-any.whl"))
            or len(parts) not in {5, 6}
            or parts[1] != item["version"]
        ):
            raise ValueError(f"Unexpected artifact in the base bundle: {name}")
        project = re.sub(r"[-_.]+", "-", parts[0].lower())
        if project in EXCLUDED_WHEELS or project in wheels:
            raise ValueError(f"Excluded or duplicate wheel: {project}")
        if project == "meet2notes" and parts[1] != version:
            raise ValueError("Application wheel version does not match the inventory")
        wheels.add(project)

    if not {"meet2notes", "numpy", "pyaudiowpatch"} <= wheels:
        raise ValueError("Missing application or Windows capture wheels")
    if python not in files or len(media) != 2 or len(set(media.values())) != 1:
        raise ValueError("Missing Python installer or matching FFmpeg and FFprobe")
    if notices != referenced_notices:
        raise ValueError("Every redistribution notice must be present and referenced")
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        build_bundle(args.staging, args.inventory, args.output)
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{sha256_file(args.output)}  {args.output.name}")


if __name__ == "__main__":
    main()
