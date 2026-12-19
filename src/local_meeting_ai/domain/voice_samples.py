"""Keep two normalized takes in one playable file with a millisecond boundary."""

import io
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


MAX_VOICE_TAKES = 3


def extra_samples(original: Path) -> dict[int, Path]:
    """One independently removable take per meeting, beside the original."""
    prefix = original.stem + ".extra-"
    result = {}
    for path in sorted(original.parent.glob(prefix + "*.wav")):
        token = path.stem.removeprefix(prefix)
        if (token.isdecimal() and len(token) <= 19 and path.is_file()
                and not path.is_symlink() and path.parent == original.parent):
            result[int(token)] = path
    return result


TURN_TRIM_MS = 80
MIN_TURN_MS = 320
MAX_GROUPED_MS = 30_000


def grouped_speech(audio: wave.Wave_read, ranges: list[tuple[int, int]]) -> bytes:
    """Join up to 30 s of exclusive speech, trimming 80 ms at each turn boundary."""
    if (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) != (16000, 2, 1):
        raise ValidationError("Expected normalized voice audio")
    pcm = bytearray()
    remaining = MAX_GROUPED_MS * 16
    for start, end in ranges:
        if end - start <= MIN_TURN_MS:
            continue
        first = (start + TURN_TRIM_MS) * 16
        stop = min((end - TURN_TRIM_MS) * 16, audio.getnframes(), first + remaining)
        if stop <= first:
            continue
        audio.setpos(first)
        frames = audio.readframes(stop - first)
        pcm.extend(frames)
        remaining -= len(frames) // 2
        if not remaining:
            break
    if len(pcm) < 48000 or not any(pcm):
        return b""
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setparams((1, 2, 16000, 0, "NONE", ""))
        target.writeframes(pcm)
    return output.getvalue()
