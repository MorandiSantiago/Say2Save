from __future__ import annotations

import hashlib
import re
import secrets
import threading
import wave
from contextlib import ExitStack
from pathlib import Path

from local_meeting_ai.adapters.diarization.voice_sampling import exclusive_ranges, sample_ranges
from local_meeting_ai.domain.entities import (
    DiarizationSegment,
    Meeting,
    Recording,
    Speaker,
    SpeakerProfile,
    SpeakerTurn,
    Transcription,
)
from local_meeting_ai.domain.errors import (
    CapabilityUnavailableError,
    NotFoundError,
    ValidationError,
)
from local_meeting_ai.domain.protocols import AsyncUpload, AudioNormalizer, AudioRangeExporter
from local_meeting_ai.domain.voice_samples import (
    MAX_VOICE_TAKES,
    extra_samples,
    grouped_speech,
    join_samples,
    normalized_pcm,
    sample_boundary,
)
from local_meeting_ai.infrastructure.database.repositories import (
    MeetingRepository,
    RecordingRepository,
    SpeakerProfileRepository,
    TranscriptionRepository,
)
from local_meeting_ai.infrastructure.storage import MeetingStorage
from local_meeting_ai.infrastructure.voiceprint_cache import voiceprint_cache_path

from .speaker_audio import speaker_audio_ranges
from .speaker_text import speaker_turn_text


class SpeakerService:
    def __init__(
        self,
        *,
        meetings: MeetingRepository,
        recordings: RecordingRepository,
        transcriptions: TranscriptionRepository,
        storage: MeetingStorage,
        exporter: AudioRangeExporter,
        normalizer: AudioNormalizer,
        profiles: SpeakerProfileRepository,
    ) -> None:
        self.meetings = meetings
        self.recordings = recordings
        self.transcriptions = transcriptions
        self.storage = storage
        self.exporter = exporter
        self.normalizer = normalizer
        self.profiles = profiles
        self._sample_lock = threading.RLock()

    def profiles_list(self, search: str | None = None) -> list[SpeakerProfile]:
        return self.profiles.list(search=search)

    def profile_name_candidates(self, name: str) -> list[SpeakerProfile]:
        return self.profiles.name_candidates(_profile_name(name))

    def profile_meetings(self, profile_ids: list[int]) -> list[Meeting]:
        return self.profiles.meetings_for_profiles(profile_ids)

    def rename_profile(
        self, profile_id: int, name: str,
    ) -> SpeakerProfile:
        profile = self.profiles.update(
            profile_id, name=_profile_name(name),
        )
        if not profile:
            raise NotFoundError("Saved voice not found")
        return profile

    def delete_profile(self, profile_id: int, *, clear_history: bool = False) -> None:
        with self._sample_lock:
            self._delete_profile(profile_id, clear_history=clear_history)

    def _delete_profile(self, profile_id: int, *, clear_history: bool) -> None:
        profile = self.profiles.get(profile_id)
        root = (self.storage.paths.root / "speaker_profiles").resolve()
        sample = Path(profile.sample_path) if profile and profile.sample_path else (
            root / f"voice-{profile_id}.wav"
        )
        samples = [sample] if profile else [sample, *root.glob(f"voice-{profile_id}.pair-*.wav")]
        if sample.resolve().is_relative_to(root):
            samples.extend(extra_samples(sample).values())
        samples.extend(root.glob(f"voice-{profile_id}.extra-*.wav"))
        samples.extend(root.glob(f"voice-{profile_id}.pair-*.extra-*.wav"))
        paths = [
            path for item in samples for path in (item, voiceprint_cache_path(item))
            if path.resolve().is_relative_to(root)
        ]
        if profile:
            self.profiles.delete(profile_id, clear_history=clear_history)
        elif not any(path.is_file() for path in paths):
            raise NotFoundError("Saved voice not found")
        try:
            for path in set(paths):
                path.unlink(missing_ok=True)
        except OSError as error:
            raise CapabilityUnavailableError(
                "The voice profile was removed. Retry deletion to remove its local sample files."
            ) from error

    def set_identity(
        self, transcription_id: int, speaker_id: int, profile_id: int | None,
    ) -> Speaker:
        with self._sample_lock:
            speaker = self.profiles.set_speaker_identity(transcription_id, speaker_id, profile_id)
        if speaker is None:
            raise NotFoundError("Speaker does not belong to this transcription")
        return speaker

    def profile_sample(self, profile_id: int) -> Path:
        profile = self.profiles.get(profile_id)
        if not profile or not profile.sample_path:
            raise NotFoundError("Saved voice sample not found")
        path = Path(profile.sample_path).resolve()
        profile_root = (self.storage.paths.root / "speaker_profiles").resolve()
        if not path.is_relative_to(profile_root) or not path.is_file():
            raise NotFoundError("Saved voice sample not found")
        return path

    async def upload_take(self, profile_id: int, upload: AsyncUpload) -> int:
        original = self.profile_sample(profile_id)
        stored = await self.storage.save_speaker_profile_sample(profile_id, upload)
        source = Path(stored.path)
        target = source.with_suffix(".normalized.wav")
        try:
            await self.normalizer.normalize_for_transcription(
                source, target, sample_rate=16000, channels=1,
            )
            pcm = normalized_pcm(target)
            with self._sample_lock:
                if self.profile_sample(profile_id) != original:
                    raise ValidationError("El perfil cambió. Volvé a abrirlo.")
                extras = extra_samples(original)
                boundary = sample_boundary(original)
                if len(extras) + 1 + int(boundary is not None) >= MAX_VOICE_TAKES:
                    raise ValidationError("El perfil ya tiene tres tomas.")
                for path in (original, *extras.values()):
                    with wave.open(str(path), "rb") as audio:
                        # Initial enrollment can contain two consecutive recordings.
                        starts = [0, boundary * 16] if path == original and boundary else [0]
                        ends = [*starts[1:], audio.getnframes()]
                        for start, end in zip(starts, ends, strict=True):
                            if (end - start) // 16 * 32 == len(pcm):
                                audio.setpos(start)
                                if audio.readframes(len(pcm) // 2) == pcm:
                                    raise ValidationError("Esta muestra ya está en el perfil.")
                # Keep the ID within JavaScript's safe integer range.
                take_id = -1 - secrets.randbelow(2**52)
                destination = original.with_suffix(f".extra-{take_id}.wav")
                if destination.exists() or destination.is_symlink():
                    raise ValidationError("Volvé a intentar guardar la muestra.")
                target.rename(destination)
                return take_id
        except (EOFError, wave.Error) as exc:
            raise ValidationError("No se pudo leer la muestra de voz.") from exc
        finally:
            source.unlink(missing_ok=True)
            target.unlink(missing_ok=True)

    def additional_take(
        self, transcription_id: int, speaker_id: int, profile_id: int,
        *, confirm_digest: str | None = None,
    ) -> tuple[bytes, str]:
        with self._sample_lock:
            version = self.transcriptions.get(transcription_id)
            speaker = self.transcriptions.get_speaker(speaker_id)
            if (not version or not speaker or version.meeting_id != speaker.meeting_id
                    or not speaker.identity_manual or speaker.profile_id != profile_id):
                raise ValidationError("Confirmá primero la identidad del hablante.")
            original = self.profile_sample(profile_id)
            extras = extra_samples(original)
            if version.meeting_id in extras:
                raise ValidationError("Ya guardaste una muestra de esta reunión.")
            if len(extras) + 1 + int(sample_boundary(original) is not None) >= MAX_VOICE_TAKES:
                raise ValidationError(
                    "El perfil ya tiene tres tomas. Podés quitar una en Hablantes."
                )
            recording = self._recording_for_version(version)
            turns = [
                DiarizationSegment(t.start_ms, t.end_ms, t.speaker_id)
                for t in self.transcriptions.speaker_turns(transcription_id)
            ]
            # Never include a block manually excluded or attributed to another person.
            turns.extend(
                DiarizationSegment(s.start_ms, s.end_ms, -1)
                for s in self.transcriptions.segments(transcription_id)
                if s.metadata.get("speaker_manual") and s.speaker_id != speaker_id
            )
            ranges = exclusive_ranges(turns).get(speaker_id, [])
            try:
                with wave.open(recording.local_path, "rb") as audio:
                    data = grouped_speech(audio, ranges)
            except (OSError, EOFError, wave.Error) as exc:
                raise ValidationError("No se pudo leer el audio de la reunión.") from exc
            if not data:
                raise ValidationError("Not enough isolated speech to save this voice")
            digest = hashlib.sha256(data).hexdigest()
            if confirm_digest is not None:
                if digest != confirm_digest:
                    raise ValidationError("El audio cambió. Volvé a escuchar la muestra.")
                destination = original.with_suffix(f".extra-{version.meeting_id}.wav")
                try:
                    with destination.open("xb") as output:
                        try:
                            output.write(data)
                            output.flush()
                        except OSError:
                            output.close()
                            destination.unlink(missing_ok=True)
                            raise
                except OSError as exc:
                    raise CapabilityUnavailableError("No se pudo guardar la muestra.") from exc
            return data, digest

    def remove_take(self, profile_id: int, meeting_id: int) -> None:
        with self._sample_lock:
            path = extra_samples(self.profile_sample(profile_id)).get(meeting_id)
            if path is None:
                raise NotFoundError("Saved voice sample not found")
            path.unlink()

    async def create_profile_from_speaker(
        self, transcription_id: int, speaker_id: int, *,
        name: str | None = None,
    ) -> SpeakerProfile:
        speaker = next((
            item for item in self.transcriptions.speakers_for_transcription(transcription_id)
            if item.id == speaker_id
        ), None)
        if speaker is None:
            raise NotFoundError("Speaker does not belong to this transcription")
        profile = self.profiles.create(
            name=_profile_name(speaker.display_name if name is None else name),
            sample_path=None,
        )
        try:
            destination = self.storage.speaker_profile_path(profile.id)
            await self.export_voice_sample(transcription_id, speaker_id, destination)
            profile = self.profiles.update(profile.id, sample_path=str(destination)) or profile
            self.set_identity(transcription_id, speaker_id, profile.id)
            return profile
        except Exception:
            self.storage.speaker_profile_path(profile.id).unlink(missing_ok=True)
            self.profiles.delete(profile.id)
            raise

    async def export_voice_sample(
        self, transcription_id: int, speaker_id: int, destination: Path,
    ) -> None:
        """Export bounded identity samples, independently of full speaker exports."""
        transcription = self.transcriptions.get(transcription_id)
        speaker = self.transcriptions.get_speaker(speaker_id)
        if not transcription or not speaker or speaker.meeting_id != transcription.meeting_id:
            raise NotFoundError("Speaker or transcription not found")
        recording = self._recording_for_version(transcription)
        turns = self.transcriptions.speaker_turns(transcription_id)
        clean = exclusive_ranges([
            DiarizationSegment(t.start_ms, t.end_ms, t.speaker_id) for t in turns
        ])
        duration = recording.duration_ms or max((t.end_ms for t in turns), default=0)
        ranges = sample_ranges(clean.get(speaker_id, []), duration)[:5]
        if not ranges:
            raise ValidationError("Not enough isolated speech to save this voice")
        await self.exporter.export_audio_ranges(
            Path(recording.local_path), destination, sorted(ranges), output_format="wav",
        )

    async def create_profile_from_upload(
        self, name: str, upload: object, *, allow_microphone_sample: bool = False,
        second_upload: object | None = None,
    ) -> SpeakerProfile:
        profile = self.profiles.create(
            name=_profile_name(name), sample_path=None,
        )
        destination = self.storage.speaker_profile_path(profile.id)
        try:
            with ExitStack() as cleanup:
                inputs = [upload] if second_upload is None else [upload, second_upload]
                normalized = []
                for index, item in enumerate(inputs):
                    stored = await self.storage.save_speaker_profile_sample(
                        profile.id, item,  # type: ignore[arg-type]
                        allow_microphone_sample=allow_microphone_sample and index == 0,
                    )
                    source = Path(stored.path)
                    target = destination if len(inputs) == 1 else destination.with_suffix(
                        f".take-{index}.wav"
                    )
                    if target != destination:
                        cleanup.callback(target.unlink, missing_ok=True)
                    try:
                        await self.normalizer.normalize_for_transcription(
                            source, target, sample_rate=16000, channels=1,
                        )
                    finally:
                        source.unlink(missing_ok=True)
                    normalized.append(target)
                if second_upload is not None:
                    destination = join_samples(normalized[0], normalized[1], destination)
            saved = self.profiles.update(profile.id, sample_path=str(destination))
            if saved is None:
                raise NotFoundError("Saved voice not found")
            return saved
        except BaseException:
            destination.unlink(missing_ok=True)
            self.profiles.delete(profile.id)
            raise

    def list_for_transcription(
        self,
        transcription_id: int,
    ) -> tuple[list[Speaker], list[SpeakerTurn]]:
        if not self.transcriptions.get(transcription_id):
            raise NotFoundError("Transcription not found")
        return (
            self.transcriptions.speakers_for_transcription(transcription_id),
            self.transcriptions.speaker_turns(transcription_id),
        )

    def rename(
        self, speaker_id: int, display_name: str, transcription_id: int | None = None,
    ) -> Speaker:
        clean_name = " ".join(display_name.split())
        if not clean_name:
            raise ValidationError("A speaker name is required")
        speaker = self.transcriptions.rename_speaker(speaker_id, clean_name, transcription_id)
        if not speaker:
            raise NotFoundError("Speaker not found")
        return speaker

    async def export_audio(
        self,
        transcription_id: int,
        speaker_id: int,
        output_format: str,
        *,
        ui_language: str = "en",
    ) -> tuple[Path, str, str]:
        transcription = self.transcriptions.get(transcription_id)
        speaker = self.transcriptions.get_speaker(speaker_id)
        if not transcription or not speaker:
            raise NotFoundError("Speaker or transcription not found")
        if transcription.meeting_id != speaker.meeting_id:
            raise ValidationError("Speaker does not belong to this transcription")
        ranges = self.audio_ranges(transcription_id, speaker_id)
        if not ranges:
            raise ValidationError("This speaker has no audio fragments")
        recording = self._recording_for_version(transcription)
        meeting = self.meetings.get(transcription.meeting_id)
        if not meeting:
            raise NotFoundError("Meeting not found")
        destination = self.storage.speaker_export_path(
            meeting.uuid,
            speaker.id,
            output_format,
        )
        await self.exporter.export_audio_ranges(
            Path(recording.local_path),
            destination,
            ranges,
            output_format=output_format,
            join_gap_ms=0,
        )
        filename = _speaker_download_filename(speaker, output_format, ui_language)
        media_type = _audio_media_type(output_format)
        return destination, filename, media_type

    def _recording_for_version(self, transcription: Transcription) -> Recording:
        recording_id = (
            transcription.diarization_recording_id or transcription.normalized_recording_id
        )
        recording = (
            self.recordings.get(recording_id)
            if recording_id is not None
            else self.recordings.latest_for_role(transcription.meeting_id, "normalized")
        )
        if not recording or recording.meeting_id != transcription.meeting_id:
            raise NotFoundError("The normalized meeting audio is unavailable")
        return recording

    def audio_ranges(self, transcription_id: int, speaker_id: int) -> list[tuple[int, int]]:
        return speaker_audio_ranges(
            self.transcriptions.speaker_turns(transcription_id, speaker_id),
            self.transcriptions.segments(transcription_id),
            speaker_id,
        )

    async def export_meeting_audio(
        self,
        transcription_id: int,
        output_format: str,
    ) -> tuple[Path, str, str]:
        transcription = self.transcriptions.get(transcription_id)
        if not transcription:
            raise NotFoundError("Transcription not found")
        recording = self._recording_for_version(transcription)
        meeting = self.meetings.get(transcription.meeting_id)
        if not meeting or not recording.duration_ms:
            raise NotFoundError("The normalized meeting audio is unavailable")
        destination = self.storage.meeting_export_path(meeting.uuid, output_format)
        await self.exporter.export_audio_ranges(
            Path(recording.local_path),
            destination,
            [(0, recording.duration_ms)],
            output_format=output_format,
        )
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", transcription.title).strip("-")
        filename = f"{safe_name or 'meeting'}.{output_format}"
        media_type = _audio_media_type(output_format)
        return destination, filename, media_type

    def export_text(
        self,
        transcription_id: int,
        speaker_id: int,
        *,
        ui_language: str = "en",
    ) -> tuple[str, str]:
        transcription = self.transcriptions.get(transcription_id)
        speaker = self.transcriptions.get_speaker(speaker_id)
        if not transcription or not speaker:
            raise NotFoundError("Speaker or transcription not found")
        if transcription.meeting_id != speaker.meeting_id:
            raise ValidationError("Speaker does not belong to this transcription")
        fragments = speaker_turn_text(
            self.transcriptions.segments(transcription_id),
            self.transcriptions.speaker_turns(transcription_id, speaker_id),
            speaker_id=speaker_id,
        )
        if not fragments:
            raise ValidationError("This speaker has no assigned transcript text")
        label = _speaker_export_label(speaker, ui_language)
        content = f"{label}\n\n" + "\n".join(text for _, text in fragments)
        return content + "\n", _speaker_download_filename(speaker, "txt", ui_language)


def _speaker_export_label(speaker: Speaker, ui_language: str) -> str:
    name = speaker.display_name
    if ui_language == "es" and speaker.profile_id is None and not speaker.identity_manual:
        generic = re.fullmatch(r"Speaker( [0-9]+)?", name, re.IGNORECASE)
        if generic:
            return f"Hablante{generic[1] or ''}"
    return name


def _speaker_download_filename(speaker: Speaker, extension: str, ui_language: str) -> str:
    label = _speaker_export_label(speaker, ui_language)
    safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "-", label).strip("-")
    fallback = "hablante" if ui_language == "es" else "speaker"
    return f"{safe_label or f'{fallback}-{speaker.id}'}.{extension}"


def _profile_name(name: str) -> str:
    name = name.strip()
    if not name or len(name) > 100:
        raise ValidationError("A speaker name between 1 and 100 characters is required")
    return name


def _audio_media_type(output_format: str) -> str:
    if output_format == "wav":
        return "audio/wav"
    if output_format == "flac":
        return "audio/flac"
    return "audio/mpeg"
