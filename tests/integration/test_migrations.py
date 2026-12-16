from __future__ import annotations

from pathlib import Path
from shutil import copyfile

from local_meeting_ai.domain.entities import DiarizationSegment
from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.database.migrations import MigrationRunner
from local_meeting_ai.infrastructure.database.repositories import TranscriptionRepository


def test_initial_migration_is_complete_and_idempotent(tmp_path: Path) -> None:
    database = Database(tmp_path / "migration.db")
    runner = MigrationRunner(database)

    assert runner.apply() == list(range(1, 16))
    assert runner.apply() == []

    with database.read() as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
            )
        }
        foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
        meeting_columns = {row["name"] for row in connection.execute("PRAGMA table_info(meetings)")}

    assert {
        "meetings",
        "recordings",
        "transcriptions",
        "transcript_segments",
        "summaries",
        "summary_templates",
        "jobs",
        "settings",
        "transcript_search",
        "speaker_turns",
        "plugin_executions",
        "rag_chunks",
        "rag_chunks_fts",
        "webhook_endpoints",
        "webhook_events",
        "webhook_deliveries",
        "webhook_insights",
        "live_assistant_sessions",
        "live_assistant_insights",
        "meeting_tags",
        "meeting_tag_links",
        "assistant_actions",
    } <= tables
    assert foreign_keys == 1
    assert journal_mode == "wal"
    assert busy_timeout == 5000
    assert {"audio_deleted_at", "audio_deleted_bytes"} <= meeting_columns


def test_library_upgrade_preserves_existing_meetings_and_search(tmp_path: Path) -> None:
    database = Database(tmp_path / "upgrade.db")
    runner = MigrationRunner(database)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    for migration in runner.migrations_dir.glob("*.sql"):
        if int(migration.name.split("_", 1)[0]) <= 12:
            copyfile(migration, legacy / migration.name)
    assert MigrationRunner(database, legacy).apply() == list(range(1, 13))
    with database.transaction() as connection:
        connection.execute("""INSERT INTO meetings
            (id, uuid, title, status, source_type, created_at, updated_at)
            VALUES (1, 'existing', 'Existing meeting', 'ready', 'imported', '2026-01-01',
                    '2026-01-01')""")
        connection.execute("""INSERT INTO transcriptions
            (id, meeting_id, engine, model, status, is_active, created_at)
            VALUES (1, 1, 'test', 'test', 'completed', 1, '2026-01-01')""")
        connection.execute("""INSERT INTO speakers
            (id, meeting_id, stable_key, display_name, created_at)
            VALUES (1, 1, 'diarization:0', 'Nora Prisma', '2026-01-01')""")
        connection.execute("""INSERT INTO transcript_segments
            (id, transcription_id, speaker_id, segment_index, start_ms, end_ms, text)
            VALUES (21, 1, 1, 0, 0, 1000, 'Preserved launch decision')""")
    assert runner.apply() == [13, 14, 15]
    assert runner.apply() == []
    from local_meeting_ai.infrastructure.database.library import LibraryRepository

    library = LibraryRepository(database)
    assert library.search(query="launch")["items"][0]["title"] == "Existing meeting"
    assert library.search(query="Prisma")["total"] == 0
    repository = TranscriptionRepository(database)
    hits = repository.search_active_segments("Prisma")
    assert [hit["speaker"] for hit in hits] == ["Nora Prisma"]
    repository.rename_speaker(1, "Nora Cometa")
    assert repository.search_active_segments("Prisma") == []
    hits = repository.search_active_segments("Cometa")
    assert [hit["speaker"] for hit in hits] == ["Nora Cometa"]
    with database.transaction() as connection:
        connection.execute("DELETE FROM speakers WHERE id = 1")
    assert repository.search_active_segments("Cometa") == []
    assert len(repository.search_active_segments("launch")) == 1
    tag = library.save_tag("Product")
    library.set_tags(1, [tag["id"]])
    assert library.search(tag_id=tag["id"])["total"] == 1
    with database.read() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_speaker_identity_upgrade_transfers_only_with_verified_audio(tmp_path: Path) -> None:
    database = Database(tmp_path / "upgrade.db")
    runner = MigrationRunner(database)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    for migration in runner.migrations_dir.glob("*.sql"):
        if int(migration.name.split("_", 1)[0]) <= 13:
            copyfile(migration, legacy / migration.name)
    assert MigrationRunner(database, legacy).apply() == list(range(1, 14))
    with database.transaction() as connection:
        connection.execute("""INSERT INTO meetings
            (id, uuid, title, status, source_type, created_at, updated_at)
            VALUES (1, 'legacy', 'Legacy meeting', 'ready', 'imported', '2026-01-01', '2026-01-01')
            """)
        for recording_id in (1, 2):
            connection.execute("""INSERT INTO recordings
                (id, meeting_id, role, local_path, original_filename, created_at)
                VALUES (?, 1, 'normalized', 'fixture.wav', 'fixture.wav', '2026-01-01')
                """, (recording_id,))
        for transcription_id, name in [(1, "Custom label"), (2, "Unknown audio"), (3, "Speaker 1")]:
            connection.execute("""INSERT INTO transcriptions
                (id, meeting_id, engine, model, status, created_at)
                VALUES (?, 1, 'test', 'test', 'completed', '2026-01-01')
                """, (transcription_id,))
            connection.execute("""INSERT INTO speakers
                (id, meeting_id, stable_key, display_name, created_at)
                VALUES (?, 1, 'diarization:0', ?, '2026-01-01')
                """, (transcription_id, name))
            connection.execute("""INSERT INTO speaker_turns
                (meeting_id, transcription_id, speaker_id, start_ms, end_ms, created_at)
                VALUES (1, ?, ?, 0, 3000, '2026-01-01')
                """, (transcription_id, transcription_id))
        connection.execute("""INSERT INTO speaker_profiles(id, name, created_at, updated_at)
            VALUES (4, 'Preserved Surname', '2026-01-01', '2026-01-01')""")
        connection.execute("""INSERT INTO jobs
            (uuid, meeting_id, job_type, status, payload_json, result_json, created_at)
            VALUES
                ('first', 1, 'transcribe', 'completed', '{"transcription_id":1}',
                 '{"normalized_recording_id":1,"speaker_count":1}', '2026-01-01'),
                ('second', 1, 'diarize', 'completed', '{"transcription_id":2,"recording_id":1}',
                 NULL, '2026-01-01'),
                ('third', 1, 'diarize', 'completed', '{"transcription_id":2,"recording_id":2}',
                 NULL, '2026-01-01')""")

    assert runner.apply() == [14, 15]
    assert runner.apply() == []
    repository = TranscriptionRepository(database)
    assert repository.get(1).normalized_recording_id == 1
    assert repository.get(1).diarization_recording_id == 1
    assert repository.get(2).diarization_recording_id is None
    assert repository.get_speaker(1).identity_manual
    assert repository.get_speaker(2).display_name == "Unknown audio"
    assert not repository.get_speaker(3).identity_manual
    with database.read() as connection:
        profile = connection.execute("SELECT name FROM speaker_profiles WHERE id = 4").fetchone()
        assert profile["name"] == "Preserved Surname"

    new = repository.create(meeting_id=1, title="New", engine="test", model="test", language=None,
                            settings={})
    repository.assign_diarization(
        meeting_id=1, transcription_id=new.id, recording_id=1,
        diarization=[DiarizationSegment(0, 3000, 6)], minimum_overlap_ratio=0.15,
    )
    assert repository.speakers_for_transcription(new.id)[0].display_name == "Custom label"
    assert repository.speaker_turns(1)[0].speaker_id == 1
    assert repository.speaker_turns(2)[0].speaker_id == 2
