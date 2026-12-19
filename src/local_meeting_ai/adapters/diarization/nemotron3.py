"""Nemotron 3 in a private Transformers runtime; never upgrade the app's packages."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import site
import subprocess
import sys
import venv
from importlib.metadata import distributions
from pathlib import Path
from typing import Any
from uuid import uuid4

from local_meeting_ai.adapters.diarization.diarize_cpu import DiarizeCpuEngine
from local_meeting_ai.domain.entities import DiarizationSegment
from local_meeting_ai.domain.errors import CapabilityUnavailableError, JobCancelledError
from local_meeting_ai.domain.protocols import CancellationCheck, ProgressReporter

logger = logging.getLogger(__name__)
MODEL_ID = "nvidia/Nemotron-3-Diarization"
MODEL_REVISION = "f667ed73aee57d40cc39428eb768b4fd87a0a29e"
# Stable Transformers 5.17 does not yet implement this architecture.
TRANSFORMERS_REVISION = "d6c1e71bd717bf092f8293f0c3c9bd4a5ac5401a"
LIBROSA_REQUIREMENT = "librosa==0.11.0"
RUNTIME_CHECK = f"cpu-load:{LIBROSA_REQUIREMENT}"
WINDOWS_LOCK = Path(__file__).with_name("nemotron-windows.txt")
TRANSFORMERS_SHA256 = "633111469d6e4400ac2931cc21cb9dbae145cbc759df6cae1bbad43c6953fbf4"


def _windows_kit() -> bool:
    return sys.platform == "win32" and (Path(sys.prefix).parent / "pilot-lock.json").is_file()


class Nemotron3DiarizationEngine(DiarizeCpuEngine):
    """Reuse the isolated diarizer's serialized, cancellable JSON transport."""

    name = "nvidia-nemotron-3-diarization"

    def __init__(self, models_dir: Path) -> None:
        super().__init__(models_dir)
        self.runtime_dir = models_dir / "runtimes" / self.name
        self.legacy_marker = self._marker_path()
        self.runtime_check = RUNTIME_CHECK
        self.locked = _windows_kit()
        if self.locked:
            # Keep the previous environment intact for rollback.
            digest = hashlib.sha256(WINDOWS_LOCK.read_text("ascii").encode()).hexdigest()
            self.windows_runtime = self.runtime_dir.with_name("nemotron-win-" + digest[:12])
            self._select_windows_runtime()
            self.runtime_check = f"{RUNTIME_CHECK}:{digest}:{TRANSFORMERS_SHA256}"
        self.cache_dir = models_dir / "diarization" / self.name

    def capability(self) -> dict[str, Any]:
        result = super().capability()
        result.update({
            "display_name": "NVIDIA Nemotron 3 Diarization",
            "repository": MODEL_ID,
            "supported_providers": ["cpu", "cuda"],
            "max_speakers": 8,
            "supports_speaker_count": False,
            "download_size": "~400 MB model + private runtime dependencies",
            "compatibility_note": (
                "Up to 8 speakers, detected automatically. CPU or NVIDIA CUDA. "
                "Pinned preview runtime, isolated from other engines."
            ),
            "install_command": "meet2notes-models --models nvidia-nemotron-3-diarization",
        })
        result["worker"]["thread_prefix"] = self.name
        return result

    def _installation_marker(self, path: Path | None = None) -> list[str]:
        try:
            marker = json.loads((path or self._marker_path()).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return marker if isinstance(marker, list) else []

    def _matches_windows_host(self) -> bool:
        # Inspect paths before running any interpreter from a moved models folder.
        try:
            lines = (self.runtime_dir / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
            config = dict(line.split(" = ", 1) for line in lines if " = " in line)
            link = self.runtime_dir / "Lib" / "site-packages" / "meet2notes-host.pth"
            paths = link.read_text(encoding="utf-8").splitlines()
            return (
                Path(config["home"]) == Path(sys._base_executable).parent
                and Path(config["executable"]) == Path(sys.executable).resolve()
                and paths == site.getsitepackages()
            )
        except (KeyError, OSError, ValueError):
            return False

    def _select_windows_runtime(self) -> None:
        # Leave other installations intact, including their rollback markers.
        base = self.windows_runtime
        candidates = [base, *sorted(base.parent.glob(f"{base.name}-[0-9]*"))]
        for candidate in candidates:
            if candidate != base and not candidate.name[len(base.name) + 1:].isdigit():
                continue
            self.runtime_dir = candidate
            if self._matches_windows_host():
                return
            if self._marker_path().is_file():
                self.legacy_marker = self._marker_path()
        self.runtime_dir = base
        suffix = 0
        while self.runtime_dir.exists():
            suffix += 1
            self.runtime_dir = base.with_name(f"{base.name}-{suffix}")

    def _installed(self) -> bool:
        return (
            self._runtime_python().is_file()
            and (self.cache_dir / "model.safetensors").is_file()
            and self._installation_marker() == [TRANSFORMERS_REVISION, MODEL_REVISION, self.runtime_check]
            and (not self.locked or self._matches_windows_host())
        )

    def _prepare_sync(self, config: dict[str, Any], allow_model_download: bool) -> None:
        self._request_started("loading")
        failure = None
        try:
            if allow_model_download and not self._installed():
                self._install_runtime()
            if not self._installed():
                raise CapabilityUnavailableError(
                    "Install NVIDIA Nemotron 3 Diarization in Settings."
                )
            # Installation verifies a cold CPU load. Explicit Load keeps the selected device resident.
            if not allow_model_download:
                self._ensure_worker()
                response = self._request_worker({"action": "load", "config": config})
                self._check_response(response)
        except Exception as error:
            failure = error
            self.unload()
            raise
        finally:
            self._request_finished(failure)
            if failure is None and not self._worker_running():
                self._set_state("idle")

    def _diarize_sync(
        self, audio_path: Path, config: dict[str, Any],
        progress: ProgressReporter, is_cancelled: CancellationCheck,
    ) -> list[DiarizationSegment]:
        self._request_started("inferencing")
        failure = None
        try:
            if is_cancelled():
                raise JobCancelledError("Diarization was cancelled")
            if int(config.get("num_speakers", -1)) > 8:
                raise CapabilityUnavailableError(
                    "Nemotron 3 supports at most 8 speakers. Select another diarization engine "
                    "for meetings with more speakers."
                )
            self._ensure_worker()
            self._set_state("inferencing")
            progress(0.05, "Loading Nemotron 3 speaker analysis")
            response = self._request_worker(
                {"action": "diarize", "audio_path": str(audio_path), "config": config},
                progress, is_cancelled,
            )
            self._check_response(response)
            if is_cancelled():
                raise JobCancelledError("Diarization was cancelled")
            turns = [DiarizationSegment(**item) for item in response["segments"]]
            progress(0.98, f"Nemotron 3 detected {len({turn.speaker for turn in turns})} speakers")
            return turns
        except Exception as error:
            failure = error
            self.unload()
            raise
        finally:
            if not config.get("keep_model_loaded", True):
                self.unload()
            self._request_finished(failure)
            if failure is None and not self._worker_running():
                self._set_state("idle")

    @staticmethod
    def _check_response(response: dict[str, Any]) -> None:
        if not response.get("ok"):
            raise CapabilityUnavailableError(str(response.get("error", "Nemotron 3 failed")))

    def _check_windows_inventory(self) -> None:
        private = self.runtime_dir / "Lib" / "site-packages"
        expected = dict(line.split()[0].split("==") for line in WINDOWS_LOCK.read_text().splitlines())
        expected["transformers"] = "5.19.0.dev0"
        installed = {}
        for package in distributions(path=[str(private)]):
            name = package.metadata["Name"].lower().replace("_", "-")
            installed[name] = package.version
            if name == "transformers":
                origin = json.loads(package.read_text("direct_url.json") or "{}")
                hashes = origin.get("archive_info", {}).get("hashes", {})
                if hashes.get("sha256") != TRANSFORMERS_SHA256:
                    raise CapabilityUnavailableError("Unexpected Transformers archive")
        if installed != expected or not self._matches_windows_host():
            raise CapabilityUnavailableError("Unexpected Nemotron environment or host paths")

    def upgrade_windows_runtime(self) -> None:
        """Validate an existing kit without enabling a previously absent engine."""
        if not self.locked:
            raise CapabilityUnavailableError("Missing Windows kit manifest")
        # Uninstall removes the shared weights but preserves the RC11 rollback marker.
        if not (self.cache_dir / "model.safetensors").is_file():
            return
        if self._installed():
            self._check_windows_inventory()
            self._verify_cpu()
        elif self.legacy_marker.is_file() or self._runtime_python().is_file():
            self._install_runtime()

    def _verify_cpu(self) -> None:
        worker = Path(__file__).with_name("nemotron3_worker.py")
        self._run_install([str(self._runtime_python()), "-u", str(worker), "--verify",
                           str(self.cache_dir)], offline=True)

    def _install_runtime(self) -> None:
        self.unload()
        if self.locked:
            self._select_windows_runtime()
        marker = self._installation_marker()
        if self.locked and not marker:
            marker = self._installation_marker(self.legacy_marker)
        weights_ready = (
            marker[1:2] == [MODEL_REVISION]
            and (self.cache_dir / "model.safetensors").is_file()
        )
        python = self._runtime_python()
        worker = str(Path(__file__).with_name("nemotron3_worker.py"))
        pip = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
        if self.locked:
            self._prepare_runtime_environment()
            pip = [str(python), "-I", "-m", "pip", "--isolated", "install",
                   "--disable-pip-version-check", "--no-deps", "--require-hashes"]
            self._run_install([*pip, "--only-binary=:all:", "-r", str(WINDOWS_LOCK)])
            source = (f"https://github.com/huggingface/transformers/archive/"
                      f"{TRANSFORMERS_REVISION}.zip#sha256={TRANSFORMERS_SHA256}")
            self._run_install([*pip, "--no-build-isolation", "--use-pep517", source])
            self._run_install([str(python), "-I", "-m", "pip", "check"])
            self._check_windows_inventory()
        elif python.is_file() and marker[:1] == [TRANSFORMERS_REVISION]:
            logger.info("Repairing private Nemotron 3 runtime in %s", self.runtime_dir)
            self._run_install([*pip, LIBROSA_REQUIREMENT])
        else:
            self._prepare_runtime_environment()
            self._run_install([
                *pip,
                f"https://github.com/huggingface/transformers/archive/{TRANSFORMERS_REVISION}.zip",
                "torch>=2.6,<3", "numpy>=1.26,<2.4", "soundfile>=0.12,<1", "scipy>=1.12,<2",
                LIBROSA_REQUIREMENT,
            ])
        if not weights_ready:
            self._run_install([str(python), "-u", worker,
                               "--download", str(self.cache_dir), MODEL_REVISION])

        revisions = [TRANSFORMERS_REVISION, MODEL_REVISION]
        # Keep the asset revisions if verification fails, so retry can reuse the weights.
        self._write_installation_marker(revisions)
        self._verify_cpu()
        self._write_installation_marker([*revisions, self.runtime_check])

    def _write_installation_marker(self, values: list[str]) -> None:
        path = self._marker_path()
        temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(values), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _prepare_runtime_environment(self) -> None:
        logger.info("Creating private Nemotron 3 runtime in %s", self.runtime_dir)
        venv.EnvBuilder(with_pip=True).create(self.runtime_dir)
        python = self._runtime_python()
        # Reuse compatible heavy packages (especially CUDA Torch) read-only. Pip can
        # shadow them inside this venv but cannot uninstall packages outside it.
        probe = subprocess.run(
            [str(python), "-c", "import site; print(site.getsitepackages()[-1])"],
            capture_output=True, text=True, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        private_site = Path(probe.stdout.strip())
        private_site.mkdir(parents=True, exist_ok=True)
        (private_site / "meet2notes-host.pth").write_text(
            "\n".join(site.getsitepackages()) + "\n", encoding="utf-8",
        )

    def _run_install(self, command: list[str], *, offline: bool = False) -> None:
        environment = dict(os.environ, PYTHONUTF8="1", PIP_PROGRESS_BAR="off")
        if offline:
            environment.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            assert process.stdout is not None
            for line in process.stdout:
                if line.strip():
                    logger.info("Nemotron 3 install | %s", line.rstrip())
            return_code = process.wait()
        if return_code:
            if offline:
                raise CapabilityUnavailableError(
                    "Nemotron 3 could not load on CPU with local files. "
                    "See the installation log; retry Install to repair the private runtime."
                )
            raise CapabilityUnavailableError(
                "Nemotron 3 installation failed. See the installation log; retry Install."
            )

    def _ensure_worker(self) -> None:
        if self._worker_running():
            return
        if not self._installed():
            raise CapabilityUnavailableError("Install NVIDIA Nemotron 3 Diarization in Settings.")
        self._process = subprocess.Popen(
            [str(self._runtime_python()), "-u",
             str(Path(__file__).with_name("nemotron3_worker.py")), str(self.cache_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
