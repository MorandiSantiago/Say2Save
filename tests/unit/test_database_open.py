import sqlite3
import sys

import pytest

from local_meeting_ai.infrastructure.database.connection import Database


@pytest.mark.parametrize(
    ("code", "failures", "attempts"),
    [
        (sqlite3.SQLITE_IOERR_TRUNCATE, 1, 2),
        (sqlite3.SQLITE_IOERR_TRUNCATE, 9, 3),
        (sqlite3.SQLITE_IOERR_WRITE, 1, 1),
        (sqlite3.SQLITE_BUSY, 1, 1),
    ],
)
def test_wal_open_retries_only_transient_windows_truncate(
    tmp_path, monkeypatch, code, failures, attempts
):
    opened = []
    connect = sqlite3.connect

    class InterruptedOpen(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode = WAL" and len(opened) <= failures:
                error = sqlite3.OperationalError("simulated")
                error.sqlite_errorcode = code
                raise error
            return super().execute(sql, *args)

    def interrupted(*args, **kwargs):
        db = connect(*args, **kwargs, factory=InterruptedOpen)
        opened.append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", interrupted)
    database = Database(tmp_path / "test.db")
    if sys.platform != "win32":
        attempts = 1
    if failures >= attempts:
        with pytest.raises(sqlite3.OperationalError, match="simulated"):
            database.connect()
    else:
        with database.read() as db:
            assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert len(opened) == attempts
    for db in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
