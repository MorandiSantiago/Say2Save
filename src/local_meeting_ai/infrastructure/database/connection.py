from __future__ import annotations

import importlib
import importlib.util
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        for attempt in range(3):
            connection = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                break
            except sqlite3.Error as exc:
                connection.close()
                # After abrupt process termination Windows can briefly fail WAL recovery.
                # Retry only this opening step, never a user transaction or another I/O error.
                if (
                    sys.platform != "win32"
                    or getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_IOERR_TRUNCATE
                    or attempt == 2
                ):
                    raise
                time.sleep(0.05 * (attempt + 1))
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error:
            connection.close()
            raise
        # sqlite-vec is an optional accelerator. Embeddings remain ordinary
        # SQLite BLOBs, so the database stays readable without the extension.
        if importlib.util.find_spec("sqlite_vec") is not None:
            try:
                sqlite_vec = importlib.import_module("sqlite_vec")
                connection.enable_load_extension(True)
                sqlite_vec.load(connection)
            except (ImportError, AttributeError, OSError, sqlite3.Error):
                pass
            finally:
                connection.enable_load_extension(False)
        return connection

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
