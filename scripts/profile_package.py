"""Local v1 (single) and v2 (paired) voice-profile package pilot for isolated libraries.

Only the library that registered a voice publishes it, and only after an explicit,
consented share. Each revision is a complete snapshot: a canonical WAV travels and
every receiver computes its own voiceprints. Older revisions are withdrawn from the
outbox and the exchange as soon as a newer one exists, so a revocation leaves no
audio behind.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import wave
import zlib
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field, model_validator
from scripts.meeting_package import PackageError, _transfer, _unique_json, deliver_package

from local_meeting_ai.application.voice_recognition_config import voice_recognition_model
from local_meeting_ai.config import AppSettings
from local_meeting_ai.domain.voice_samples import paired_path, sample_boundary
from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.database.repositories import _profile_name_key, utc_now
from local_meeting_ai.infrastructure.storage import MeetingStorage
from local_meeting_ai.infrastructure.voiceprint_cache import voiceprint_cache_path
from local_meeting_ai.paths import AppPaths

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
RATE = 16000
HEADER = 44
MAX_MANIFEST = 64 * 1024
MAX_SAMPLE_MS = 10 * 60 * 1000
MAX_SAMPLE_BYTES = HEADER + MAX_SAMPLE_MS * RATE * 2 // 1000
MAX_SEQUENCE = 2**63 - 1  # SQLite INTEGER range.
DECISIONS = ("replace-local", "keep-both", "discard")
STAGE_PREFIX = "profile-import-"
CANONICAL_PREFIX = "profile-canonical-"
BUILD_PREFIX = "profile-build-"
UNREADABLE = (BadZipFile, EOFError, RuntimeError, zlib.error)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Profile(Record):
    uuid: str


class Consent(Record):
    confirmed_at: Annotated[str, Field(min_length=1, max_length=64)]


class Sample(Record):
    sha256: Digest
    size: Annotated[int, Field(ge=HEADER + 2, le=MAX_SAMPLE_BYTES)]
    duration_ms: Annotated[int, Field(ge=1, le=MAX_SAMPLE_MS)]
    sample_rate: Literal[16000]
    channels: Literal[1]
    split_ms: Annotated[int, Field(ge=1500, le=300000)] | None = None


class ProfileManifest(Record):
    format_version: Literal[1, 2]
    kind: Literal["voice-profile"]
    profile: Profile
    origin: str
    sequence: Annotated[int, Field(ge=1, le=MAX_SEQUENCE)]
    parent_revision: Digest | None = None
    state: Literal["active", "revoked"]
    name: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    consent: Consent | None = None
    sample: Sample | None = None
    recognizer_hint: Annotated[str, Field(max_length=64)] | None = None

    @model_validator(mode="after")
    def _coherent(self):
        split = self.sample.split_ms if self.sample else None
        if (self.format_version == 2) != (split is not None):
            raise ValueError("Only a paired voice uses format 2")
        if split is not None and not 1500 <= self.sample.duration_ms - split <= 300000:
            raise ValueError("Invalid second sample duration")
        for value in (self.profile.uuid, self.origin):
            if str(UUID(value)) != value:
                raise ValueError("UUIDs must use their canonical form")
        if (self.sequence == 1) != (self.parent_revision is None):
            raise ValueError("Only the first revision lacks a parent")
        if self.state == "active":
            if self.name is None or self.consent is None or self.sample is None:
                raise ValueError("An active profile needs name, consent and sample")
            if self.name != self.name.strip():
                raise ValueError("Profile names are stored trimmed")
        elif self.name is not None or self.consent is not None or self.sample is not None:
            raise ValueError("A revocation carries no personal data")
        return self


@dataclass
class ProfileImport:
    status: str
    uuid: str
    warning: str | None = None


def _tables(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_origin (
            id INTEGER PRIMARY KEY CHECK (id = 1), uuid TEXT NOT NULL
        )
        """)
    # No foreign keys: a share must outlive its profile to publish the revocation.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_shares (
            uuid TEXT PRIMARY KEY,
            profile_id INTEGER NOT NULL,
            consent_at TEXT NOT NULL,
            withdrawn INTEGER NOT NULL DEFAULT 0,
            final INTEGER NOT NULL DEFAULT 0,
            sequence INTEGER NOT NULL DEFAULT 0,
            revision TEXT,
            manifest TEXT
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_published (
            revision TEXT PRIMARY KEY, uuid TEXT NOT NULL
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_received (
            uuid TEXT PRIMARY KEY,
            origin TEXT NOT NULL,
            profile_id INTEGER,
            state TEXT NOT NULL CHECK (state IN ('active', 'revoked', 'excluded')),
            sequence INTEGER NOT NULL,
            revision TEXT NOT NULL,
            name TEXT,
            sample_sha256 TEXT
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_receipts (
            revision TEXT PRIMARY KEY, uuid TEXT NOT NULL
        )
        """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_pending (
            uuid TEXT PRIMARY KEY,
            revision TEXT NOT NULL,
            name TEXT NOT NULL,
            decision TEXT CHECK (decision IN ('replace-local', 'keep-both', 'discard')),
            sequence INTEGER
        )
        """)
    if "sequence" not in {
        row[1] for row in connection.execute("PRAGMA table_info(profile_package_pending)")
    }:
        connection.execute("ALTER TABLE profile_package_pending ADD COLUMN sequence INTEGER")
    # Sample files whose removal was committed but has not succeeded yet.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS profile_package_cleanup (path TEXT PRIMARY KEY)
        """)


def _table_exists(connection, name):
    return (
        connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
        is not None
    )


def _origin(connection):
    row = connection.execute("SELECT uuid FROM profile_package_origin").fetchone()
    if row:
        return row[0]
    value = str(uuid4())
    connection.execute("INSERT INTO profile_package_origin(id, uuid) VALUES (1, ?)", (value,))
    return value


def _spool(storage):
    return storage.paths.root / "profile-exchange" / "outbox"


def _profiles_dir(storage):
    return storage.paths.root / "speaker_profiles"


def _profiles_root(storage):
    return _profiles_dir(storage).resolve()


def _wav_shape(audio):
    shape = (audio.getnchannels(), audio.getsampwidth(), audio.getframerate())
    if shape != (1, 2, RATE) or audio.getcomptype() != "NONE" or audio.getnframes() <= 0:
        raise PackageError("The voice sample must be 16 kHz mono 16-bit PCM")
    duration = audio.getnframes() * 1000 // RATE
    if not 1 <= duration <= MAX_SAMPLE_MS:
        raise PackageError("The voice sample duration is outside the pilot limits")
    return duration


def _canonical_facts(path):
    """Size, SHA-256 and duration of a WAV holding only its fmt and data chunks."""
    with path.open("rb") as stream:
        header = stream.read(HEADER)
        stream.seek(0)
        size, digest = _transfer(stream, None, MAX_SAMPLE_BYTES)
    try:
        with wave.open(str(path), "rb") as audio:
            duration = _wav_shape(audio)
            frames = audio.getnframes()
    except (wave.Error, EOFError) as exc:
        raise PackageError("The voice sample is not a valid WAV file") from exc
    expected = b"RIFF" + (size - 8).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
    if (
        header[:20] != expected
        or header[36:40] != b"data"
        or int.from_bytes(header[40:44], "little") != frames * 2
        or size != HEADER + frames * 2
    ):
        raise PackageError("The voice sample carries chunks other than fmt and data")
    return size, digest, duration


def _canonical_copy(source, folder):
    """Rewrite a stored sample so only audio leaves this library, never file metadata."""
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=folder, prefix=CANONICAL_PREFIX, suffix=".partial", delete=False
    ) as stream:
        copy = Path(stream.name)
    try:
        if source.stat().st_size > MAX_SAMPLE_BYTES * 2:
            raise PackageError("The voice sample exceeds the pilot size limit")
        try:
            with wave.open(str(source), "rb") as audio:
                _wav_shape(audio)
                frames = audio.readframes(audio.getnframes())
        except (wave.Error, EOFError) as exc:
            raise PackageError("The voice sample is not a valid WAV file") from exc
        with wave.open(str(copy), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(RATE)
            output.writeframes(frames)
        return copy, _canonical_facts(copy)
    except Exception:
        copy.unlink(missing_ok=True)
        raise


def _recognizer(connection):
    preferences = {}
    for key, value in connection.execute("SELECT key, value_json FROM settings"):
        try:
            preferences[key] = json.loads(value)
        except ValueError:
            continue
    return voice_recognition_model(preferences)


def _body(manifest: ProfileManifest):
    return manifest.model_dump(exclude={"sequence", "parent_revision"}, exclude_none=True)


def _payload(manifest: ProfileManifest):
    payload = manifest.model_dump_json(exclude_none=True).encode()
    if len(payload) > MAX_MANIFEST:
        raise PackageError("Manifest exceeds the pilot size limit")
    return payload


def _manifest(text):
    try:
        return ProfileManifest.model_validate(json.loads(text, object_pairs_hook=_unique_json))
    except (ValueError, RecursionError) as exc:
        raise PackageError("Invalid or unsupported profile manifest") from exc


def _read_package(archive, package):
    members = archive.infolist()
    names = {entry.filename for entry in members}
    if len(members) > 2 or len(names) != len(members) or "manifest.json" not in names:
        raise PackageError("Invalid profile package inventory")
    if archive.getinfo("manifest.json").file_size > MAX_MANIFEST:
        raise PackageError("Manifest exceeds the pilot size limit")
    payload = archive.read("manifest.json")
    revision = sha256(payload).hexdigest()
    if package.name != f"{revision}.zip":
        raise PackageError("Manifest SHA-256 differs from the package name")
    manifest = _manifest(payload)
    expected = {"manifest.json"}
    if manifest.sample:
        entry = f"media/{manifest.sample.sha256}"
        expected.add(entry)
        if entry in names and archive.getinfo(entry).file_size != manifest.sample.size:
            raise PackageError("Media entries differ from the manifest")
    if names != expected:
        raise PackageError("Media entries differ from the manifest")
    return manifest, revision


def verified_profile_package(package):
    try:
        with ZipFile(package) as archive:
            manifest, _ = _read_package(archive, package)
            if manifest.sample:
                with archive.open(f"media/{manifest.sample.sha256}") as source:
                    facts = _transfer(source, None, manifest.sample.size)
                if facts != (manifest.sample.size, manifest.sample.sha256):
                    return False
    except (*UNREADABLE, PackageError, OSError):
        return False
    return True


def package_state(package):
    """Peek at a package's declared state so revocations can be applied first."""
    try:
        with ZipFile(package) as archive:
            manifest, _ = _read_package(archive, package)
            return manifest.state
    except (*UNREADABLE, PackageError, OSError):
        return None


def share_profile(database: Database, profile_id: int, *, consent_confirmed: bool) -> str:
    """Mark a locally registered voice as shareable once consent has been confirmed."""
    if not consent_confirmed:
        raise PackageError("Sharing a voice requires confirmed consent")
    with database.transaction(immediate=True) as connection:
        _tables(connection)
        profile = connection.execute(
            "SELECT id, sample_path FROM speaker_profiles WHERE id=?", (profile_id,)
        ).fetchone()
        if profile is None or not profile["sample_path"]:
            raise PackageError("Saved voice not found or without a sample")
        if connection.execute(
            "SELECT 1 FROM profile_package_received WHERE profile_id=?", (profile_id,)
        ).fetchone():
            raise PackageError("Only the library that registered a voice can share it")
        current = connection.execute(
            "SELECT uuid FROM profile_package_shares WHERE profile_id=? AND withdrawn=0 "
            "AND final=0",
            (profile_id,),
        ).fetchone()
        if current:
            return current[0]
        value = str(uuid4())
        connection.execute(
            "INSERT INTO profile_package_shares(uuid, profile_id, consent_at) VALUES (?,?,?)",
            (value, profile_id, utc_now()),
        )
        return value


def withdraw_profile(database: Database, profile_id: int) -> list[str]:
    """Publish a revocation on the next cycle for every open share of this voice."""
    with database.transaction(immediate=True) as connection:
        _tables(connection)
        rows = connection.execute(
            "SELECT uuid FROM profile_package_shares WHERE profile_id=? AND withdrawn=0 "
            "AND final=0",
            (profile_id,),
        ).fetchall()
        connection.execute(
            "UPDATE profile_package_shares SET withdrawn=1 WHERE profile_id=? AND final=0",
            (profile_id,),
        )
    return [row[0] for row in rows]


def _build(package, payload, manifest, sample_path):
    with NamedTemporaryFile(
        dir=package.parent, prefix=BUILD_PREFIX, suffix=".partial", delete=False
    ) as stream:
        pending = Path(stream.name)
    try:
        with ZipFile(pending, "w", ZIP_STORED) as archive:
            archive.writestr("manifest.json", payload)
            if manifest.sample:
                entry = f"media/{manifest.sample.sha256}"
                with sample_path.open("rb") as source, archive.open(entry, "w") as target:
                    facts = _transfer(source, target, manifest.sample.size)
                if facts != (manifest.sample.size, manifest.sample.sha256):
                    raise PackageError("The voice sample changed while it was packaged")
        pending.replace(package)
    finally:
        pending.unlink(missing_ok=True)


def _export_share(connection, storage, share, origin, prepared):
    """Return (manifest, exact payload, revision); ``prepared`` is (source, facts) or None."""
    head = _manifest(share["manifest"]) if share["manifest"] else None
    if share["final"]:
        if head is None:
            return None, None, None  # Closed before anything was prepared.
        return head, share["manifest"].encode(), share["revision"]
    profile = connection.execute(
        "SELECT name, sample_path FROM speaker_profiles WHERE id=?", (share["profile_id"],)
    ).fetchone()
    if share["withdrawn"] or profile is None:
        if head is None:
            # Nothing was prepared yet: close the share without publishing anything.
            connection.execute(
                "UPDATE profile_package_shares SET final=1 WHERE uuid=?", (share["uuid"],)
            )
            return None, None, None
        body = {"state": "revoked"}
    else:
        _shared_sample(storage, profile)
        if prepared is None or prepared[0] != profile["sample_path"]:
            raise PackageError("The shared voice sample changed while it was prepared")
        size, digest, duration = prepared[1]
        body = {
            "state": "active",
            "name": profile["name"],
            "consent": Consent(confirmed_at=share["consent_at"]),
            "sample": Sample(
                sha256=digest, size=size, duration_ms=duration, sample_rate=RATE, channels=1,
                split_ms=sample_boundary(Path(profile["sample_path"])),
            ),
            "recognizer_hint": _recognizer(connection),
        }
    candidate = ProfileManifest(
        format_version=2 if body.get("sample") and body["sample"].split_ms else 1,
        kind="voice-profile",
        profile=Profile(uuid=share["uuid"]),
        origin=origin,
        sequence=share["sequence"] + 1,
        parent_revision=share["revision"],
        **body,
    )
    if head is not None and _body(head) == _body(candidate):
        return head, share["manifest"].encode(), share["revision"]
    payload = _payload(candidate)
    revision = sha256(payload).hexdigest()
    connection.execute(
        "UPDATE profile_package_shares SET sequence=?, revision=?, manifest=?, final=? "
        "WHERE uuid=?",
        (
            candidate.sequence,
            revision,
            payload.decode(),
            int(candidate.state == "revoked"),
            share["uuid"],
        ),
    )
    connection.execute(
        "INSERT OR IGNORE INTO profile_package_published(revision, uuid) VALUES (?,?)",
        (revision, share["uuid"]),
    )
    return candidate, payload, revision


def _shared_sample(storage, profile):
    if not profile["sample_path"]:
        raise PackageError("The shared voice lost its sample")
    source = Path(profile["sample_path"])
    if not source.resolve().is_relative_to(_profiles_root(storage)) or not source.is_file():
        raise PackageError("The shared voice sample is missing")
    return source


def _superseded(connection):
    heads = {
        row[0]
        for row in connection.execute(
            "SELECT revision FROM profile_package_shares WHERE revision IS NOT NULL"
        )
    }
    published = {
        row[0] for row in connection.execute("SELECT revision FROM profile_package_published")
    }
    return heads, published - heads


def export_profiles(database: Database, storage: MeetingStorage):
    """Prepare the current package of every share.

    Unchanged shares write nothing to SQLite. Runs whether or not the exchange is online.
    """
    spool = _spool(storage)
    heads, errors = {}, {}
    with database.read() as connection:
        if not _table_exists(connection, "profile_package_shares"):
            return heads, errors
        uuids = [row[0] for row in connection.execute("SELECT uuid FROM profile_package_shares")]
    for value in uuids:
        copy = None
        try:
            # Copy and package the sample without holding SQLite's write lock.
            prepared = None
            with database.read() as connection:
                share = connection.execute(
                    "SELECT * FROM profile_package_shares WHERE uuid=?", (value,)
                ).fetchone()
                profile = connection.execute(
                    "SELECT name, sample_path FROM speaker_profiles WHERE id=?",
                    (share["profile_id"],),
                ).fetchone()
            if profile is not None and not (share["final"] or share["withdrawn"]):
                copy, facts = _canonical_copy(_shared_sample(storage, profile), spool)
                prepared = (profile["sample_path"], facts)
            with database.transaction(immediate=True) as connection:
                _tables(connection)
                share = connection.execute(
                    "SELECT * FROM profile_package_shares WHERE uuid=?", (value,)
                ).fetchone()
                manifest, payload, revision = _export_share(
                    connection, storage, share, _origin(connection), prepared
                )
            if manifest is None:
                continue
            package = spool / f"{revision}.zip"
            if not (package.is_file() and verified_profile_package(package)):
                spool.mkdir(parents=True, exist_ok=True)
                _build(package, payload, manifest, copy)
                if not verified_profile_package(package):
                    raise PackageError("Cannot rebuild the profile package")
            heads[value] = package
        except (PackageError, ValueError, OSError, sqlite3.Error) as exc:
            errors[value] = str(exc)
        finally:
            if copy is not None:
                # The outbox sweep immediately retries and reports locked copies.
                with suppress(OSError):
                    copy.unlink(missing_ok=True)
    return heads, errors


def sweep_profile_outbox(database: Database, storage: MeetingStorage):
    """Retry local cleanup independently of rebuilding the shared voices, even offline."""
    spool = _spool(storage)
    errors = {}
    if not spool.is_dir():
        return errors
    for leftover in spool.glob("*.partial"):
        try:
            leftover.unlink(missing_ok=True)
        except OSError as exc:
            errors[f"outbox:{leftover.name}"] = str(exc)
    with database.read() as connection:
        if not _table_exists(connection, "profile_package_shares"):
            return errors
        _, superseded = _superseded(connection)
    for revision in sorted(superseded):
        try:
            (spool / f"{revision}.zip").unlink(missing_ok=True)
        except OSError as exc:
            errors[f"outbox:{revision}"] = str(exc)
    return errors


def publish_profiles(database: Database, storage: MeetingStorage, exchange: Path, delivered=None):
    """Deliver current heads and withdraw every superseded revision of this origin.

    Returns deliveries, whether a head needs rebuilding, and pending withdrawals.
    """
    delivered = {} if delivered is None else delivered
    spool, target_dir = _spool(storage), exchange / "profiles"
    with database.read() as connection:
        if not _table_exists(connection, "profile_package_shares"):
            return 0, False, {}
        heads, superseded = _superseded(connection)
    errors = {}
    for revision in sorted(superseded):
        try:
            (target_dir / f"{revision}.zip").unlink(missing_ok=True)
        except OSError as exc:
            errors[f"exchange:{revision}"] = str(exc)
        delivered.pop(f"{revision}.zip", None)
    count, rebuild = 0, False
    for revision in sorted(heads):
        source = spool / f"{revision}.zip"
        target = target_dir / source.name
        if target.is_file():
            stat = target.stat()
            stamp = (stat.st_size, stat.st_mtime_ns)
            if delivered.get(source.name) == stamp or verified_profile_package(target):
                delivered[source.name] = stamp
                continue
        if not (source.is_file() and verified_profile_package(source)):
            source.unlink(missing_ok=True)
            rebuild = True  # Lost or damaged in both places: export it again.
            continue
        # Never recreate a disconnected exchange: only its own subfolder may be created.
        target_dir.mkdir(exist_ok=True)
        deliver_package(source, target_dir, create=False, refresh=True)
        stat = target.stat()
        delivered[source.name] = (stat.st_size, stat.st_mtime_ns)
        count += 1
    return count, rebuild, errors


def _stage_sample(archive, manifest, storage):
    root = _profiles_dir(storage)
    root.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=root, prefix=STAGE_PREFIX, suffix=".partial", delete=False
    ) as stream:
        staged = Path(stream.name)
        try:
            with archive.open(f"media/{manifest.sample.sha256}") as source:
                facts = _transfer(source, stream, manifest.sample.size)
        except Exception:
            stream.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        if facts != (manifest.sample.size, manifest.sample.sha256):
            raise PackageError("Voice sample SHA-256 differs from the manifest")
        if _canonical_facts(staged) != (facts[0], facts[1], manifest.sample.duration_ms):
            raise PackageError("Voice sample format differs from the manifest")
    except Exception:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _sample_files(path):
    return [Path(path), voiceprint_cache_path(Path(path))] if path else []


def _drop_profile(connection, profile_id):
    """Remove a voice keeping historical labels, as the app's default deletion does."""
    row = connection.execute(
        "SELECT sample_path FROM speaker_profiles WHERE id=?", (profile_id,)
    ).fetchone()
    connection.execute(
        "UPDATE speakers SET profile_id=NULL, identity_manual=1 WHERE profile_id=?",
        (profile_id,),
    )
    connection.execute("DELETE FROM speaker_profiles WHERE id=?", (profile_id,))
    return _sample_files(row["sample_path"]) if row else []


def _set_received(connection, manifest, revision, state, profile_id, name, digest):
    connection.execute(
        """
        INSERT INTO profile_package_received
            (uuid, origin, profile_id, state, sequence, revision, name, sample_sha256)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(uuid) DO UPDATE SET profile_id=excluded.profile_id, state=excluded.state,
            sequence=excluded.sequence, revision=excluded.revision, name=excluded.name,
            sample_sha256=excluded.sample_sha256
        """,
        (
            manifest.profile.uuid,
            manifest.origin,
            profile_id,
            state,
            manifest.sequence,
            revision,
            name,
            digest,
        ),
    )
    connection.execute(
        "INSERT OR IGNORE INTO profile_package_receipts(revision, uuid) VALUES (?,?)",
        (revision, manifest.profile.uuid),
    )
    connection.execute("DELETE FROM profile_package_pending WHERE uuid=?", (manifest.profile.uuid,))


def _apply(connection, storage, manifest, revision, row, stage):
    """Apply a verified snapshot inside the caller's transaction.

    Returns the status, the files to remove after commit and the final sample path if a
    new file was moved into place. The move is the last step, after every SQLite write.
    """
    uid = manifest.profile.uuid
    if manifest.state == "revoked":
        removed = []
        if row and row["profile_id"] is not None:
            removed = _drop_profile(connection, row["profile_id"])
        _set_received(connection, manifest, revision, "revoked", None, None, None)
        return "revoked", removed, None
    if row and row["state"] == "revoked":
        return "conflict", [], None
    profile = None
    if row and row["profile_id"] is not None:
        profile = connection.execute(
            "SELECT id, name, sample_path FROM speaker_profiles WHERE id=?", (row["profile_id"],)
        ).fetchone()
    if row and (row["state"] == "excluded" or profile is None):
        _set_received(connection, manifest, revision, "excluded", None, None, None)
        return "excluded", [], None
    if profile is not None and profile["name"] != row["name"]:
        return "conflict", [], None
    key = _profile_name_key(manifest.name)
    collisions = [
        other
        for other in connection.execute("SELECT id, name, sample_path FROM speaker_profiles")
        if _profile_name_key(other["name"]) == key
        and (profile is None or other["id"] != profile["id"])
    ]
    pending = connection.execute(
        "SELECT revision, name, decision, sequence FROM profile_package_pending WHERE uuid=?",
        (uid,),
    ).fetchone()
    # A decision covers only the exact revision the operator saw.
    decision = pending["decision"] if pending and pending["revision"] == revision else None
    if collisions and decision is None:
        if pending is None or tuple(pending) != (revision, manifest.name, None, manifest.sequence):
            connection.execute(
                "INSERT INTO profile_package_pending(uuid, revision, name, sequence) "
                "VALUES (?,?,?,?) ON CONFLICT(uuid) DO UPDATE SET revision=excluded.revision, "
                "name=excluded.name, sequence=excluded.sequence, decision=NULL",
                (uid, revision, manifest.name, manifest.sequence),
            )
        return "held", [], None
    removed = []
    # An explicit rejection stands even if the local homonym is gone meanwhile.
    if decision == "discard":
        if profile is not None:
            removed = _drop_profile(connection, profile["id"])
        _set_received(connection, manifest, revision, "excluded", None, None, None)
        return "excluded", removed, None
    replaced = None
    if decision == "replace-local" and collisions:
        received_ids = {
            r[0]
            for r in connection.execute(
                "SELECT profile_id FROM profile_package_received WHERE profile_id IS NOT NULL"
            )
        }
        if len(collisions) != 1 or collisions[0]["id"] in received_ids:
            raise PackageError("replace-local needs exactly one locally registered homonym")
        replaced = collisions[0]
    digest = manifest.sample.sha256
    final = _profiles_dir(storage) / f"received-{uid}-{digest[:16]}.wav"
    if manifest.sample.split_ms is not None:
        final = paired_path(final, manifest.sample.split_ms)
    # A rename keeps the stored file, so its voiceprint cache stays valid.
    move = not (profile is not None and row["sample_sha256"] == digest and final.is_file())
    staged = stage() if move else None
    try:
        now = utc_now()
        if profile is None:
            cursor = connection.execute(
                "INSERT INTO speaker_profiles(name, sample_path, created_at, updated_at) "
                "VALUES (?,?,?,?)",
                (manifest.name, str(final), now, now),
            )
            profile_id, status = cursor.lastrowid, "imported"
        else:
            profile_id, status = profile["id"], "updated"
            if Path(profile["sample_path"] or "") != final:
                removed += _sample_files(profile["sample_path"])
            connection.execute(
                "UPDATE speaker_profiles SET name=?, sample_path=?, updated_at=? WHERE id=?",
                (manifest.name, str(final), now, profile_id),
            )
        if replaced is not None:
            connection.execute(
                "UPDATE speakers SET profile_id=? WHERE profile_id=?", (profile_id, replaced["id"])
            )
            connection.execute("DELETE FROM speaker_profiles WHERE id=?", (replaced["id"],))
            removed += _sample_files(replaced["sample_path"])
        _set_received(connection, manifest, revision, "active", profile_id, manifest.name, digest)
        _schedule(connection, storage, removed)
        if staged is not None:
            os.replace(staged, final)
    except Exception:
        if staged is not None:
            staged.unlink(missing_ok=True)
        raise
    return status, [], final if staged is not None else None


def _schedule(connection, storage, paths):
    """Record files to delete, relative to speaker_profiles so a moved library still works."""
    root = _profiles_root(storage)
    names = [Path(path).resolve() for path in paths]
    connection.executemany(
        "INSERT OR IGNORE INTO profile_package_cleanup(path) VALUES (?)",
        [(path.relative_to(root).as_posix(),) for path in names if path.is_relative_to(root)],
    )


class _NeedSample(Exception):
    """The snapshot must be stored: copy its sample outside the transaction and retry."""


def import_profile(database: Database, storage: MeetingStorage, package: Path) -> ProfileImport:
    """Verify and apply one received profile package in a single SQLite transaction.

    The sample is copied out of the package only when it is about to be stored, and never
    while SQLite's write lock is held, so held, conflicting, stale and duplicate deliveries
    cost a manifest read. Files removed by the import are deleted by :func:`sweep_received`.
    """
    final = staged = None

    def stage():
        if staged is None:
            raise _NeedSample
        return staged

    try:
        with ZipFile(package) as archive:
            manifest, revision = _read_package(archive, package)
            uid = manifest.profile.uuid
            for _ in range(2):
                try:
                    with database.transaction(immediate=True) as connection:
                        early = _precheck(connection, manifest, revision)
                        if early:
                            return ProfileImport(early, uid)
                        row = connection.execute(
                            "SELECT * FROM profile_package_received WHERE uuid=?", (uid,)
                        ).fetchone()
                        status, removed, final = _apply(
                            connection, storage, manifest, revision, row, stage
                        )
                        _schedule(connection, storage, removed)
                        warning = None
                        if status in {"imported", "updated"}:
                            local = _recognizer(connection)
                            if manifest.recognizer_hint and manifest.recognizer_hint != local:
                                warning = (
                                    f"Origin recognizer {manifest.recognizer_hint} "
                                    f"differs from local {local}"
                                )
                    break
                except _NeedSample:
                    staged = _stage_sample(archive, manifest, storage)
    except UNREADABLE as exc:
        if final is not None:
            final.unlink(missing_ok=True)
        raise PackageError("Unreadable profile package") from exc
    except Exception:
        # The commit failed after the sample reached its final, still unreferenced name.
        if final is not None:
            final.unlink(missing_ok=True)
        raise
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)  # Already moved into place unless unused.
    return ProfileImport(status, uid, warning)


def _precheck(connection, manifest, revision):
    """Return the status of a delivery that needs no change, or None."""
    _tables(connection)
    uid = manifest.profile.uuid
    if manifest.origin == _origin(connection):
        return "own"
    if connection.execute(
        "SELECT 1 FROM profile_package_receipts WHERE revision=?", (revision,)
    ).fetchone():
        return "duplicate"
    row = connection.execute(
        "SELECT origin, sequence FROM profile_package_received WHERE uuid=?", (uid,)
    ).fetchone()
    if row and row["origin"] != manifest.origin:
        return "conflict"
    if row and manifest.sequence <= row["sequence"]:
        return "stale"
    held = connection.execute(
        "SELECT revision, sequence FROM profile_package_pending WHERE uuid=?", (uid,)
    ).fetchone()
    # An older revision still in the folder must not replace the one the operator sees.
    if (
        held
        and held["sequence"] is not None
        and held["revision"] != revision
        and manifest.sequence <= held["sequence"]
    ):
        return "stale"
    return None


def sweep_received(database: Database, storage: MeetingStorage) -> list[str]:
    """Delete removed samples, interrupted imports and unreferenced received files.

    Never deletes a file a profile references, the sample of an active received voice that
    still exists here, or anything outside speaker_profiles. Returns the paths that could
    not be deleted yet; they are retried on the next call.
    """
    folder = _profiles_dir(storage)
    if not folder.is_dir():
        return []
    root = folder.resolve()
    with database.read() as connection:
        scheduled = (
            [row[0] for row in connection.execute("SELECT path FROM profile_package_cleanup")]
            if _table_exists(connection, "profile_package_cleanup")
            else []
        )
        keep = {
            Path(row[0]).resolve()
            for row in connection.execute(
                "SELECT sample_path FROM speaker_profiles WHERE sample_path IS NOT NULL"
            )
        }
        if _table_exists(connection, "profile_package_received"):
            keep.update(
                root / f"received-{uid}-{digest[:16]}.wav"
                # Only voices that still exist here; a local deletion frees its file.
                for uid, digest in connection.execute(
                    "SELECT r.uuid, r.sample_sha256 FROM profile_package_received r "
                    "JOIN speaker_profiles p ON p.id = r.profile_id "
                    "WHERE r.state='active' AND r.sample_sha256 IS NOT NULL"
                )
            )
    keep.update([voiceprint_cache_path(path) for path in keep])
    candidates = {(root / name).resolve(): name for name in scheduled}
    # Never the app's own temporary cache files (received-*.voiceprints.json.*.tmp).
    owned = ("received-*.wav", "received-*.wav.voiceprints.json", f"{STAGE_PREFIX}*.partial")
    for path in [found for pattern in owned for found in root.glob(pattern)]:
        candidates.setdefault(path.resolve(), None)
    failed, finished = [], []
    for path, name in sorted(candidates.items()):
        if path.is_relative_to(root) and path not in keep:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                failed.append(str(path))
                continue
        if name is not None:
            finished.append(name)
    if finished:
        with database.transaction(immediate=True) as connection:
            connection.executemany(
                "DELETE FROM profile_package_cleanup WHERE path=?", [(n,) for n in finished]
            )
    return failed


def resolve_homonym(database: Database, uid: str, decision: str, revision: str):
    """Record the operator's decision for the exact held revision shown by the status."""
    if decision not in DECISIONS:
        raise PackageError(f"Decision must be one of {', '.join(DECISIONS)}")
    with database.transaction(immediate=True) as connection:
        _tables(connection)
        pending = connection.execute(
            "SELECT revision FROM profile_package_pending WHERE uuid=?", (uid,)
        ).fetchone()
        if pending is None:
            raise PackageError("No received voice is waiting for a decision with that UUID")
        if revision != pending["revision"]:
            raise PackageError("The held revision changed: check the status again")
        connection.execute(
            "UPDATE profile_package_pending SET decision=? WHERE uuid=?", (decision, uid)
        )


def profile_status(database: Database) -> dict:
    with database.transaction(immediate=True) as connection:
        _tables(connection)
        origin = _origin(connection)

        def rows(query):
            return [dict(row) for row in connection.execute(query)]

        return {
            "origin": origin,
            "shares": rows(
                "SELECT uuid, profile_id, consent_at, withdrawn, final, sequence, revision "
                "FROM profile_package_shares ORDER BY consent_at"
            ),
            "received": rows(
                "SELECT uuid, origin, profile_id, state, sequence, name "
                "FROM profile_package_received ORDER BY uuid"
            ),
            "pending": rows("SELECT uuid, revision, name, decision FROM profile_package_pending"),
            "cleanup": rows("SELECT path FROM profile_package_cleanup ORDER BY path"),
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    share = commands.add_parser("share", help="share a locally registered voice")
    share.add_argument("--profile-id", type=int, required=True)
    share.add_argument("--confirm-consent", action="store_true")
    withdraw = commands.add_parser("withdraw", help="revoke a shared voice everywhere")
    withdraw.add_argument("--profile-id", type=int, required=True)
    resolve = commands.add_parser("resolve", help="decide on a received homonym")
    resolve.add_argument("--uuid", required=True)
    resolve.add_argument("--decision", choices=DECISIONS, required=True)
    resolve.add_argument("--revision", required=True, help="held revision shown by status")
    commands.add_parser("status", help="list shares, received voices and pending decisions")
    args = parser.parse_args(argv)
    settings = AppSettings(
        data_dir=args.library.resolve(), models_dir=args.library.resolve() / "models"
    )
    paths = AppPaths.from_settings(settings)
    if not paths.database.is_file():
        parser.error("Select an existing initialized library")
    database = Database(paths.database)
    try:
        if args.command == "share":
            if not args.confirm_consent:
                parser.error("--confirm-consent is required to share a voice")
            result = {"uuid": share_profile(database, args.profile_id, consent_confirmed=True)}
        elif args.command == "withdraw":
            result = {"withdrawn": withdraw_profile(database, args.profile_id)}
        elif args.command == "resolve":
            resolve_homonym(database, args.uuid, args.decision, args.revision)
            result = {"uuid": args.uuid, "decision": args.decision}
        else:
            result = profile_status(database)
    except PackageError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
