"""Prepare the pilot's voice assets and apply defaults only to a new library."""

import asyncio
import hashlib
import os
import sys
import threading
import time
import wave
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from huggingface_hub import snapshot_download

from local_meeting_ai.adapters.diarization.nemotron3 import Nemotron3DiarizationEngine
from local_meeting_ai.adapters.diarization.sherpa_onnx import (
    EMBEDDING_FILES,
    EMBEDDING_URLS,
    _download,
)
from local_meeting_ai.application.audio_setup import download_default_diarization
from local_meeting_ai.application.transcription_config import FASTER_WHISPER_MODEL_REPOSITORIES
from local_meeting_ai.config import AppSettings
from local_meeting_ai.infrastructure.audio_hardware import AudioRecommendation
from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.database.migrations import MigrationRunner
from local_meeting_ai.infrastructure.database.repositories import SettingsRepository
from local_meeting_ai.paths import AppPaths

WHISPER = {
    "base": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    "turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
}
TITANET_HASH = "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e"


def prepare_whisper(models, model, revision):
    snapshot = Path(
        snapshot_download(
            repo_id=FASTER_WHISPER_MODEL_REPOSITORIES[model],
            revision=revision,
            cache_dir=str(models),
            allow_patterns=[
                "config.json",
                "preprocessor_config.json",
                "model.bin",
                "tokenizer.json",
                "vocabulary.*",
            ],
        )
    )
    if not all(
        (snapshot / name).is_file() for name in ("config.json", "tokenizer.json", "model.bin")
    ):
        raise RuntimeError(f"Descarga incompleta: Whisper {model}")
    # Faster Whisper opens its local cache by repository name at runtime.
    refs = snapshot.parent.parent / "refs"
    refs.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=refs, delete=False) as temporary:
        temporary.write(revision.encode("ascii"))
    Path(temporary.name).replace(refs / "main")


def verified_titanet(path):
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == TITANET_HASH


def check_decoder():
    """Exercise the Faster Whisper/PyAV boundary before downloading any models."""
    from faster_whisper.audio import decode_audio

    sample = BytesIO()
    with wave.open(sample, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(32000))
    sample.seek(0)
    if len(decode_audio(sample)) != 16000:
        raise RuntimeError("No se pudo decodificar la muestra de control")


def prepare_nemotron(models, *, interval=15):
    # A download can reach 100% long before the secondary environment is ready.
    started = time.monotonic()
    done = threading.Event()

    def report():
        while not done.wait(interval):
            elapsed = int(time.monotonic() - started)
            print(f"Say2Save - Preparando Nemotron ({elapsed} s)", flush=True)

    print("Say2Save - Preparando Nemotron (0 s)", flush=True)
    reporter = threading.Thread(target=report, daemon=True)
    reporter.start()
    try:
        asyncio.run(download_default_diarization(models, "nemo-titanet"))
    finally:
        done.set()
        reporter.join()
    print("Say2Save - Nemotron listo.", flush=True)


def main():
    check_decoder()
    paths = AppPaths.from_settings(AppSettings())
    paths.ensure()
    db = Database(paths.database)
    MigrationRunner(db).apply()
    preferences = SettingsRepository(db)
    saved = preferences.get_all()
    models = Path(saved.get("models_directory") or paths.models)
    for model, revision in WHISPER.items():
        print("M2N_STEP:" + ("5" if model == "base" else "6"), flush=True)
        prepare_whisper(models, model, revision)
    print("M2N_STEP:7", flush=True)
    directory = models / "diarization" / "sherpa-onnx"
    directory.mkdir(parents=True, exist_ok=True)
    weight = directory / EMBEDDING_FILES["nemo-titanet"]
    if not verified_titanet(weight):
        with NamedTemporaryFile(dir=directory, delete=False) as temporary:
            pending = Path(temporary.name)
        try:
            _download(EMBEDDING_URLS["nemo-titanet"], pending)
            if not verified_titanet(pending):
                raise RuntimeError("La huella de TitaNet Small difiere de la del piloto")
            pending.replace(weight)
        finally:
            pending.unlink(missing_ok=True)
    print("M2N_STEP:8", flush=True)
    prepare_nemotron(models)
    defaults = AudioRecommendation(
        "say2save-pilot",
        "base",
        "turbo",
        "cpu",
        0,
        min(4, os.cpu_count() or 1),
        "Say2Save: Base en vivo, Turbo final y Nemotron en CPU.",
    ).preferences()
    defaults["voice_recognition_model"] = "nemo-titanet"
    # Preserve operator choices when setup is retried.
    preferences.update({key: value for key, value in defaults.items() if key not in saved})


def prepare_updated_runtime(database):
    # Read the preferences of the disposable migrated database only.
    saved = SettingsRepository(Database(database)).get_all()
    models = Path(saved.get("models_directory") or AppPaths.from_settings(AppSettings()).models)

    engine = Nemotron3DiarizationEngine(models)
    try:
        engine.upgrade_windows_runtime()
    finally:
        engine.shutdown()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--update-runtime":
        prepare_updated_runtime(Path(sys.argv[2]))
    else:
        main()
