"""Local version 1 meeting-package pilot for isolated libraries."""

from __future__ import annotations

import errno
import json
import ntpath
import os
import re
import shutil
import sqlite3
import time
import unicodedata
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, BinaryIO, Literal
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.database.repositories import _speaker_for_write
from local_meeting_ai.infrastructure.storage import ALLOWED_MEDIA_EXTENSIONS, MeetingStorage
from local_meeting_ai.instance_lock import _lock_file

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Ref = Annotated[str, Field(min_length=1, max_length=128)]
Milliseconds = Annotated[int, Field(ge=0)]
MAX_MANIFEST = 16 * 1024**2
MAX_ENTRIES = 2048
EMPTY_GUARD_GRACE_SECONDS = 60


class PackageError(ValueError):
    """The package cannot be exported or received by this pilot."""


class MissingParent(PackageError):
    """The preceding package has not arrived yet."""


class RevisionConflict(PackageError):
    """Local and incoming meeting histories diverged."""


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Meeting(Record):
    uuid: str
    title: str
    description: str | None
    source_type: Literal["manual", "imported"]
    language: str | None
    started_at: str | None
    ended_at: str | None
    duration_ms: Milliseconds | None
    created_at: str
    updated_at: str
    audio_deleted_at: str | None
    audio_deleted_bytes: int | None
    tags: list[str]


class Recording(Record):
    ref: Ref
    role: Literal["original", "normalized"]
    original_filename: str | None
    media_type: str | None
    size_bytes: Annotated[int, Field(gt=0)]
    duration_ms: Milliseconds | None
    sample_rate: int | None
    channels: int | None
    sha256: Digest
    created_at: str
    source_ref: Ref | None


class Word(Record):
    start: Annotated[float, Field(ge=0)]
    end: Annotated[float, Field(ge=0)]
    word: str
    probability: float | None = None


class Block(Record):
    ref: Ref
    segment_index: Annotated[int, Field(ge=0)]
    start_ms: Milliseconds
    end_ms: Milliseconds
    text: str
    confidence: float | None
    is_final: Literal[True]
    speaker_ref: Ref | None
    speaker_manual: bool
    words: list[Word] | None


class Speaker(Record):
    ref: Ref
    display_name: str
    confidence: float | None
    created_at: str
    ordinal: int | None
    identity_manual: bool
    summary_markdown: str | None
    summary_provider: str | None
    summary_model: str | None
    summary_updated_at: str | None


class Turn(Record):
    ref: Ref
    speaker_ref: Ref
    start_ms: Milliseconds
    end_ms: Milliseconds
    created_at: str


class Note(Record):
    ref: Ref
    provider: str
    model: str
    content_markdown: str | None
    created_at: str
    completed_at: str | None


class Version(Record):
    ref: Ref
    title: str
    engine: str
    model: str
    language: str | None
    created_at: str
    completed_at: str | None
    normalized_ref: Ref | None
    diarization_ref: Ref | None
    source_version_ref: Ref | None
    blocks: list[Block]
    speakers: list[Speaker]
    turns: list[Turn]
    notes: list[Note]


class Manifest(Record):
    group_id: str | None = None
    format_version: Literal[1]
    parent_revision: Digest | None
    active_version_ref: Ref
    meeting: Meeting
    recordings: list[Recording]
    versions: list[Version]


@dataclass(frozen=True)
class ImportResult:
    status: Literal["imported", "updated", "duplicate"]
    meeting_id: int
    revision: str


def _fields(row, model, **values):
    return model(**{key: row[key] for key in model.model_fields if key not in values}, **values)


def _rows(connection, query, value):
    return connection.execute(query, (value,)).fetchall()


def _references(connection, meeting_id):
    if not connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'meeting_package_refs'"
    ).fetchone():
        return {}
    return {
        (row["kind"], row["local_id"]): row["ref"]
        for row in _rows(
            connection, "SELECT * FROM meeting_package_refs WHERE meeting_id = ?", meeting_id
        )
    }


def _ordinal(key):
    match = re.fullmatch(r"diarization:(?:\d+:)?(\d+)", key or "")
    return int(match[1]) if match else None


def _export_version(connection, row, ref, recording_refs, version_refs, fallback, deleted):
    version_id = row["id"]
    blocks = _rows(
        connection,
        """
        SELECT * FROM transcript_segments WHERE transcription_id = ? ORDER BY segment_index
        """,
        version_id,
    )
    turns = _rows(
        connection,
        """
        SELECT * FROM speaker_turns WHERE transcription_id = ? ORDER BY start_ms, id
        """,
        version_id,
    )
    speaker_ids = {item["speaker_id"] for item in [*blocks, *turns]} - {None}
    speakers = []
    speaker_refs = {}
    positions = {
        row["speaker_id"]: row["position"]
        for row in _rows(
            connection,
            "SELECT speaker_id,position FROM meeting_package_speaker_order WHERE version_id=?",
            version_id,
        )
    }
    next_position = max(positions.values(), default=-1) + 1
    ordered_speakers = sorted(
        speaker_ids, key=lambda item: (positions.get(item, next_position), item)
    )
    for speaker_id in ordered_speakers:
        speaker = connection.execute(
            "SELECT * FROM speakers WHERE id = ?", (speaker_id,)
        ).fetchone()
        if speaker is None or speaker["meeting_id"] != row["meeting_id"]:
            raise PackageError("A version refers to a speaker from another meeting")
        # Legacy rows may be shared, so the reference is also scoped to the version.
        speaker_ref = ref("speaker", speaker_id)
        speaker_refs[speaker_id] = speaker_ref
        summary = {
            key: speaker[key] if speaker["summary_status"] == "completed" else None
            for key in (
                "summary_markdown",
                "summary_provider",
                "summary_model",
                "summary_updated_at",
            )
        }
        speakers.append(
            _fields(
                speaker,
                Speaker,
                ref=speaker_ref,
                ordinal=_ordinal(speaker["stable_key"]),
                identity_manual=bool(speaker["identity_manual"]),
                **summary,
            )
        )

    portable_blocks = []
    for block in blocks:
        metadata = json.loads(block["metadata_json"] or "{}")
        words = metadata.get("words")
        if words is not None:
            words = [
                Word(**{key: word[key] for key in Word.model_fields if key in word})
                for word in words
            ]
        portable_blocks.append(
            _fields(
                block,
                Block,
                ref=ref("block", block["id"]),
                words=words,
                speaker_manual=bool(metadata.get("speaker_manual")),
                speaker_ref=speaker_refs.get(block["speaker_id"]),
                is_final=bool(block["is_final"]),
            )
        )
    normalized = row["normalized_recording_id"]
    diarization = row["diarization_recording_id"]
    if any(link is not None and link not in recording_refs for link in (normalized, diarization)):
        raise PackageError("A version refers to a missing recording")
    if normalized is None and diarization is None and not deleted:
        if fallback is None:
            raise PackageError(f"Ambiguous audio for version {version_refs[version_id]}")
        normalized = fallback
    settings = json.loads(row["settings_json"] or "{}")
    return _fields(
        row,
        Version,
        ref=version_refs[version_id],
        normalized_ref=recording_refs.get(normalized),
        diarization_ref=recording_refs.get(diarization),
        source_version_ref=version_refs.get(settings.get("source_transcription_id")),
        blocks=portable_blocks,
        speakers=speakers,
        turns=[
            _fields(
                turn,
                Turn,
                ref=ref("turn", turn["id"]),
                speaker_ref=speaker_refs[turn["speaker_id"]],
            )
            for turn in turns
        ],
        notes=[
            _fields(note, Note, ref=ref("note", note["id"]))
            for note in _rows(
                connection,
                """
                SELECT * FROM summaries WHERE transcription_id = ? AND status = 'completed'
                ORDER BY id
                """,
                version_id,
            )
        ],
    )


def _transfer(source: BinaryIO, destination: BinaryIO | None, maximum: int):
    digest = sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        size += len(chunk)
        if size > maximum:
            raise PackageError("A media entry exceeds its allowed size")
        digest.update(chunk)
        if destination is not None:
            destination.write(chunk)
    return size, digest.hexdigest()


def export_meeting(
    database: Database,
    storage: MeetingStorage,
    meeting_uuid: str,
    destination: Path,
) -> Path:
    """Keep the published lineage in the library, then deliver an immutable ZIP."""
    destination.mkdir(parents=True, exist_ok=True)
    spool = storage.paths.root / "meeting-exchange" / "outbox"
    spool.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=spool, suffix=".partial", delete=False) as stream:
        pending = Path(stream.name)
    try:
        with database.transaction(immediate=True) as connection:
            _pilot_tables(connection)
            _allow_export(connection, meeting_uuid)
            with ZipFile(pending, "w", ZIP_STORED) as archive:
                bindings = {}
                manifest = _snapshot(connection, storage, meeting_uuid, archive, bindings)
                _validate(manifest, storage)
                meeting_id = connection.execute(
                    "SELECT id FROM meetings WHERE uuid=?", (meeting_uuid,)
                ).fetchone()[0]
                head = _head(connection, meeting_id)
                content = _content_hash(manifest)
                if head:
                    manifest.parent_revision = (
                        head["parent"] if head["content"] == content else head["revision"]
                    )
                payload = manifest.model_dump_json(exclude_unset=True).encode()
                if len(payload) > MAX_MANIFEST:
                    raise PackageError("Manifest exceeds the pilot size limit")
                archive.writestr("manifest.json", payload)
            revision = sha256(payload).hexdigest()
            saved = spool / f"{revision}.zip"
            verified = False
            if head and head["content"] == content:
                saved = spool / f"{head['revision']}.zip"
                verified = saved.is_file() and verified_package(saved, storage)
                if not verified and revision != head["revision"]:
                    raise PackageError("Cannot rebuild the package with its original revision")
                revision = head["revision"]
            elif saved.is_file():
                verified = verified_package(saved, storage)
            if not verified:
                pending.replace(saved)
            if head is None or head["content"] != content:
                connection.executemany(
                    "INSERT OR IGNORE INTO meeting_package_refs(meeting_id,kind,local_id,ref) "
                    "VALUES (?,?,?,?)",
                    (
                        (meeting_id, kind, local_id, ref)
                        for (_, kind, ref), local_id in bindings.items()
                    ),
                )
            _remember(connection, meeting_id, revision, manifest.parent_revision, content)
        with database.transaction(immediate=True) as connection:
            _allow_export(connection, meeting_uuid)
            target = destination / saved.name
            refresh = target.is_file() and not saved.samefile(target) and not verified_package(
                target, storage
            )
            return deliver_package(saved, destination, refresh=refresh)
    finally:
        pending.unlink(missing_ok=True)


@contextmanager
def _pending_delivery(destination):
    # Keep the lock separate so Windows can rename the completed file while locked.
    guard = destination / f"m2n-delivery-{uuid4().hex}.lock"
    pending = guard.with_suffix(".partial")
    handle = guard.open("xb")
    try:
        with handle:
            _lock_file(handle)
            # A sweep may have acquired the new guard first, before we locked it.
            if not guard.exists():
                raise FileNotFoundError("Delivery lock disappeared before copying")
            with pending.open("xb"):
                pass
            try:
                yield pending
            finally:
                pending.unlink(missing_ok=True)
    finally:
        if not pending.exists():
            guard.unlink(missing_ok=True)


def sweep_deliveries(folder: Path) -> dict[str, str]:
    """Reclaim interrupted transfers only when their matching lock is available."""
    errors = {}
    for guard in folder.glob("m2n-delivery-*.lock"):
        if not re.fullmatch(r"m2n-delivery-[0-9a-f]{32}\.lock", guard.name):
            continue
        pending = guard.with_suffix(".partial")
        try:
            if guard.is_symlink() or pending.is_symlink():
                continue
            # Another writer may have just created the guard and not locked it yet.
            # Only an empty marker gets a grace period, never a staged audio file.
            if (
                not pending.exists()
                and time.time() - guard.stat().st_mtime < EMPTY_GUARD_GRACE_SECONDS
            ):
                continue
            with guard.open("r+b") as handle:
                try:
                    _lock_file(handle)
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EAGAIN):
                        continue  # Active transfer.
                    raise
                pending.unlink(missing_ok=True)
                if os.name != "nt":
                    guard.unlink(missing_ok=True)  # Remove under flock before releasing it.
            if os.name == "nt":
                guard.unlink(missing_ok=True)  # Windows protects open handles from deletion.
        except FileNotFoundError:
            continue  # Finished concurrently or not a managed transfer.
        except OSError as exc:
            errors[f"delivery:{pending.name}"] = str(exc)
    return errors


def deliver_package(source, destination, *, create=True, refresh=False):
    if create:
        destination.mkdir(parents=True, exist_ok=True)
    target = destination / source.name
    if target.exists() and (not refresh or source.samefile(target)):
        return target
    with _pending_delivery(destination) as pending:
        shutil.copyfile(source, pending)
        pending.replace(target)
    return target


def _content_hash(manifest):
    snapshot = manifest.model_copy(update={"parent_revision": None})
    return sha256(snapshot.model_dump_json(exclude_unset=True).encode()).hexdigest()


def _snapshot(connection, storage, meeting_uuid, archive=None, bindings=None):
    meeting = connection.execute(
        "SELECT * FROM meetings WHERE uuid = ?", (meeting_uuid,)
    ).fetchone()
    if meeting is None:
        raise PackageError("Meeting not found")
    meeting_id = meeting["id"]
    refs = _references(connection, meeting_id)

    def ref(kind, obj_id):
        existing = refs.get((kind, obj_id))
        if existing is not None:
            return existing
        candidate = str(obj_id)
        reserved = {value for (ref_kind, _), value in refs.items() if ref_kind == kind}
        while candidate in reserved:
            candidate = f"local-{candidate}"
        return candidate

    versions = _rows(
        connection,
        """
        SELECT * FROM transcriptions WHERE meeting_id = ? AND status = 'completed' ORDER BY id
        """,
        meeting_id,
    )
    active = [row for row in versions if row["is_active"]]
    if len(active) != 1:
        raise PackageError("The meeting needs exactly one active completed version")
    version_refs = {row["id"]: ref("version", row["id"]) for row in versions}
    deleted = meeting["audio_deleted_at"] is not None
    rows = (
        []
        if deleted
        else _rows(
            connection, "SELECT * FROM recordings WHERE meeting_id = ? ORDER BY id", meeting_id
        )
    )
    normalized = [row["id"] for row in rows if row["role"] == "normalized"]
    fallback = normalized[0] if len(normalized) == 1 else None
    links = ("normalized_recording_id", "diarization_recording_id")
    required = {row[key] for row in versions for key in links if row[key] is not None}
    if fallback is not None and any(all(row[key] is None for key in links) for row in versions):
        required.add(fallback)
    rows = [row for row in rows if row["role"] == "original" or row["id"] in required]
    recording_refs = {row["id"]: ref("recording", row["id"]) for row in rows}
    if bindings is not None:
        for kind, references in (("version", version_refs), ("recording", recording_refs)):
            for local_id, portable in references.items():
                bindings[None, kind, portable] = local_id
    recordings = []
    included = set()
    for row in rows:
        path = Path(row["local_path"]).resolve()
        if not path.is_relative_to(storage.meeting_root(meeting_uuid).resolve()):
            raise PackageError("A recording is outside the managed meeting folder")
        with path.open("rb") as source:
            size, digest = _transfer(source, None, storage.max_upload_bytes)
            if row["sha256"] is not None and row["sha256"].lower() != digest:
                raise PackageError(f"Recording {row['id']} differs from its stored SHA-256")
            if archive is not None and digest not in included:
                source.seek(0)
                with archive.open(f"media/{digest}", "w", force_zip64=True) as entry:
                    if _transfer(source, entry, size) != (size, digest):
                        raise PackageError("A recording changed during export")
                included.add(digest)
        metadata = json.loads(row["metadata_json"] or "{}")
        recordings.append(
            _fields(
                row,
                Recording,
                ref=recording_refs[row["id"]],
                size_bytes=size,
                sha256=digest,
                original_filename=ntpath.basename(row["original_filename"] or "") or None,
                source_ref=recording_refs.get(metadata.get("source_recording_id")),
            )
        )
    tags = _rows(
        connection,
        """
        SELECT t.id, t.name FROM meeting_tags t JOIN meeting_tag_links l ON t.id = l.tag_id
        WHERE l.meeting_id = ? ORDER BY t.name_key
        """,
        meeting_id,
    )
    spellings = {}
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'meeting_package_tag_spellings'"
    ).fetchone():
        spellings = {
            (tag["tag_id"], tag["local_name"]): tag["received_name"]
            for tag in _rows(
                connection,
                "SELECT * FROM meeting_package_tag_spellings WHERE meeting_id = ?",
                meeting_id,
            )
        }
    # Deleted audio may leave old relations in databases predating audio deletion.
    version_rows = [
        dict(row) | {"normalized_recording_id": None, "diarization_recording_id": None}
        if deleted
        else row
        for row in versions
    ]

    def export_version(row):
        version_ref = version_refs[row["id"]]

        def scoped_ref(kind, local_id):
            portable = ref(kind, local_id)
            if bindings is not None:
                bindings[version_ref, kind, portable] = local_id
            return portable

        return _export_version(
            connection, row, scoped_ref, recording_refs, version_refs, fallback, deleted
        )

    scope = connection.execute(
        "SELECT group_id FROM meeting_sync_scope WHERE uuid=?", (meeting_uuid,)
    ).fetchone()
    return Manifest(
        **({"group_id": scope[0]} if scope else {}),
        format_version=1,
        parent_revision=None,
        active_version_ref=version_refs[active[0]["id"]],
        meeting=_fields(
            meeting,
            Meeting,
            tags=[spellings.get((tag["id"], tag["name"]), tag["name"]) for tag in tags],
        ),
        recordings=recordings,
        versions=[export_version(row) for row in version_rows],
    )


def _by_ref(items):
    indexed = {item.ref: item for item in items}
    if len(indexed) != len(items):
        raise PackageError("Duplicate object reference")
    return indexed


def _validate(manifest, storage):
    try:
        canonical_uuid = str(UUID(manifest.meeting.uuid))
    except ValueError as exc:
        raise PackageError("Invalid meeting UUID") from exc
    if canonical_uuid != manifest.meeting.uuid:
        raise PackageError("Invalid meeting UUID")
    versions = _by_ref(manifest.versions)
    if manifest.active_version_ref not in versions:
        raise PackageError("Missing active version")
    recordings = _by_ref(manifest.recordings)
    if manifest.meeting.audio_deleted_at and recordings:
        raise PackageError("Deleted audio cannot be included")
    media = {}
    for recording in recordings.values():
        if recording.source_ref is not None:
            source = recordings.get(recording.source_ref)
            if recording.role != "normalized" or source is None or source.role != "original":
                raise PackageError("Invalid recording source")
        if media.setdefault(recording.sha256, recording.size_bytes) != recording.size_bytes:
            raise PackageError("Inconsistent size for the same audio content")
    limit = storage.max_upload_bytes
    if len(media) >= MAX_ENTRIES or any(size > limit for size in media.values()):
        raise PackageError("Package exceeds the pilot media limits")
    if sum(media.values()) > 4 * limit:
        raise PackageError("Package exceeds the pilot total media limit")
    checked = set()
    for ref in versions:
        chain = set()
        while ref is not None and ref not in checked:
            if ref not in versions or ref in chain:
                raise PackageError("Invalid source version chain")
            chain.add(ref)
            ref = versions[ref].source_version_ref
        checked.update(chain)
    for version in versions.values():
        audio_links = (version.normalized_ref, version.diarization_ref)
        if not manifest.meeting.audio_deleted_at and all(link is None for link in audio_links):
            raise PackageError("Missing audio for a version")
        for link in audio_links:
            if link is not None and (
                link not in recordings or recordings[link].role != "normalized"
            ):
                raise PackageError("Invalid version recording")
        speakers = _by_ref(version.speakers)
        blocks = _by_ref(version.blocks)
        turns = _by_ref(version.turns)
        _by_ref(version.notes)
        if len({block.segment_index for block in blocks.values()}) != len(blocks):
            raise PackageError("Duplicate block index")
        for block in blocks.values():
            if block.end_ms < block.start_ms or any(
                word.end < word.start for word in block.words or []
            ):
                raise PackageError("Invalid block timing")
            if block.speaker_ref is not None and block.speaker_ref not in speakers:
                raise PackageError("Unknown block speaker")
        for turn in turns.values():
            if turn.end_ms <= turn.start_ms or turn.speaker_ref not in speakers:
                raise PackageError("Invalid speaker turn")
    return media


def _unique_json(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise PackageError("Duplicate JSON field in manifest")
    return result


def _read_manifest(archive, package, storage):
    members = archive.infolist()
    names = {entry.filename for entry in members}
    if len(members) > MAX_ENTRIES or len(names) != len(members) or "manifest.json" not in names:
        raise PackageError("Invalid package inventory")
    if archive.getinfo("manifest.json").file_size > MAX_MANIFEST:
        raise PackageError("Manifest exceeds the pilot size limit")
    payload = archive.read("manifest.json")
    revision = sha256(payload).hexdigest()
    if package.name != f"{revision}.zip":
        raise PackageError("Manifest SHA-256 differs from the package name")
    try:
        manifest = Manifest.model_validate(json.loads(payload, object_pairs_hook=_unique_json))
    except (ValueError, RecursionError) as exc:
        raise PackageError("Invalid or unsupported manifest") from exc
    media = _validate(manifest, storage)
    sizes = {f"media/{digest}": size for digest, size in media.items()}
    if names != {"manifest.json", *sizes} or any(
        archive.getinfo(name).file_size != size for name, size in sizes.items()
    ):
        raise PackageError("Media entries differ from the manifest")
    return manifest, revision, media


def verified_package(package, storage):
    """Accept an existing delivery regardless of ZIP timestamps or compression."""
    try:
        with ZipFile(package) as archive:
            _, _, media = _read_manifest(archive, package, storage)
            for digest, size in media.items():
                with archive.open(f"media/{digest}") as source:
                    if _transfer(source, None, size) != (size, digest):
                        return False
    except (BadZipFile, PackageError, EOFError, RuntimeError, zlib.error):
        return False
    return True


def _insert(connection, table, values):
    # Tables and identifiers come only from the models and call sites in this module.
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    cursor = connection.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(values.values())
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _values(model, *excluded):
    return model.model_dump(exclude=set(excluded))


def _pilot_tables(connection):
    # Keep the assignment even after local deletion to prevent cross-group reimports.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_sync_scope (
            uuid TEXT PRIMARY KEY, group_id TEXT NOT NULL
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_speaker_order (
            version_id INTEGER NOT NULL REFERENCES transcriptions(id) ON DELETE CASCADE,
            speaker_id INTEGER NOT NULL REFERENCES speakers(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            PRIMARY KEY (version_id, speaker_id)
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_audio_holds (
            uuid TEXT PRIMARY KEY
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_covered (
            revision TEXT PRIMARY KEY,
            meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_confirmations (
            meeting_id INTEGER PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
            confirmed_at TEXT NOT NULL
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_heads (
            meeting_id INTEGER PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
            revision TEXT NOT NULL, parent TEXT, content TEXT NOT NULL
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_tag_spellings (
            meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
            tag_id INTEGER NOT NULL REFERENCES meeting_tags(id) ON DELETE CASCADE,
            local_name TEXT NOT NULL,
            received_name TEXT NOT NULL,
            PRIMARY KEY (meeting_id, tag_id)
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_receipts (
            revision TEXT PRIMARY KEY,
            meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS meeting_package_refs (
            meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            local_id INTEGER NOT NULL,
            ref TEXT NOT NULL,
            PRIMARY KEY (meeting_id, kind, local_id)
        )
        """)


def _audio_held(connection, uid):
    return (
        connection.execute(
            "SELECT 1 FROM meeting_package_audio_holds WHERE uuid=?", (uid,)
        ).fetchone()
        is not None
    )


def _allow_export(connection, uid):
    if _audio_held(connection, uid):
        raise PackageError("Historical audio hold: export suspended")


def hold_historical_audio(database, uid):
    """Locally authorized suspension persists even if the meeting row is later removed."""
    uid = str(UUID(uid))
    with database.transaction(immediate=True) as connection:
        _pilot_tables(connection)
        connection.execute("INSERT OR IGNORE INTO meeting_package_audio_holds VALUES (?)", (uid,))


def _head(connection, meeting_id):
    head = connection.execute(
        "SELECT * FROM meeting_package_heads WHERE meeting_id=?", (meeting_id,)
    ).fetchone()
    if head is None:
        # Before lineage support each imported meeting had exactly one root receipt.
        head = connection.execute(
            "SELECT revision, NULL AS parent, revision AS content FROM meeting_package_receipts "
            "WHERE meeting_id=?",
            (meeting_id,),
        ).fetchone()
    return head


def _remember(connection, meeting_id, revision, parent, content):
    if connection.execute(
        "SELECT 1 FROM meeting_package_heads WHERE meeting_id=? AND revision=?",
        (meeting_id, revision),
    ).fetchone():
        return
    connection.execute(
        "INSERT OR IGNORE INTO meeting_package_receipts(revision,meeting_id) VALUES (?,?)",
        (revision, meeting_id),
    )
    connection.execute(
        "INSERT INTO meeting_package_heads(meeting_id,revision,parent,content) VALUES (?,?,?,?) "
        "ON CONFLICT(meeting_id) DO UPDATE SET revision=excluded.revision, parent=excluded.parent, "
        "content=excluded.content",
        (meeting_id, revision, parent, content),
    )


def _update(connection, table, local_id, values):
    columns = ", ".join(f"{column}=?" for column in values)
    connection.execute(f"UPDATE {table} SET {columns} WHERE id=?", (*values.values(), local_id))


def _import_rows(connection, manifest, paths, meeting_id=None, bindings=None, unchanged=()):
    bindings = dict(bindings or {})
    values = _values(manifest.meeting, "tags") | {"status": "ready"}
    if meeting_id is None:
        meeting_id = _insert(connection, "meetings", values)
    else:
        _update(connection, "meetings", meeting_id, values)
        connection.execute("DELETE FROM meeting_tag_links WHERE meeting_id=?", (meeting_id,))
        connection.execute(
            "DELETE FROM meeting_package_tag_spellings WHERE meeting_id=?", (meeting_id,)
        )
    scope = None

    def add(table, kind, ref, values):
        key = scope, kind, ref
        existing = bindings.pop(key, None)
        if existing is not None:
            if key in unchanged:
                return existing
            if kind == "block":
                # A block can carry additional installation-specific metadata.
                old = connection.execute(
                    "SELECT metadata_json FROM transcript_segments WHERE id=?", (existing,)
                ).fetchone()[0]
                metadata = json.loads(old or "{}")
                metadata.pop("speaker_manual", None)
                metadata.pop("words", None)
                metadata.update(json.loads(values["metadata_json"]))
                values["metadata_json"] = json.dumps(metadata, ensure_ascii=False)
            _update(connection, table, existing, values)
            return existing
        local_id = _insert(connection, table, values)
        _insert(
            connection,
            "meeting_package_refs",
            {
                "meeting_id": meeting_id,
                "kind": kind,
                "local_id": local_id,
                "ref": ref,
            },
        )
        return local_id

    for label in manifest.meeting.tags:
        name = unicodedata.normalize("NFKC", " ".join(label.split()))
        if not 1 <= len(name) <= 40:
            raise PackageError("Invalid tag name")
        key = name.casefold()
        connection.execute(
            "INSERT OR IGNORE INTO meeting_tags(name, name_key) VALUES (?, ?)", (name, key)
        )
        connection.execute(
            """INSERT INTO meeting_package_tag_spellings
                   (meeting_id, tag_id, local_name, received_name)
               SELECT ?, id, name, ? FROM meeting_tags WHERE name_key = ? AND name <> ?""",
            (meeting_id, label, key, label),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO meeting_tag_links(meeting_id, tag_id)
            SELECT ?, id FROM meeting_tags WHERE name_key = ?
            """,
            (meeting_id, key),
        )

    recording_ids = {}
    for recording in manifest.recordings:
        recording_ids[recording.ref] = add(
            "recordings",
            "recording",
            recording.ref,
            _values(recording, "ref", "source_ref")
            | {
                "meeting_id": meeting_id,
                "local_path": str(paths[recording.sha256]),
            },
        )
    for recording in manifest.recordings:
        if recording.source_ref is not None:
            connection.execute(
                "UPDATE recordings SET metadata_json = json_set(COALESCE(metadata_json,'{}'), "
                "'$.source_recording_id', ?) WHERE id = ?",
                (
                    recording_ids[recording.source_ref],
                    recording_ids[recording.ref],
                ),
            )
    version_ids = {}
    for version in manifest.versions:
        version_ids[version.ref] = add(
            "transcriptions",
            "version",
            version.ref,
            _values(
                version,
                "ref",
                "normalized_ref",
                "diarization_ref",
                "source_version_ref",
                "blocks",
                "speakers",
                "turns",
                "notes",
            )
            | {
                "meeting_id": meeting_id,
                "status": "completed",
                "is_active": version.ref == manifest.active_version_ref,
                "normalized_recording_id": recording_ids.get(version.normalized_ref),
                "diarization_recording_id": recording_ids.get(version.diarization_ref),
            },
        )
    for version in manifest.versions:
        version_id = version_ids[version.ref]
        scope = version.ref
        if version.source_version_ref is not None:
            connection.execute(
                "UPDATE transcriptions SET settings_json = json_set(COALESCE(settings_json,'{}'), "
                "'$.source_transcription_id', ?) WHERE id = ?",
                (
                    version_ids[version.source_version_ref],
                    version_id,
                ),
            )
        speakers = {}
        for speaker in version.speakers:
            key = scope, "speaker", speaker.ref
            existing = bindings.get(key)
            if existing is not None and key not in unchanged:
                editable = _speaker_for_write(connection, existing, version_id)
                if editable is None:
                    raise PackageError("A speaker could not be mapped to its version")
                if editable["id"] != existing:
                    bindings[key] = editable["id"]
                    _insert(
                        connection,
                        "meeting_package_refs",
                        {
                            "meeting_id": meeting_id,
                            "kind": "speaker",
                            "local_id": editable["id"],
                            "ref": speaker.ref,
                        },
                    )
            speakers[speaker.ref] = add(
                "speakers",
                "speaker",
                speaker.ref,
                _values(speaker, "ref", "ordinal")
                | {
                    "meeting_id": meeting_id,
                    "stable_key": f"diarization:{version_id}:{speaker.ordinal}"
                    if speaker.ordinal is not None
                    else None,
                    "summary_status": "completed" if speaker.summary_markdown is not None else None,
                },
            )
        connection.execute(
            "DELETE FROM meeting_package_speaker_order WHERE version_id=?", (version_id,)
        )
        connection.executemany(
            "INSERT INTO meeting_package_speaker_order(version_id,speaker_id,position) "
            "VALUES (?,?,?)",
            ((version_id, speaker_id, index) for index, speaker_id in enumerate(speakers.values())),
        )
        # Vacate changed positions before inserting a split or swapping two blocks.
        # Valid package indices are nonnegative; the temporary positions are transactional.
        if bindings:
            desired = {
                bindings.get((scope, "block", block.ref)): block.segment_index
                for block in version.blocks
            }
            existing = _rows(
                connection,
                "SELECT id,segment_index FROM transcript_segments WHERE transcription_id=?",
                version_id,
            )
            connection.executemany(
                "UPDATE transcript_segments SET segment_index=-1-segment_index WHERE id=?",
                (
                    (row["id"],)
                    for row in existing
                    if desired.get(row["id"]) != row["segment_index"]
                ),
            )
        for block in version.blocks:
            metadata = {}
            if block.words is not None:
                metadata["words"] = [word.model_dump(exclude_unset=True) for word in block.words]
            if block.speaker_manual:
                metadata["speaker_manual"] = 1
            add(
                "transcript_segments",
                "block",
                block.ref,
                _values(block, "ref", "speaker_ref", "speaker_manual", "words")
                | {
                    "transcription_id": version_id,
                    "speaker_id": speakers.get(block.speaker_ref),
                    "metadata_json": json.dumps(metadata, ensure_ascii=False),
                },
            )
        for turn in version.turns:
            add(
                "speaker_turns",
                "turn",
                turn.ref,
                _values(turn, "ref", "speaker_ref")
                | {
                    "meeting_id": meeting_id,
                    "transcription_id": version_id,
                    "speaker_id": speakers[turn.speaker_ref],
                },
            )
        for note in version.notes:
            add(
                "summaries",
                "note",
                note.ref,
                _values(note, "ref")
                | {
                    "meeting_id": meeting_id,
                    "transcription_id": version_id,
                    "status": "completed",
                },
            )
    # A removed version or recording can still have installation-specific dependents.
    # Keep the complete revision available for an explicit decision in this case.
    for (_, kind, _), local_id in bindings.items():
        if kind in ("version", "recording"):
            raise RevisionConflict("Incoming revision removes a local version or recording")
        table = {"block": "transcript_segments", "turn": "speaker_turns", "note": "summaries"}.get(
            kind
        )
        if table is not None:
            connection.execute(f"DELETE FROM {table} WHERE id=?", (local_id,))
            connection.execute(
                "DELETE FROM meeting_package_refs WHERE meeting_id=? AND kind=? AND local_id=?",
                (meeting_id, kind, local_id),
            )
    return meeting_id


def _received_filename(suffix):
    # The database and manifest carry the full SHA-256; the local name only needs uniqueness.
    return f"pkg-v2-{uuid4().hex}{suffix}"


def _collect_interrupted(connection, storage, uid):
    """Called with the writer lock. Only the importer's reserved filenames are eligible."""
    root = storage.meeting_root(uid)
    referenced = {
        Path(row[0]).resolve()
        for row in connection.execute(
            "SELECT r.local_path FROM recordings r JOIN meetings m ON m.id=r.meeting_id "
            "WHERE m.uuid=?",
            (uid,),
        )
    }
    for folder in ("audio", "original", "temp"):
        for path in (root / folder).glob("pkg-*"):
            if (
                re.fullmatch(r"pkg-(?:[0-9a-f]{64}|v2-[0-9a-f]{32})\.[a-z0-9]+", path.name)
                and path.resolve() not in referenced
            ):
                path.unlink(missing_ok=True)


def _receive_media(connection, archive, manifest, storage, meeting, duplicate):
    uid = manifest.meeting.uuid
    root = storage.meeting_root(uid)
    retained = {}
    if meeting is not None and not meeting["audio_deleted_at"]:
        for row in _rows(
            connection,
            "SELECT local_path, sha256 FROM recordings WHERE meeting_id=?",
            meeting["id"],
        ):
            path = Path(row["local_path"]).resolve()
            if not path.is_relative_to(root.resolve()):
                raise PackageError("A recording is outside the managed meeting folder")
            retained.setdefault(row["sha256"], set()).add(path)

    paths = {}
    for recording in manifest.recordings:
        digest, size = recording.sha256, recording.size_bytes
        if digest in paths:
            continue
        targets = set(retained.get(digest, ()))
        if not targets and not duplicate:
            storage.ensure_meeting(uid)
            suffix = Path(recording.original_filename or "").suffix.lower()
            if recording.role == "normalized" or suffix not in ALLOWED_MEDIA_EXTENSIONS:
                suffix = ".wav"
            folder = "audio" if recording.role == "normalized" else "original"
            targets.add(root / folder / _received_filename(suffix))
        missing = []
        for path in sorted(targets):
            if path.is_file():
                with path.open("rb") as stream:
                    if _transfer(stream, None, storage.max_upload_bytes) == (size, digest):
                        continue
            missing.append(path)
        with archive.open(f"media/{digest}") as source:
            if missing:
                stage = storage.ensure_meeting(uid) / "temp" / _received_filename(".partial")
                try:
                    with stage.open("wb") as target:
                        observed = _transfer(source, target, size)
                    if observed != (size, digest):
                        raise PackageError("Media integrity check failed")
                    for target in missing[:-1]:
                        # Each final replacement is atomic even for legacy rows with the same SHA.
                        next_stage = target.parent / _received_filename(".partial")
                        shutil.copyfile(stage, next_stage)
                        next_stage.replace(target)
                    stage.replace(missing[-1])
                finally:
                    stage.unlink(missing_ok=True)
            elif _transfer(source, None, size) != (size, digest):
                raise PackageError("Media integrity check failed")
        paths[digest] = min(targets) if targets else None
    return paths


def _parent_state(connection, storage, manifest, meeting):
    parent = manifest.parent_revision
    if parent is None:
        if meeting is not None:
            raise RevisionConflict("Meeting already exists with another root revision")
        return {}, set()
    if not connection.execute(
        "SELECT 1 FROM (SELECT meeting_id,revision FROM meeting_package_receipts "
        "UNION ALL SELECT meeting_id,revision FROM meeting_package_covered) r "
        "JOIN meetings m ON m.id=r.meeting_id "
        "WHERE r.revision=? AND m.uuid=?",
        (parent, manifest.meeting.uuid),
    ).fetchone():
        raise MissingParent("Waiting for the preceding revision")
    head = _head(connection, meeting["id"])
    if head["revision"] != parent:
        raise RevisionConflict("Incoming and local revisions diverged")
    bindings = {}
    current = _snapshot(connection, storage, manifest.meeting.uuid, bindings=bindings)
    if _content_hash(current) != head["content"]:
        raise RevisionConflict("Local meeting has unpublished edits")
    before = _objects(current)
    unchanged = {key for key, item in _objects(manifest).items() if before.get(key) == item}
    return bindings, unchanged


def _objects(manifest):
    result = {(None, "recording", item.ref): item for item in manifest.recordings}
    for version in manifest.versions:
        result[None, "version", version.ref] = (
            version.model_dump(exclude={"blocks", "speakers", "turns", "notes"}),
            version.ref == manifest.active_version_ref,
        )
        for kind, items in (
            ("block", version.blocks),
            ("speaker", version.speakers),
            ("turn", version.turns),
            ("note", version.notes),
        ):
            result.update({(version.ref, kind, item.ref): item for item in items})
    return result


def import_meeting(database: Database, storage: MeetingStorage, package: Path) -> ImportResult:
    """Receive a revision atomically; a duplicate also checks surviving local media."""
    return _receive_revision(database, storage, package)


def restore_current_meeting(source_db, source_storage, target_db, target_storage, uid):
    """Bootstrap an absent meeting from the current revision of an explicit local authority."""
    if source_db.path.resolve() == target_db.path.resolve():
        raise PackageError("Select two distinct libraries")
    uid = str(UUID(uid))
    spool = source_storage.paths.root / "meeting-exchange" / "outbox"
    package = export_meeting(source_db, source_storage, uid, spool)
    with source_db.transaction(immediate=True) as connection:
        _allow_export(connection, uid)
        meeting = connection.execute("SELECT id FROM meetings WHERE uuid=?", (uid,)).fetchone()
        if meeting is None:
            raise PackageError("The source meeting is unavailable")
        head = _head(connection, meeting["id"])
        snapshot = _snapshot(connection, source_storage, uid)
        if head["revision"] != package.stem or _content_hash(snapshot) != head["content"]:
            raise PackageError("Source changed during recovery; retry from the current library")
        known = connection.execute(
            "SELECT revision FROM meeting_package_receipts WHERE meeting_id=? UNION "
            "SELECT revision FROM meeting_package_covered WHERE meeting_id=?",
            (meeting["id"], meeting["id"]),
        )
        covered = {row[0] for row in known} - {package.stem}
        return _receive_revision(target_db, target_storage, package, checkpoint=(uid, covered))


def _confirm(connection, meeting_id):
    connection.execute(
        "INSERT INTO meeting_package_confirmations VALUES (?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(meeting_id) DO UPDATE SET confirmed_at=excluded.confirmed_at",
        (meeting_id,),
    )


def _receive_revision(database, storage, package, checkpoint=None, *, group_id=None):
    uid = None
    try:
        with database.transaction(immediate=True) as connection:
            _pilot_tables(connection)
            with ZipFile(package) as archive:
                manifest, revision, media = _read_manifest(archive, package, storage)
                if manifest.group_id != group_id:
                    raise RevisionConflict("Package belongs to a different group")
                uid = manifest.meeting.uuid
                scope = connection.execute(
                    "SELECT group_id FROM meeting_sync_scope WHERE uuid=?", (uid,)
                ).fetchone()
                if scope and scope[0] != group_id:
                    raise RevisionConflict("Meeting belongs to a different group")
                if scope and not connection.execute(
                    "SELECT 1 FROM meetings WHERE uuid=?", (uid,)
                ).fetchone():
                    # A local deletion must survive reconnection and application restarts.
                    return ImportResult("duplicate", 0, revision)
                if group_id and not scope:
                    if connection.execute("SELECT 1 FROM meetings WHERE uuid=?", (uid,)).fetchone():
                        raise RevisionConflict("Meeting is private")
                    connection.execute(
                        "INSERT INTO meeting_sync_scope VALUES (?, ?)", (uid, group_id)
                    )
                if manifest.recordings and _audio_held(connection, uid):
                    raise PackageError("Historical audio hold: media reception suspended")
                _collect_interrupted(connection, storage, uid)
                meeting = connection.execute(
                    "SELECT * FROM meetings WHERE uuid=?", (uid,)
                ).fetchone()
                if checkpoint is not None and (uid != checkpoint[0] or meeting is not None):
                    raise RevisionConflict("Recovery requires a destination without this meeting")
                if (
                    meeting
                    and connection.execute(
                        "SELECT 1 FROM meeting_package_covered WHERE meeting_id=? AND revision=?",
                        (meeting["id"], revision),
                    ).fetchone()
                ):
                    for digest, size in media.items():
                        with archive.open(f"media/{digest}") as stream:
                            if _transfer(stream, None, size) != (size, digest):
                                raise PackageError("Media integrity check failed")
                    return ImportResult("duplicate", meeting["id"], revision)
                receipt = connection.execute(
                    "SELECT meeting_id FROM meeting_package_receipts WHERE revision=?", (revision,)
                ).fetchone()
                if receipt is not None:
                    _receive_media(connection, archive, manifest, storage, meeting, True)
                    return ImportResult("duplicate", receipt["meeting_id"], revision)
                bindings, unchanged = (
                    _parent_state(connection, storage, manifest, meeting)
                    if checkpoint is None
                    else ({}, set())
                )
                paths = _receive_media(connection, archive, manifest, storage, meeting, False)
                meeting_id = _import_rows(
                    connection,
                    manifest,
                    paths,
                    meeting["id"] if meeting else None,
                    bindings,
                    unchanged,
                )
                content = _content_hash(manifest)
                if meeting and _content_hash(_snapshot(connection, storage, uid)) != content:
                    raise PackageError("Incoming revision could not be represented without loss")
                _remember(connection, meeting_id, revision, manifest.parent_revision, content)
                _confirm(connection, meeting_id)
                if checkpoint is not None:
                    connection.executemany(
                        "INSERT INTO meeting_package_covered(revision,meeting_id) VALUES (?,?)",
                        ((ancestor, meeting_id) for ancestor in checkpoint[1]),
                    )
            # Preserve the ancestry for subsequent offline deliveries from this library.
            deliver_package(package, storage.paths.root / "meeting-exchange" / "outbox")
        return ImportResult("updated" if meeting else "imported", meeting_id, revision)
    except (
        OSError,
        BadZipFile,
        ValidationError,
        sqlite3.Error,
        EOFError,
        RuntimeError,
        zlib.error,
    ) as exc:
        raise PackageError(f"Could not receive package: {exc}") from exc
    finally:
        # A second writer may already have committed. Consult current references under lock
        # before removing any leftovers, including after an ambiguous commit outcome.
        if uid is not None:
            with database.transaction(immediate=True) as connection:
                _pilot_tables(connection)
                _collect_interrupted(connection, storage, uid)
