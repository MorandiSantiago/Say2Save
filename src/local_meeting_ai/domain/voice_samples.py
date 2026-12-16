"""Keep two normalized takes in one playable file with a millisecond boundary."""

import re
import wave
from pathlib import Path

from .errors import ValidationError


def sample_boundary(path: Path) -> int | None:
    match = re.search(r"\.pair-(\d+)\.wav$", path.name)
    return int(match[1]) if match else None


def paired_path(path: Path, boundary_ms: int) -> Path:
    return path.with_suffix(f".pair-{boundary_ms}.wav")


def join_samples(first: Path, second: Path, destination: Path) -> Path:
    takes = []
    for path in (first, second):
        with wave.open(str(path), "rb") as source:
            frames = source.getnframes()
            params = source.getframerate(), source.getsampwidth(), source.getnchannels()
            if params != (16000, 2, 1):
                raise ValidationError("Expected normalized voice audio")
            if not 24000 <= frames <= 4800000:
                raise ValidationError("Cada muestra debe durar entre 1,5 segundos y 5 minutos.")
            # Only whole milliseconds are used by the sampling windows.
            pcm = source.readframes(frames)
            if len(pcm) != frames * 2 or not any(pcm):
                raise ValidationError("Revisá que las dos muestras tengan audio.")
            takes.append(pcm[: frames // 16 * 32])
    if takes[0] == takes[1]:
        raise ValidationError("Elegí dos grabaciones distintas de la misma persona.")
    target = paired_path(destination, len(takes[0]) // 32)
    try:
        with wave.open(str(target), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", ""))
            for take in takes:
                output.writeframesraw(take)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target
