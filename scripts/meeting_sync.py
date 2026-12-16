"""Exchange processed meetings and shared voices between libraries through a shared folder."""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from scripts.meeting_package import (
    MissingParent,
    PackageError,
    RevisionConflict,
    _audio_held,
    _head,
    _pilot_tables,
    _receive_revision,
    deliver_package,
    export_meeting,
    import_meeting,
    sweep_deliveries,
    verified_package,
)
from scripts.profile_package import (
    export_profiles,
    import_profile,
    package_state,
    publish_profiles,
    sweep_profile_outbox,
    sweep_received,
)

from local_meeting_ai.config import AppSettings
from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.storage import MeetingStorage
from local_meeting_ai.paths import AppPaths


@dataclass
class SyncResult:
    published: int = 0
    imported: int = 0
    updated: int = 0
    duplicates: int = 0
    offline: bool = False
    waiting: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    profiles_published: int = 0
    profiles_received: int = 0
    homonyms: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class FolderSync:
    """Poll an explicitly selected library and an existing shared directory."""

    def __init__(self, database, storage, exchange, mode, *, group_id=None):
        self.database = database
        self.storage = storage
        self.exchange = Path(exchange).resolve()
        library = storage.paths.root.resolve()
        if library.is_relative_to(self.exchange) or self.exchange.is_relative_to(library):
            raise ValueError("Use a dedicated exchange folder separate from the library")
        if mode not in {"send", "receive", "both"}:
            raise ValueError("Unknown exchange mode")
        self.mode = mode
        self.group_id = group_id
        with database.transaction(immediate=True) as connection:
            _pilot_tables(connection)
        self.outbox = library / "meeting-exchange" / "outbox"
        self.observer = database.connect()
        self.last_version = None
        self.current_packages = {}
        self.received = {}
        self.delivered = {}
        self.profiles_received = {}
        self.profiles_delivered = {}
        self.profiles_dirty = True
        self.outbox_cleanup_pending = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.observer.close()

    def _prepare(self, result):
        version = self.observer.execute("PRAGMA data_version").fetchone()[0]
        if version != self.last_version:
            self._prepare_meetings(result, version)
            self.profiles_dirty = True
        if self.group_id:
            return
        if self.profiles_dirty:
            # Profiles retry on their own so a failing voice never re-exports every meeting.
            _, failures = export_profiles(self.database, self.storage)
            self.outbox_cleanup_pending = True
            for uid, message in failures.items():
                result.errors[f"profile:{uid}"] = message
            self.profiles_dirty = bool(failures)
        if self.outbox_cleanup_pending:
            failures = sweep_profile_outbox(self.database, self.storage)
            self.outbox_cleanup_pending = bool(failures)
            for key, message in failures.items():
                result.errors[f"profile:{key}"] = message

    def _prepare_meetings(self, result, version):
        self.current_packages.clear()
        meetings = self.observer.execute("""
            SELECT m.uuid FROM meetings m
            LEFT JOIN meeting_sync_scope s ON s.uuid=m.uuid
            WHERE s.group_id IS ? AND status='ready' AND EXISTS
            (SELECT 1 FROM transcriptions t WHERE t.meeting_id=m.id
             AND t.is_active=1 AND t.status='completed') ORDER BY m.id
            """, (self.group_id,)).fetchall()
        for row in meetings:
            if self.observer.execute(
                "SELECT 1 FROM sqlite_master WHERE name='meeting_package_audio_holds'"
            ).fetchone() and _audio_held(self.observer, row["uuid"]):
                continue
            try:
                self.current_packages[row["uuid"]] = export_meeting(
                    self.database, self.storage, row["uuid"], self.outbox
                )
            except (PackageError, ValueError, OSError, sqlite3.Error) as exc:
                result.errors[row["uuid"]] = str(exc)
        # A concurrent edit or an export commit will trigger a fresh scan next time.
        if not result.errors:
            self.last_version = version

    @staticmethod
    def _stamp(path):
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns

    def _publish(self, result):
        # An archive may have reached disk just before a rolled-back transaction.
        if not self.observer.execute(
            "SELECT 1 FROM sqlite_master WHERE name='meeting_package_receipts'"
        ).fetchone():
            return
        known = {
            row[0]: row[1]
            for row in self.observer.execute(
                "SELECT r.revision,m.uuid FROM meeting_package_receipts r "
                "JOIN meetings m ON m.id=r.meeting_id "
                "LEFT JOIN meeting_sync_scope s ON s.uuid=m.uuid "
                "WHERE s.group_id IS ? AND m.status='ready' AND m.audio_deleted_at IS NULL",
                (self.group_id,),
            )
        }
        packages = set(self.outbox.glob("*.zip"))
        # File loss does not advance SQLite's data version. Check the last prepared head
        # while online so a missing outbox never triggers a full re-export of the library.
        for uid, source in self.current_packages.items():
            if source in packages or known.get(source.stem) != uid:
                continue
            if (self.exchange / source.name).is_file():
                continue
            try:
                packages.add(export_meeting(self.database, self.storage, uid, self.outbox))
            except (PackageError, ValueError, OSError, sqlite3.Error) as exc:
                result.errors[source.stem] = str(exc)
        for source in sorted(packages):
            if source.stem not in known:
                continue
            target = self.exchange / source.name
            if target.is_file():
                stamp = self._stamp(target)
                if self.delivered.get(source.name) == stamp or verified_package(
                    target, self.storage
                ):
                    self.delivered[source.name] = stamp
                    continue
            with self.database.transaction(immediate=True) as connection:
                _pilot_tables(connection)
                if _audio_held(connection, known[source.stem]):
                    continue
                meeting = connection.execute(
                    "SELECT id FROM meetings WHERE uuid=? AND audio_deleted_at IS NULL",
                    (known[source.stem],),
                ).fetchone()
                if meeting is None:
                    continue
                try:
                    if not verified_package(source, self.storage):
                        raise PackageError("Outbox package failed integrity verification")
                except (PackageError, OSError) as exc:
                    result.errors[source.stem] = str(exc)
                    head = _head(connection, meeting["id"])
                    if head is not None and head["revision"] == source.stem:
                        self.last_version = None
                    continue
                deliver_package(source, self.exchange, create=False, refresh=True)
            self.delivered[source.name] = self._stamp(target)
            result.published += 1

    def _receive(self, result):
        pending = {}
        for path in self.exchange.iterdir():
            if re.fullmatch(r"[a-f0-9]{64}\.zip", path.name) and path.is_file():
                stamp = self._stamp(path)
                if self.received.get(path.name) != stamp:
                    pending[path] = stamp
        while pending:
            waiting = {}
            for path, stamp in sorted(pending.items()):
                try:
                    if self.group_id:
                        status = _receive_revision(
                            self.database, self.storage, path, group_id=self.group_id
                        ).status
                    else:
                        status = import_meeting(self.database, self.storage, path).status
                except MissingParent:
                    waiting[path] = stamp
                except RevisionConflict:
                    result.conflicts.append(path.stem)
                except (PackageError, OSError, sqlite3.Error) as exc:
                    result.errors[path.stem] = str(exc)
                else:
                    self.received[path.name] = stamp
                    if status == "duplicate":
                        result.duplicates += 1
                    elif status == "updated":
                        result.updated += 1
                    else:
                        result.imported += 1
            if len(waiting) == len(pending):
                result.waiting.extend(path.stem for path in waiting)
                break
            pending = waiting

    def _sweep(self, result):
        try:
            failed = sweep_received(self.database, self.storage)
        except (OSError, sqlite3.Error) as exc:
            failed = [str(exc)]
        if failed:
            result.errors["profile-cleanup"] = f"{len(failed)} removed voice files remain"

    def _receive_profiles(self, result):
        folder = self.exchange / "profiles"
        if not folder.is_dir():
            return
        pending = []
        for path in folder.iterdir():
            if not (re.fullmatch(r"[a-f0-9]{64}\.zip", path.name) and path.is_file()):
                continue
            try:
                stamp = self._stamp(path)
            except FileNotFoundError:
                continue
            if self.profiles_received.get(path.name) != stamp:
                # Revocations first, so a re-shared voice never meets its retired copy.
                pending.append((package_state(path) != "revoked", path.name, path, stamp))
        for _, _, path, stamp in sorted(pending):
            try:
                outcome = import_profile(self.database, self.storage, path)
            except FileNotFoundError:
                continue  # The origin withdrew a superseded revision meanwhile.
            except (PackageError, OSError, sqlite3.Error, ValueError, OverflowError) as exc:
                # One bad package must never stop the receiver.
                result.errors[f"profile:{path.stem}"] = str(exc)
                continue
            if outcome.status == "held":
                result.homonyms.append(outcome.uuid)
                continue
            if outcome.status == "conflict":
                result.conflicts.append(f"profile:{outcome.uuid}")
                continue
            self.profiles_received[path.name] = stamp
            if outcome.status in {"imported", "updated", "revoked", "excluded"}:
                result.profiles_received += 1
            if outcome.warning:
                result.warnings.append(f"profile:{outcome.uuid}: {outcome.warning}")

    def _exchange_steps(self, result):
        if self.group_id:
            # Voice consent in the original exchange has no group scope.
            if self.mode in {"send", "both"}:
                result.errors.update(sweep_deliveries(self.exchange))
                self._publish(result)
            if self.mode in {"receive", "both"}:
                self._receive(result)
            return
        if self.mode in {"send", "both"}:
            for folder in (self.exchange, self.exchange / "profiles"):
                result.errors.update(sweep_deliveries(folder))
            self._publish(result)
            result.profiles_published, rebuild, failures = publish_profiles(
                self.database, self.storage, self.exchange, self.profiles_delivered
            )
            for key, message in failures.items():
                result.errors[f"profile:{key}"] = message
            self.profiles_dirty = self.profiles_dirty or rebuild
        if self.mode in {"receive", "both"}:
            self._receive(result)
            self._receive_profiles(result)

    def _go_offline(self, result):
        result.offline = True
        self.delivered.clear()
        self.profiles_delivered.clear()

    def cycle(self):
        result = SyncResult()
        try:
            if self.mode in {"send", "both"}:
                self._prepare(result)
            if self.exchange.is_dir():
                self._exchange_steps(result)
            else:
                self._go_offline(result)
        except (OSError, sqlite3.Error) as exc:
            if self.exchange.is_dir():
                result.errors["exchange"] = str(exc)
            else:
                self._go_offline(result)
        if not self.group_id and self.mode in {"receive", "both"}:
            # Runs offline too: removed voices must not wait for the exchange to return.
            self._sweep(result)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--exchange", type=Path, required=True)
    parser.add_argument("--mode", choices=("send", "receive", "both"), required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be positive and finite")
    settings = AppSettings(
        data_dir=args.library.resolve(), models_dir=args.library.resolve() / "models"
    )
    paths = AppPaths.from_settings(settings)
    if not paths.database.is_file():
        parser.error("Select an existing initialized library")
    previous = None
    try:
        with FolderSync(
            Database(paths.database),
            MeetingStorage(paths, settings.max_upload_bytes),
            args.exchange,
            args.mode,
        ) as sync:
            while True:
                result = sync.cycle()
                report = json.dumps(asdict(result), sort_keys=True)
                if report != previous or args.once:
                    print(report, flush=True)
                if args.once:
                    return int(
                        bool(
                            result.errors
                            or result.conflicts
                            or result.waiting
                            or result.homonyms
                            or result.offline
                        )
                    )
                previous = report
                time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
