"""Single-PC transfer of an already processed meeting between isolated libraries."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import wave
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from scripts import meeting_package as package_api
from scripts import meeting_sync
from scripts.meeting_package import PackageError, export_meeting, import_meeting
from scripts.meeting_recovery import purge_archives, recovery_status
from scripts.meeting_sync import FolderSync

from local_meeting_ai.api.app import create_app
from local_meeting_ai.config import AppSettings
from local_meeting_ai.domain.entities import DiarizationSegment, SegmentDraft
from local_meeting_ai.domain.enums import MeetingStatus, SourceType
from local_meeting_ai.infrastructure.database.library import LibraryRepository

RATE = 16000


def client_for(root):
    settings = AppSettings(
        data_dir=root,
        models_dir=root / "models",
        testing=True,
        open_browser=False,
        log_level="WARNING",
    )
    return TestClient(create_app(settings))


def signal(seed):
    return b"".join(struct.pack("<h", seed + second) * RATE for second in range(3))


def add_recording(container, meeting, name, role, seed, original=None):
    directory = container.storage.ensure_meeting(meeting.uuid)
    path = directory / ("original" if role == "original" else "audio") / f"{name}.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(signal(seed))
    recording = container.recordings.create(
        meeting_id=meeting.id,
        local_path=str(path),
        original_filename=path.name,
        role=role,
        size_bytes=path.stat().st_size,
        media_type="audio/wav",
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    container.recordings.update_probe(
        recording.id,
        duration_ms=3000,
        sample_rate=RATE,
        channels=1,
        size_bytes=None,
        metadata={"source_recording_id": original.id} if original else {},
    )
    return recording


def seed_meeting(client, title, tag="Piloto"):
    c = client.app.state.container
    meeting = c.meetings.create(
        title=title,
        description="Fixture A/B",
        source_type=SourceType.IMPORTED,
        language="es",
    )
    original = add_recording(c, meeting, "original", "original", 50)
    library = LibraryRepository(c.database)
    library.set_tags(meeting.id, [library.save_tag(tag)["id"]])
    for n in (1, 2):
        recording = add_recording(c, meeting, f"v{n}", "normalized", n * 100, original)
        name = f"V{n}"
        version = c.transcriptions.create(
            meeting_id=meeting.id,
            title=name,
            engine="synthetic",
            model="fixture",
            language="es",
            settings={"local_only": "OMIT_SYNTHETIC_SETTING"},
        )
        segments = [
            SegmentDraft(
                i,
                i * 1000,
                (i + 1) * 1000,
                word,
                metadata={
                    "words": [{"word": word, "start": float(i), "end": float(i + 1)}],
                },
            )
            for i, word in enumerate(["inicio", "previo", "cierre"])
        ]
        c.transcriptions.complete(
            version.id,
            language="es",
            segments=segments,
            normalized_recording_id=recording.id,
        )
        c.transcriptions.assign_diarization(
            meeting_id=meeting.id,
            transcription_id=version.id,
            recording_id=recording.id,
            diarization=[DiarizationSegment(0, 2000, 0), DiarizationSegment(2000, 3000, 1)],
            minimum_overlap_ratio=0.15,
        )
        middle, last = c.transcriptions.segments(version.id)[1:]
        assert middle.speaker_id != last.speaker_id
        c.transcriptions.rename_speaker(last.speaker_id, f"Grupo {name}", version.id)
        c.transcriptions.set_segment_speaker(middle.id, last.speaker_id)
        c.transcriptions.update_segment(middle.id, f"acuerdo editado {name}")
        c.transcriptions.set_segment_speaker(last.id, None)
        c.transcriptions.complete_speaker_summary(last.speaker_id, f"Nota del grupo {name}")
        note = c.summaries.create(
            meeting_id=meeting.id,
            transcription_id=version.id,
            provider="local",
            model="fixture",
        )
        c.summaries.complete(note.id, f"Nota guardada {name}")
    c.meetings.set_status(meeting.id, MeetingStatus.READY)
    return meeting


def get_json(client, url):
    response = client.get(url)
    response.raise_for_status()
    return response.json()


def pcm(response):
    response.raise_for_status()
    with wave.open(io.BytesIO(response.content), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, RATE)
        return wav.readframes(wav.getnframes())


def row_counts(c):
    tables = (
        "meetings",
        "transcriptions",
        "recordings",
        "transcript_segments",
        "speaker_turns",
        "speakers",
        "summaries",
        "speaker_profiles",
        "jobs",
    )
    with c.database.read() as conn:
        return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}


def check_reopened_meeting(client, meeting_id, original_uuid, source_hashes):
    assert get_json(client, f"/api/meetings/{meeting_id}")["uuid"] == original_uuid
    c = client.app.state.container
    versions = get_json(client, f"/api/meetings/{meeting_id}/transcriptions")
    assert sorted((v["title"], v["is_active"]) for v in versions) == [("V1", False), ("V2", True)]
    notes = get_json(client, f"/api/meetings/{meeting_id}/summaries")
    assert len(notes) == 2
    assert [t["name"] for t in LibraryRepository(c.database).tags(meeting_id)] == ["PILOTO"]
    for version in versions:
        title = version["title"]
        number = int(title[1:])
        url = f"/api/transcriptions/{version['id']}"
        detail = get_json(client, url)
        first, corrected, cleared = detail["segments"]
        assert [(s["start_ms"], s["end_ms"]) for s in detail["segments"]] == [
            (0, 1000),
            (1000, 2000),
            (2000, 3000),
        ]
        assert corrected["text"] == f"acuerdo editado {title}"
        assert corrected["metadata"]["words"] == [{"word": "previo", "start": 1, "end": 2}]
        assert corrected["metadata"]["speaker_manual"] and cleared["metadata"]["speaker_manual"]
        assert cleared["speaker_id"] is None and first["speaker_id"] != corrected["speaker_id"]
        speaker = next(s for s in detail["speakers"] if s["id"] == corrected["speaker_id"])
        assert speaker["display_name"] == f"Grupo {title}" and speaker["identity_manual"]
        assert (
            speaker["profile_id"] is None
            and speaker["summary_markdown"] == f"Nota del grupo {title}"
        )
        assert [(t["start_ms"], t["end_ms"], t["speaker_id"]) for t in detail["speaker_turns"]] == [
            (0, 2000, first["speaker_id"]),
            (2000, 3000, corrected["speaker_id"]),
        ]
        assert [n["content_markdown"] for n in notes if n["transcription_id"] == version["id"]] == [
            f"Nota guardada {title}",
        ]
        t = detail["transcription"]
        assert t["diarization_recording_id"] == t["normalized_recording_id"]
        rid = t["normalized_recording_id"]
        media = client.get(f"/api/recordings/{rid}/media")
        assert Path(c.recordings.get(rid).local_path).resolve().is_relative_to(c.paths.meetings)
        assert hashlib.sha256(media.content).hexdigest() == source_hashes[title]
        expected = signal(number * 100)
        assert pcm(media) == pcm(client.get(url + "/audio")) == expected
        speaker_url = url + f"/speakers/{speaker['id']}"
        assert get_json(client, speaker_url + "/audio-ranges") == [
            {"start_ms": 1000, "end_ms": 2000}
        ]
        assert pcm(client.get(speaker_url + "/audio")) == expected[2 * RATE : 4 * RATE]
        assert client.get(speaker_url + "/text").text.splitlines()[2:] == [corrected["text"]]
    response = client.post(
        "/api/transcriptions/search", json={"query": "acuerdo", "meeting_id": meeting_id}
    )
    response.raise_for_status()
    assert [r["text"] for r in response.json()["results"]] == ["acuerdo editado V2"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="WAV download requires FFmpeg")
def test_processed_meeting_round_trip_between_libraries(tmp_path: Path):
    with client_for(tmp_path / "A") as a:
        source = seed_meeting(a, "Transferencia")
        c = a.app.state.container
        versions = get_json(a, f"/api/meetings/{source.id}/transcriptions")
        source_hashes = {
            v["title"]: c.recordings.get(v["normalized_recording_id"]).sha256 for v in versions
        }
        unused = add_recording(c, source, "unused", "normalized", 700)
        with c.database.transaction() as db:
            db.execute(
                "UPDATE recordings SET original_filename = ? WHERE meeting_id = ? AND role = ?",
                (r"C:\local-fixture\original.wav", source.id, "original"),
            )
        package = export_meeting(c.database, c.storage, source.uuid, tmp_path / "out")
        with ZipFile(package) as archive:
            manifest = archive.read("manifest.json")
            assert package.stem == hashlib.sha256(manifest).hexdigest()
            assert json.loads(manifest)["meeting"]["uuid"] == source.uuid
            assert b"OMIT_SYNTHETIC_SETTING" not in manifest
            assert b"local-fixture" not in manifest
            assert f"media/{unused.sha256}" not in archive.namelist()
            assert len(archive.namelist()) == 4
    with client_for(tmp_path / "B") as b:
        resident = seed_meeting(b, "Preexistente", tag="PILOTO")
        assert resident.id == source.id and resident.uuid != source.uuid
        c = b.app.state.container
        before = row_counts(c)
        resident_versions = get_json(b, f"/api/meetings/{resident.id}/transcriptions")
        resident_detail = [get_json(b, f"/api/transcriptions/{v['id']}") for v in resident_versions]
        result = import_meeting(c.database, c.storage, package)
        assert result.status == "imported" and result.meeting_id != resident.id
        counts = row_counts(c)
        assert counts == {
            "meetings": 2,
            "transcriptions": 4,
            "recordings": 6,
            "transcript_segments": 12,
            "speaker_turns": 8,
            "speakers": 8,
            "summaries": 4,
            "speaker_profiles": 0,
            "jobs": 0,
        }
        assert before["jobs"] == 0
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        duplicate = import_meeting(c.database, c.storage, package)
        assert (duplicate.status, duplicate.meeting_id, duplicate.revision) == (
            "duplicate",
            result.meeting_id,
            result.revision,
        )
        check_reopened_meeting(b, result.meeting_id, source.uuid, source_hashes)
        assert get_json(b, f"/api/meetings/{resident.id}")["title"] == "Preexistente"
        assert [
            get_json(b, f"/api/transcriptions/{v['id']}") for v in resident_versions
        ] == resident_detail
        assert row_counts(c) == counts
        returned = export_meeting(c.database, c.storage, source.uuid, tmp_path / "return")
        assert returned.stem == package.stem


def test_source_media_must_match_persisted_digest(tmp_path):
    with client_for(tmp_path / "A") as client:
        source = seed_meeting(client, "Transferencia")
        c = client.app.state.container
        version = c.transcriptions.active_for_meeting(source.id)
        path = Path(c.recordings.get(version.normalized_recording_id).local_path)
        with path.open("ab") as wav:
            wav.write(b"changed fixture")
        destination = tmp_path / "out"
        with pytest.raises(PackageError, match="stored SHA-256"):
            export_meeting(c.database, c.storage, source.uuid, destination)
        assert not list(destination.iterdir())


def test_ambiguous_historical_audio_identifies_version(tmp_path):
    with client_for(tmp_path / "A") as a:
        source = seed_meeting(a, "Histórica")
        c = a.app.state.container
        version = c.transcriptions.active_for_meeting(source.id)
        with c.database.transaction() as db:
            db.execute(
                "UPDATE transcriptions SET normalized_recording_id=NULL, "
                "diarization_recording_id=NULL WHERE id=?",
                (version.id,),
            )
        with pytest.raises(PackageError, match=rf"Ambiguous audio for version {version.id}$"):
            export_meeting(c.database, c.storage, source.uuid, tmp_path / "out")


def test_receiver_rejects_cyclic_version_history(tmp_path):
    with client_for(tmp_path / "A") as a:
        source = seed_meeting(a, "Historial")
        c = a.app.state.container
        package = export_meeting(c.database, c.storage, source.uuid, tmp_path / "out")
    with ZipFile(package) as original:
        manifest = json.loads(original.read("manifest.json"))
        v1, v2 = manifest["versions"]
        v1["source_version_ref"], v2["source_version_ref"] = v2["ref"], v1["ref"]
        payload = json.dumps(manifest).encode()
        cycle = tmp_path / f"{hashlib.sha256(payload).hexdigest()}.zip"
        with ZipFile(cycle, "w") as modified:
            for member in original.namelist():
                modified.writestr(
                    member, payload if member == "manifest.json" else original.read(member)
                )
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        before = row_counts(c)
        with pytest.raises(PackageError, match="Invalid source version"):
            import_meeting(c.database, c.storage, cycle)
        assert row_counts(c) == before


@pytest.fixture
def published(tmp_path):
    with client_for(tmp_path / "A") as a:
        meeting = seed_meeting(a, "Transferencia")
        c = a.app.state.container
        package = export_meeting(c.database, c.storage, meeting.uuid, tmp_path / "packages")
    return meeting, package


def assert_media(c, uid):
    with c.database.read() as db:
        recordings = db.execute("SELECT local_path, sha256 FROM recordings").fetchall()
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    expected = {Path(row["local_path"]): row["sha256"] for row in recordings}
    files = {path for path in c.storage.meeting_root(uid).rglob("*") if path.is_file()}
    assert len(expected) == 3 and files == expected.keys()
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in expected.items()
    )


@pytest.mark.parametrize("moment", ["partial", "before_commit", "after_commit"])
def test_retry_after_process_exit(tmp_path, published, moment):
    source, package = published
    dest = tmp_path / "B"
    with client_for(dest):
        pass
    # Stop only this isolated receiving process. No Python handler or finalizer runs.
    child = """
import os, sys
from pathlib import Path
from contextlib import contextmanager
from scripts import meeting_package as m
from local_meeting_ai.config import AppSettings
from local_meeting_ai.paths import AppPaths
from local_meeting_ai.infrastructure.storage import MeetingStorage
from local_meeting_ai.infrastructure.database.connection import Database
root, package, moment = sys.argv[1:]
paths = AppPaths.from_settings(AppSettings(data_dir=Path(root), models_dir=Path(root)/'models'))
db = Database(paths.database)
transaction = db.transaction
@contextmanager
def interrupt(**options):
    with transaction(**options) as connection:
        yield connection
        receipts = connection.execute('SELECT count(*) FROM meeting_package_receipts')
        assert receipts.fetchone()[0] == 1
        if moment == 'before_commit':
            os._exit(41)
    if moment == 'after_commit':
        os._exit(41)
db.transaction = interrupt
transfer = m._transfer
def cut(source, target, maximum):
    if moment == 'partial' and target is not None:
        assert target.write(source.read(1024)) == 1024
        target.flush()
        os._exit(41)
    return transfer(source, target, maximum)
m._transfer = cut
m.import_meeting(db, MeetingStorage(paths, 1024*1024), Path(package))
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", child, str(dest), str(package), moment],
        capture_output=True,
        timeout=45,
    )
    assert run.returncode == 41, run.stderr
    with client_for(dest) as b:
        c = b.app.state.container
        assert row_counts(c)["meetings"] == (moment == "after_commit")
        result = import_meeting(c.database, c.storage, package)
        assert result.status == ("duplicate" if moment == "after_commit" else "imported")
        assert_media(c, source.uuid)
        assert import_meeting(c.database, c.storage, package).status == "duplicate"
        assert_media(c, source.uuid)


@pytest.mark.parametrize("moment", ["zip_close", "after_commit"])
def test_retry_after_reported_io_error(tmp_path, published, monkeypatch, moment):
    source, package = published
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        with monkeypatch.context() as fault:
            if moment == "zip_close":

                class ClosingError(ZipFile):
                    def __exit__(self, *args):
                        super().__exit__(*args)
                        raise OSError("injected close")

                fault.setattr(package_api, "ZipFile", ClosingError)
            else:
                transaction = c.database.transaction

                @contextmanager
                def commit_error(**options):
                    with transaction(**options) as connection:
                        yield connection
                    fault.undo()
                    raise OSError("injected post-commit error")

                fault.setattr(c.database, "transaction", commit_error)
            with pytest.raises(PackageError, match="injected"):
                import_meeting(c.database, c.storage, package)
        assert import_meeting(c.database, c.storage, package).status == (
            "duplicate" if moment == "after_commit" else "imported"
        )
        assert_media(c, source.uuid)


def test_receive_under_deep_library(tmp_path, published):
    source, package = published
    # Make even the original recording name exceed MAX_PATH with the old digest naming.
    relative_media = Path("meetings") / source.uuid / "original" / ("pkg-" + "a" * 64 + ".wav")
    padding = max(1, 273 - len(str(tmp_path / relative_media)))
    root = tmp_path / ("B" * padding)
    assert len(str(root / relative_media)) >= 273
    with client_for(root) as b:
        c = b.app.state.container
        assert import_meeting(c.database, c.storage, package).status == "imported"
        assert_media(c, source.uuid)
        with c.database.read() as db:
            paths = [row[0] for row in db.execute("SELECT local_path FROM recordings")]
        assert max(map(len, paths)) < 260
        assert import_meeting(c.database, c.storage, package).status == "duplicate"
        exported = export_meeting(c.database, c.storage, source.uuid, tmp_path / "echo")
        assert exported.stem == package.stem


def test_legacy_media_retry(tmp_path, published):
    source, package = published
    # A library written by the previous importer keeps its original path on restoration.
    with client_for(tmp_path) as b:
        c = b.app.state.container
        import_meeting(c.database, c.storage, package)
        with c.database.transaction() as db:
            row = db.execute("SELECT id, sha256, local_path FROM recordings LIMIT 1").fetchone()
            path = Path(row["local_path"])
            legacy = path.with_name(f"pkg-{row['sha256']}{path.suffix}")
            path.replace(legacy)
            db.execute("UPDATE recordings SET local_path=? WHERE id=?", (str(legacy), row["id"]))
        legacy.unlink()
        orphan = c.storage.meeting_root(source.uuid) / "temp" / ("pkg-" + "a" * 64 + ".partial")
        orphan.touch()
        assert import_meeting(c.database, c.storage, package).status == "duplicate"
        assert legacy.is_file() and not orphan.exists()
        assert_media(c, source.uuid)


def test_duplicate_recovers_a_missing_file_respects_local_deletion(tmp_path, published):
    source, package = published
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        result = import_meeting(c.database, c.storage, package)
        media = next(c.storage.meeting_root(source.uuid).rglob("*.wav"))
        media.unlink()
        assert import_meeting(c.database, c.storage, package).status == "duplicate"
        assert_media(c, source.uuid)
        with c.database.transaction() as db:
            db.execute(
                "UPDATE meetings SET audio_deleted_at=CURRENT_TIMESTAMP WHERE id=?",
                (result.meeting_id,),
            )
        media.unlink()
        assert import_meeting(c.database, c.storage, package).status == "duplicate"
        assert not media.exists()


def edit_block(c, meeting_id, text, *, clear):
    version = c.transcriptions.active_for_meeting(meeting_id)
    first, middle, _ = c.transcriptions.segments(version.id)
    c.transcriptions.update_segment(middle.id, text)
    c.transcriptions.set_segment_speaker(middle.id, None if clear else first.speaker_id)
    return middle.id


def test_revisions_apply_clean_keep_conflicts_and_history(tmp_path, published):
    source, base = published
    with client_for(tmp_path / "A") as a:
        c = a.app.state.container
        edit_block(c, source.id, "primera edición", clear=True)
        child = export_meeting(c.database, c.storage, source.uuid, tmp_path / "packages")
        edit_block(c, source.id, "segunda edición", clear=False)
        grandchild = export_meeting(c.database, c.storage, source.uuid, tmp_path / "packages")
    for label, parent in ((child, base), (grandchild, child)):
        with ZipFile(label) as z:
            assert json.loads(z.read("manifest.json"))["parent_revision"] == parent.stem
    for edited in (True, False):
        root = tmp_path / f"B-{edited}"
        with client_for(root) as b:
            c = b.app.state.container
            with pytest.raises(package_api.MissingParent):
                import_meeting(c.database, c.storage, grandchild)
            mid = import_meeting(c.database, c.storage, base).meeting_id
            version = c.transcriptions.active_for_meeting(mid)
            first, middle, _ = c.transcriptions.segments(version.id)
            if edited:
                edit_block(c, mid, "edición B", clear=False)
                with pytest.raises(package_api.RevisionConflict):
                    import_meeting(c.database, c.storage, child)
                branch = export_meeting(c.database, c.storage, source.uuid, tmp_path / "B-packages")
                with ZipFile(branch) as z:
                    assert json.loads(z.read("manifest.json"))["parent_revision"] == base.stem
                with pytest.raises(package_api.RevisionConflict):
                    import_meeting(c.database, c.storage, child)
            else:
                assert import_meeting(c.database, c.storage, child).status == "updated"
                assert c.transcriptions.get_segment(middle.id).speaker_id is None
                assert import_meeting(c.database, c.storage, grandchild).status == "updated"
            assert import_meeting(c.database, c.storage, base).status == "duplicate"
        with client_for(root) as b:
            c = b.app.state.container
            current = c.transcriptions.get_segment(middle.id)
            assert current.text == ("edición B" if edited else "segunda edición")
            assert current.speaker_id == first.speaker_id and current.metadata["speaker_manual"]
            assert export_meeting(c.database, c.storage, source.uuid, tmp_path / "echo").stem == (
                branch.stem if edited else grandchild.stem
            )
            assert_media(c, source.uuid)


def test_interrupted_deliveries_are_reclaimed_without_touching_live_copies(tmp_path):
    exchange = tmp_path / "exchange"
    profiles = exchange / "profiles"
    profiles.mkdir(parents=True)
    legacy = exchange / "tmp1234.partial"
    legacy.write_bytes(b"unknown")
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, sys
from pathlib import Path
from contextlib import ExitStack
from scripts.meeting_package import _pending_delivery
with ExitStack() as stack:
    for folder in sys.argv[1:]:
        stack.enter_context(_pending_delivery(Path(folder))).write_bytes(b"synthetic")
    os._exit(0)
""",
            str(exchange),
            str(profiles),
        ],
        check=True,
        timeout=30,
    )
    interrupted = list(exchange.rglob("m2n-delivery-*.partial"))
    assert len(interrupted) == 2
    # A crash immediately before staging or after publishing leaves only the guard.
    marker = profiles / ("m2n-delivery-" + "c" * 32 + ".lock")
    marker.touch()
    with client_for(tmp_path / "A") as client:
        c = client.app.state.container
        with (
            FolderSync(c.database, c.storage, exchange, "send") as sender,
            package_api._pending_delivery(exchange) as live,
        ):
            live.write_bytes(b"active")
            assert not sender.cycle().errors
            assert live.read_bytes() == b"active"
            assert not any(p.exists() for p in interrupted)
            assert marker.exists()  # A writer may still be about to acquire this lock.
            old = time.time() - package_api.EMPTY_GUARD_GRACE_SECONDS - 5
            os.utime(marker, (old, old))
            assert not sender.cycle().errors
    assert not list(exchange.rglob("m2n-delivery-*"))
    assert legacy.read_bytes() == b"unknown"


def test_segment_edit_waits_for_sync_writer(tmp_path, monkeypatch):
    with client_for(tmp_path / "A") as client, ThreadPoolExecutor(max_workers=1) as worker:
        source = seed_meeting(client, "Edición concurrente")
        c = client.app.state.container
        version = c.transcriptions.active_for_meeting(source.id)
        segment = c.transcriptions.segments(version.id)[1]
        started = threading.Event()
        connect = c.database.connect

        def edit():
            def observed_connect():
                db = connect()
                db.set_trace_callback(
                    lambda sql: started.set() if sql.startswith("BEGIN") else None
                )
                return db

            monkeypatch.setattr(c.database, "connect", observed_connect)
            return c.transcriptions.update_segment(segment.id, "prismaverde")

        with c.database.transaction(immediate=True):
            pending = worker.submit(edit)
            assert started.wait(3)
            with pytest.raises(TimeoutError):
                pending.result(timeout=0.15)
        assert pending.result(timeout=6).text == "prismaverde"
        with c.database.read() as db:
            assert db.execute(
                "SELECT segment_id FROM transcript_search WHERE transcript_search MATCH ?",
                ("prismaverde",),
            ).fetchone()[0] == segment.id


def test_automatic_delivery_after_reconnect_and_restart(tmp_path):
    share = tmp_path / "exchange"
    origin, dest = tmp_path / "A", tmp_path / "B"
    with client_for(origin) as a:
        source = seed_meeting(a, "Entrega automática")
    with client_for(dest):
        pass

    def service(root, mode):
        return subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-m",
                "scripts.meeting_sync",
                "--library",
                str(root),
                "--exchange",
                str(share),
                "--mode",
                mode,
                "--interval",
                "0.15",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def stop(process):
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=15)
        process.stderr.close()

    def wait_for(process, condition):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            assert process.poll() is None, process.stderr.read()
            if condition():
                return
            time.sleep(0.1)
        pytest.fail("Timed out waiting for a local exchange state")

    def receipts(root):
        db = sqlite3.connect(root / "app.db")
        try:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='meeting_package_receipts'"
            ).fetchone():
                return 0
            return db.execute("SELECT count(*) FROM meeting_package_receipts").fetchone()[0]
        finally:
            db.close()

    sender = service(origin, "send")
    try:
        wait_for(sender, lambda: receipts(origin) == 1)
        for n in (2, 3):
            with client_for(origin) as a:
                # Both fields are a single user edit for this polling test.
                c = a.app.state.container
                version = c.transcriptions.active_for_meeting(source.id)
                mid = c.transcriptions.segments(version.id)[1].id
                c.transcriptions.update_segment(mid, f"edición automática {n}")
            wait_for(sender, lambda expected=n: receipts(origin) == expected)
        assert not share.exists() and receipts(dest) == 0
    finally:
        stop(sender)

    receiver = service(dest, "receive")
    try:
        sender = service(origin, "send")
        try:
            share.mkdir()
            wait_for(receiver, lambda: receipts(dest) == 3)
        finally:
            stop(sender)
    finally:
        stop(receiver)
    assert len(list(share.glob("*.zip"))) == 3
    with client_for(dest) as b:
        c = b.app.state.container
        with c.database.read() as db:
            meeting_id = db.execute(
                "SELECT id FROM meetings WHERE uuid=?", (source.uuid,)
            ).fetchone()[0]
        assert row_counts(c)["meetings"] == 1
        version = c.transcriptions.active_for_meeting(meeting_id)
        assert c.transcriptions.segments(version.id)[1].text == "edición automática 3"
        assert_media(c, source.uuid)
        with FolderSync(c.database, c.storage, share, "receive") as reopened:
            repeated = reopened.cycle()
            assert repeated.duplicates == 3 and not repeated.errors
            assert reopened.cycle().duplicates == 0


def test_folder_reports_missing_parent_and_preserves_conflict(tmp_path, published):
    source, base = published
    share = tmp_path / "exchange"
    share.mkdir()
    with client_for(tmp_path / "A") as a:
        c = a.app.state.container
        edit_block(c, source.id, "A", clear=True)
        child = export_meeting(c.database, c.storage, source.uuid, share)
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        with FolderSync(c.database, c.storage, share, "receive") as receiver:
            assert receiver.cycle().waiting == [child.stem]
            mid = import_meeting(c.database, c.storage, base).meeting_id
            block = edit_block(c, mid, "B", clear=False)
            result = receiver.cycle()
            assert result.conflicts == [child.stem] and not result.waiting and not result.errors
            assert child.exists() and c.transcriptions.get_segment(block).text == "B"


def test_two_way_folder_returns_correction_without_republishing(tmp_path, published):
    source, base = published
    share = tmp_path / "exchange"
    share.mkdir()
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        with (
            FolderSync(ca.database, ca.storage, share, "both") as left,
            FolderSync(cb.database, cb.storage, share, "both") as right,
        ):
            assert left.cycle().published == 1
            assert right.cycle().imported == 1
            assert right.cycle().published == 0
            with cb.database.read() as db:
                mid = db.execute(
                    "SELECT meeting_id FROM meeting_package_receipts WHERE revision=?", (base.stem,)
                ).fetchone()[0]
            edit_block(cb, mid, "de regreso", clear=True)
            assert right.cycle().published == 1
            assert left.cycle().updated == 1
            version = ca.transcriptions.active_for_meeting(source.id)
            block = ca.transcriptions.segments(version.id)[1]
            assert block.text == "de regreso" and block.speaker_id is None
            assert left.cycle().published == right.cycle().published == 0


@pytest.mark.parametrize("edited_version", ["V1", "V2"])
def test_returned_rename_isolates_shared_speaker_to_one_version(tmp_path, edited_version):
    def versions(container, meeting_id):
        with container.database.read() as connection:
            return dict(connection.execute(
                "SELECT title,id FROM transcriptions WHERE meeting_id=? ORDER BY id", (meeting_id,)
            ))

    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        meeting = seed_meeting(a, "Hablante compartido")
        source_versions = versions(ca, meeting.id)
        v1, v2 = source_versions.values()
        shared_id = ca.transcriptions.segments(v1)[0].speaker_id
        replaced_id = ca.transcriptions.segments(v2)[0].speaker_id
        original_name = ca.transcriptions.get_speaker(shared_id).display_name
        with ca.database.transaction() as connection:
            for table in ("transcript_segments", "speaker_turns"):
                connection.execute(
                    f"UPDATE {table} SET speaker_id=? WHERE transcription_id=? AND speaker_id=?",
                    (shared_id, v2, replaced_id),
                )
        base = export_meeting(ca.database, ca.storage, meeting.uuid, tmp_path / "base")
        received = import_meeting(cb.database, cb.storage, base)
        edited_id = versions(cb, received.meeting_id)[edited_version]
        speaker_id = cb.transcriptions.segments(edited_id)[0].speaker_id
        cb.transcriptions.rename_speaker(speaker_id, "Nombre corregido", edited_id)
        child = export_meeting(cb.database, cb.storage, meeting.uuid, tmp_path / "changes")

        assert import_meeting(ca.database, ca.storage, child).status == "updated"
        for title, version_id in source_versions.items():
            speaker_id = ca.transcriptions.segments(version_id)[0].speaker_id
            with ca.database.read() as connection:
                turn_speaker_id = connection.execute(
                    "SELECT speaker_id FROM speaker_turns WHERE transcription_id=? "
                    "ORDER BY start_ms",
                    (version_id,),
                ).fetchone()[0]
            assert turn_speaker_id == speaker_id
            if title == edited_version:
                assert speaker_id != shared_id
                assert ca.transcriptions.get_speaker(speaker_id).display_name == "Nombre corregido"
            else:
                assert speaker_id == shared_id
                assert ca.transcriptions.get_speaker(speaker_id).display_name == original_name

        returned = export_meeting(ca.database, ca.storage, meeting.uuid, tmp_path / "return")
        assert returned.name == child.name
        assert import_meeting(cb.database, cb.storage, returned).status == "duplicate"


def test_retry_repairs_current_outbox_and_exchange_packages(tmp_path, published):
    meeting, base = published
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        outbox = ca.storage.paths.root / "meeting-exchange" / "outbox" / base.name
        target = exchange / base.name
        original = base.read_bytes()
        outbox.write_bytes(original[:50])
        target.write_bytes(original[:50])
        with FolderSync(ca.database, ca.storage, exchange, "send") as sender:
            result = sender.cycle()
            assert result.published == 1 and not result.errors
        assert package_api.verified_package(outbox, ca.storage)
        assert import_meeting(cb.database, cb.storage, target).revision == base.stem

        target.write_bytes(original[:50])
        assert export_meeting(ca.database, ca.storage, meeting.uuid, exchange) == target
        assert package_api.verified_package(target, ca.storage)


def test_sender_reports_corrupt_history_and_delivers_other_revisions(tmp_path, published):
    meeting, base = published
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    with client_for(tmp_path / "A") as a:
        c = a.app.state.container
        edit_block(c, meeting.id, "revisión vigente", clear=False)
        current = export_meeting(c.database, c.storage, meeting.uuid, tmp_path / "current")
        outbox = c.storage.paths.root / "meeting-exchange" / "outbox" / base.name
        outbox.write_bytes(base.read_bytes()[:50])
        with FolderSync(c.database, c.storage, exchange, "send") as sender:
            result = sender.cycle()
            assert sender.last_version is not None
        assert result.errors == {base.stem: "Outbox package failed integrity verification"}
        assert result.published == 1 and not (exchange / base.name).exists()
        assert package_api.verified_package(exchange / current.name, c.storage)


def test_running_sender_retries_corrupt_package_without_database_edit(tmp_path, published):
    _, base = published
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    with client_for(tmp_path / "A") as a:
        c = a.app.state.container
        outbox = c.storage.paths.root / "meeting-exchange" / "outbox" / base.name
        target = exchange / base.name
        with FolderSync(c.database, c.storage, exchange, "send") as sender:
            assert sender.cycle().published == 1
            assert sender.cycle().published == 0
            database_version = sender.observer.execute("PRAGMA data_version").fetchone()[0]
            assert sender.last_version == database_version
            outbox.write_bytes(base.read_bytes()[:50])
            target.unlink()

            failed = sender.cycle()
            assert failed.errors == {base.stem: "Outbox package failed integrity verification"}
            assert not target.exists()

            recovered = sender.cycle()
            assert recovered.published == 1 and not recovered.errors
            assert package_api.verified_package(target, c.storage)


@pytest.mark.parametrize(
    ("disconnect", "invalid_data"),
    [
        pytest.param(False, False, id="online"),
        pytest.param(True, False, id="reconnected"),
        pytest.param(False, True, id="retry-after-invalid-data"),
    ],
)
def test_running_sender_recovers_missing_current_package(
    tmp_path, published, monkeypatch, disconnect, invalid_data
):
    meeting, base = published
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        outbox = ca.storage.paths.root / "meeting-exchange" / "outbox" / base.name
        target = exchange / base.name
        with (
            FolderSync(ca.database, ca.storage, exchange, "send") as sender,
            FolderSync(cb.database, cb.storage, exchange, "receive") as receiver,
        ):
            assert sender.cycle().published == 1
            assert sender.cycle().published == 0
            database_version = sender.observer.execute("PRAGMA data_version").fetchone()[0]
            assert sender.last_version == database_version
            outbox.unlink()
            target.unlink()
            if disconnect:
                exchange.rmdir()
                assert sender.cycle().offline
                exchange.mkdir()

            if invalid_data:

                def reject_invalid_data(*_):
                    raise ValueError("Invalid meeting data")

                with monkeypatch.context() as patch:
                    patch.setattr(meeting_sync, "export_meeting", reject_invalid_data)
                    failed = sender.cycle()
                assert failed.errors == {base.stem: "Invalid meeting data"}
                assert failed.published == 0 and not target.exists()

            recovered = sender.cycle()
            assert recovered.published == 1 and not recovered.errors
            assert sorted(p.name for p in exchange.glob("*.zip")) == [base.name]
            assert package_api.verified_package(outbox, ca.storage)
            assert receiver.cycle().imported == 1
            with cb.database.read() as connection:
                mid, revision = connection.execute(
                    "SELECT meeting_id,revision FROM meeting_package_heads"
                ).fetchone()
            assert revision == base.stem
            assert_media(cb, meeting.uuid)
            active = cb.transcriptions.active_for_meeting(mid)
            assert cb.transcriptions.segments(active.id)[1].text == "acuerdo editado V2"
            assert sender.cycle().published == receiver.cycle().imported == 0
            assert sender.cycle().published == receiver.cycle().imported == 0


def test_child_splits_block_without_replacing_existing_ids(tmp_path, published):
    source, base = published
    with client_for(tmp_path / "A") as a:
        c = a.app.state.container
        version = c.transcriptions.active_for_meeting(source.id)
        first = c.transcriptions.segments(version.id)[0]
        with c.database.transaction() as db:
            db.execute(
                "UPDATE transcript_segments SET segment_index=segment_index+10 "
                "WHERE transcription_id=? AND segment_index>=1",
                (version.id,),
            )
            db.execute(
                "UPDATE transcript_segments SET segment_index=segment_index-9 "
                "WHERE transcription_id=? AND segment_index>=11",
                (version.id,),
            )
            db.execute("UPDATE transcript_segments SET end_ms=500 WHERE id=?", (first.id,))
            db.execute(
                "INSERT INTO transcript_segments(transcription_id,segment_index,"
                "start_ms,end_ms,text,is_final) VALUES (?,1,500,1000,'segundo tramo',1)",
                (version.id,),
            )
        child = export_meeting(c.database, c.storage, source.uuid, tmp_path / "packages")
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        mid = import_meeting(c.database, c.storage, base).meeting_id
        version = c.transcriptions.active_for_meeting(mid)
        before = [s.id for s in c.transcriptions.segments(version.id)]
        assert import_meeting(c.database, c.storage, child).status == "updated"
        after = c.transcriptions.segments(version.id)
        assert [s.segment_index for s in after] == [0, 1, 2, 3]
        assert [after[i].id for i in (0, 2, 3)] == before and after[1].text == "segundo tramo"
        assert import_meeting(c.database, c.storage, child).status == "duplicate"


@pytest.mark.parametrize("failure", [NotImplementedError, zlib.error])
def test_unreadable_zip_does_not_block_other_meetings(tmp_path, published, monkeypatch, failure):
    _, base = published
    share = base.parent
    with client_for(tmp_path / "A") as a:
        other = seed_meeting(a, "Segunda entrega", tag="Otro")
        c = a.app.state.container
        export_meeting(c.database, c.storage, other.uuid, share)
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        with FolderSync(c.database, c.storage, share, "receive") as sync:

            class UnreadableMember(ZipFile):
                def open(self, *args, **kwargs):
                    if Path(self.filename) == base:
                        raise failure("test decoder")
                    return super().open(*args, **kwargs)

            with monkeypatch.context() as fault:
                fault.setattr(package_api, "ZipFile", UnreadableMember)
                result = sync.cycle()
                assert result.imported == 1 and set(result.errors) == {base.stem}
            retry = sync.cycle()
            assert retry.imported == 1 and not retry.errors


@pytest.fixture
def three_revisions(tmp_path, published):
    meeting, root = published
    packages = [root]
    with client_for(tmp_path / "A") as a:
        c = a.app.state.container
        for revision in (2, 3):
            edit_block(c, meeting.id, f"Revisión {revision}", clear=revision == 2)
            packages.append(export_meeting(c.database, c.storage, meeting.uuid, root.parent))
    return meeting, packages


@pytest.mark.parametrize("applied", [0, 1, 2, 3])
def test_retention_dry_run_by_receiver_head(tmp_path, three_revisions, applied):
    meeting, packages = three_revisions
    before = {p: hashlib.sha256(p.read_bytes()).digest() for p in packages}
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        for p in packages[:applied]:
            import_meeting(c.database, c.storage, p)
        # Hide each necessary ancestor by selecting inputs; every ZIP stays on disk.
        for i in range(applied, len(packages)):
            for later in packages[i + 1 :]:
                with pytest.raises(package_api.MissingParent):
                    import_meeting(c.database, c.storage, later)
            assert import_meeting(c.database, c.storage, packages[i]).status in {
                "imported",
                "updated",
            }
        with c.database.read() as db:
            head = db.execute("SELECT revision,meeting_id FROM meeting_package_heads").fetchone()
        assert head["revision"] == packages[-1].stem
        version = c.transcriptions.active_for_meeting(head["meeting_id"])
        assert c.transcriptions.segments(version.id)[1].text == "Revisión 3"
        assert_media(c, meeting.uuid)

    assert before == {p: hashlib.sha256(p.read_bytes()).digest() for p in packages}


def test_recovery_window_and_confirmed_peer(tmp_path, published):
    meeting, package = published
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        assert recovery_status(c.database, meeting.uuid)["status"] == "unknown"
        import_meeting(c.database, c.storage, package)
        report = recovery_status(c.database, meeting.uuid)
        start = datetime.fromisoformat(report["confirmed_at"]).replace(tzinfo=UTC)
        for delay, expected in (
            (timedelta(days=29), "incremental"),
            (timedelta(days=30), "incremental"),
            (timedelta(days=30, seconds=1), "verify_current_source"),
        ):
            assert (
                recovery_status(c.database, meeting.uuid, now=start + delay)["status"] == expected
            )


def test_bootstrap_from_current_authority_and_continue(tmp_path, three_revisions):
    meeting, packages = three_revisions
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        # The authority has the current library but no surviving ancestor ZIPs.
        for p in packages[:-1]:
            (ca.paths.root / "meeting-exchange" / "outbox" / p.name).unlink()
        with ca.database.transaction() as connection:
            connection.execute("DROP TABLE meeting_package_speaker_order")
        result = package_api.restore_current_meeting(
            ca.database, ca.storage, cb.database, cb.storage, meeting.uuid
        )
        assert result.revision == packages[-1].stem
        assert_media(cb, meeting.uuid)
        version = cb.transcriptions.active_for_meeting(result.meeting_id)
        assert cb.transcriptions.segments(version.id)[1].text == "Revisión 3"
        assert import_meeting(cb.database, cb.storage, packages[0]).status == "duplicate"
        edit_block(ca, meeting.id, "Revisión 4", clear=True)
        child = export_meeting(ca.database, ca.storage, meeting.uuid, tmp_path / "new")
        assert import_meeting(cb.database, cb.storage, child).status == "updated"
        assert cb.transcriptions.segments(version.id)[1].text == "Revisión 4"
        edit_block(cb, result.meeting_id, "Rama propia", clear=False)
        with pytest.raises(package_api.RevisionConflict):
            package_api.restore_current_meeting(
                ca.database, ca.storage, cb.database, cb.storage, meeting.uuid
            )
        assert cb.transcriptions.segments(version.id)[1].text == "Rama propia"


def test_historical_erasure_managed_archives_and_offline_peer(tmp_path, three_revisions):
    meeting, packages = three_revisions
    share = packages[0].parent
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        peers = [(ca.database, ca.storage), (cb.database, cb.storage)]
        for p in packages:
            import_meeting(cb.database, cb.storage, p)
        other = seed_meeting(a, "Otra", tag="Otra etiqueta")
        unrelated = export_meeting(ca.database, ca.storage, other.uuid, share)
        untouched = hashlib.sha256(unrelated.read_bytes()).hexdigest()
        raw = {}
        for p in packages:
            with ZipFile(p) as archive:
                raw[p.stem] = archive.read("manifest.json")
        package_api.hold_historical_audio(ca.database, meeting.uuid)
        with pytest.raises(PackageError, match="every listed library"):
            purge_archives(peers, share, meeting.uuid)
        assert all(p.exists() for p in packages)
        with pytest.raises(PackageError, match="Historical audio hold"):
            export_meeting(ca.database, ca.storage, meeting.uuid, share)
        package_api.hold_historical_audio(cb.database, meeting.uuid)
        reconnect = tmp_path / "reconnected"
        reconnect.mkdir()
        with FolderSync(cb.database, cb.storage, reconnect, "send") as sender:
            assert sender.cycle().published == 0
        assert not list(reconnect.glob("*.zip"))
        with pytest.raises(PackageError, match="offline"):
            purge_archives(peers, tmp_path / "offline", meeting.uuid)
        with pytest.raises(PackageError, match="Historical audio hold"):
            import_meeting(cb.database, cb.storage, packages[-1])
        with client_for(tmp_path / "fresh") as dest:
            target = dest.app.state.container
            with pytest.raises(PackageError, match="Historical audio hold"):
                package_api.restore_current_meeting(
                    ca.database, ca.storage, target.database, target.storage, meeting.uuid
                )
        assert purge_archives(peers, share, meeting.uuid) == {
            "archives_replaced": 9,
            "unclassified_files": 0,
        }
        for folder in (
            share,
            ca.paths.root / "meeting-exchange" / "outbox",
            cb.paths.root / "meeting-exchange" / "outbox",
        ):
            for revision, payload in raw.items():
                assert (folder / f"{revision}.manifest.json").read_bytes() == payload
                assert not (folder / f"{revision}.zip").exists()
        assert hashlib.sha256(unrelated.read_bytes()).hexdigest() == untouched
        assert purge_archives(peers, share, meeting.uuid)["archives_replaced"] == 0
        assert_media(cb, meeting.uuid)


def test_retention_dry_run_with_unresolved_branch(tmp_path, three_revisions):
    meeting, (root, child, leaf) = three_revisions
    with client_for(tmp_path / "B") as b:
        c = b.app.state.container
        mid = import_meeting(c.database, c.storage, root).meeting_id
        block = edit_block(c, mid, "Rama local", clear=False)
        branch = export_meeting(c.database, c.storage, meeting.uuid, tmp_path / "branch")
        with FolderSync(c.database, c.storage, root.parent, "receive") as sync:
            result = sync.cycle()
        assert result.conflicts == [child.stem] and result.waiting == [leaf.stem]
        assert c.transcriptions.get_segment(block).text == "Rama local"
        spool = c.paths.root / "meeting-exchange" / "outbox"
        assert {p.stem for p in spool.glob("*.zip")} == {root.stem, branch.stem}
        assert all(p.is_file() for p in (root, child, leaf, branch))


def test_audio_deletion_inventory_and_reconnection(tmp_path, three_revisions):
    meeting, packages = three_revisions
    share = packages[0].parent

    def contents(folder):
        result = {}
        for path in folder.glob("*.zip"):
            with ZipFile(path) as archive:
                digests = set()
                for name in archive.namelist():
                    if name.startswith("media/"):
                        digest = hashlib.sha256(archive.read(name)).hexdigest()
                        assert name == f"media/{digest}"
                        digests.add(digest)
                result[path.stem] = digests
        return result

    originals = contents(share)
    assert len(originals) == 3 and all(len(media) == 3 for media in originals.values())
    assert len(set.union(*originals.values())) == 3

    def spool(c):
        return c.paths.root / "meeting-exchange" / "outbox"

    def cycle(c, folder, mode):
        with FolderSync(c.database, c.storage, folder, mode) as sync:
            result = sync.cycle()
            assert not (result.offline or result.errors or result.waiting or result.conflicts)
            return result

    empty = tmp_path / "reconnected"
    empty.mkdir()
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        assert cycle(cb, share, "receive").imported == 1
        with cb.database.read() as db:
            mid = db.execute("SELECT id FROM meetings WHERE uuid=?", (meeting.uuid,)).fetchone()[0]
        response = b.delete(f"/api/meetings/{mid}/audio")
        assert response.is_success and response.json()["audio_deleted_at"]
        assert cycle(cb, share, "receive").duplicates == 3
        assert cycle(cb, empty, "send").published == 0
        assert not list(cb.storage.meeting_root(meeting.uuid).rglob("*.wav"))
        assert row_counts(cb)["recordings"] == 0
        assert_media(ca, meeting.uuid)
        assert contents(spool(ca)) == contents(share) == originals
        bins = contents(spool(cb))
        assert {k: v for k, v in bins.items() if v} == originals and len(bins) == 4
        assert cycle(ca, empty, "send").published == 3
        assert contents(empty) == originals
        assert a.delete(f"/api/meetings/{meeting.id}/audio").is_success
        fresh = tmp_path / "after-both"
        fresh.mkdir()
        assert cycle(ca, fresh, "send").published == cycle(cb, fresh, "send").published == 0
        assert not list(fresh.glob("*.zip"))
        assert not list(ca.storage.meeting_root(meeting.uuid).rglob("*.wav"))
        assert row_counts(ca)["recordings"] == 0
        assert {k: v for k, v in contents(spool(ca)).items() if v} == originals
        assert contents(share) == originals
    with client_for(tmp_path / "new-receiver") as fresh_receiver:
        c = fresh_receiver.app.state.container
        result = cycle(c, share, "receive")
        assert result.imported == 1 and result.updated == 2
        with c.database.read() as db:
            head = db.execute("SELECT revision,meeting_id FROM meeting_package_heads").fetchone()
        assert head["revision"] == packages[-1].stem
        version = c.transcriptions.active_for_meeting(head["meeting_id"])
        assert c.transcriptions.segments(version.id)[1].text == "Revisión 3"
        assert_media(c, meeting.uuid)


def test_group_sync_is_private_by_default_and_keeps_groups_separate(tmp_path):
    headers = {"X-Say2Save": "groups"}
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()

    def configure(client, folder, action):
        return client.post("/api/groups", headers=headers, json={
            "name": folder.name, "directory": str(folder), "action": action,
        })

    def wait_for(predicate):
        for _ in range(180):
            if predicate():
                return
            time.sleep(0.1)
        pytest.fail("Automatic exchange timed out")

    with client_for(tmp_path / "A") as a:
        first = seed_meeting(a, "Solo izquierda")
        second = seed_meeting(a, "Solo derecha", "D")
        seed_meeting(a, "Privada", "P")
        assert configure(a, tmp_path / "A", "create").status_code == 400
        assert configure(a, left, "create").status_code == 200
        assert configure(a, right, "create").status_code == 200
        invalid = tmp_path / "invalid"
        misplaced = invalid / next(left.glob("Say2Save-*")).name
        misplaced.mkdir(parents=True)
        (misplaced / "grupo.txt").write_text("otro grupo", encoding="ascii")
        assert configure(a, invalid, "join").status_code == 400
        groups = a.get("/api/groups").json()["groups"]
        one, two = [item["id"] for item in groups]
        assert configure(a, left / f"Say2Save-{one}", "create").status_code == 400
        data = {"meeting_id": first.id, "group_id": one}
        assert a.post("/api/groups/share", json=data).status_code == 403
        assert a.post("/api/groups/share", json=data, headers=headers).status_code == 200
        data["group_id"] = two
        assert a.post("/api/groups/share", json=data, headers=headers).status_code == 409
        data["meeting_id"] = second.id
        assert a.post("/api/groups/share", json=data, headers=headers).status_code == 200
        wait_for(lambda: list(left.rglob("*.zip")) and list(right.rglob("*.zip")))
        assert len(list(left.rglob("*.zip"))) == len(list(right.rglob("*.zip"))) == 1
        assert not list(left.rglob("profiles"))
        with client_for(tmp_path / "B") as b, client_for(tmp_path / "C") as c:
            assert configure(b, left, "join").status_code == 200
            assert configure(c, right, "join").status_code == 200
            wait_for(lambda: b.get("/api/groups").json()["assigned"]
                     and c.get("/api/groups").json()["assigned"])
            assert [m.uuid for m in b.app.state.container.meetings.list()] == [first.uuid]
            assert [m.uuid for m in c.app.state.container.meetings.list()] == [second.uuid]
            cb = b.app.state.container
            edit_block(cb, cb.meetings.list()[0].id, "Corrección de izquierda", clear=True)
            wait_for(lambda: len(list(left.rglob("*.zip"))) == 2)
            ca = a.app.state.container
            active = ca.transcriptions.active_for_meeting(first.id)
            wait_for(lambda: ca.transcriptions.segments(active.id)[1].text == "Corrección de izquierda")
            assert len(list(right.rglob("*.zip"))) == 1
            foreign = next(left.rglob("*.zip"))
            shutil.copyfile(foreign, right / f"Say2Save-{two}" / foreign.name)
            assert c.put(f"/api/groups/{two}?enabled=false", headers=headers).status_code == 200
            assert c.get("/api/groups").json()["groups"][0]["status"] == "paused"
            assert c.put(f"/api/groups/{two}?enabled=true", headers=headers).status_code == 200
            wait_for(lambda: c.get("/api/groups").json()["groups"][0]["status"] == "conflict")
            assert [m.uuid for m in c.app.state.container.meetings.list()] == [second.uuid]
            received = cb.meetings.list()[0]
            assert b.delete(f"/api/meetings/{received.id}").status_code == 204
    with client_for(tmp_path / "B") as reopened:
        wait_for(lambda: reopened.get("/api/groups").json()["groups"][0]["status"] == "ok")
        assert not reopened.app.state.container.meetings.list()
    with client_for(tmp_path / "A") as restarted:
        state = restarted.get("/api/groups").json()
        assert state["assigned"] == {str(first.id): one, str(second.id): two}
        assert len(state["groups"]) == 2
