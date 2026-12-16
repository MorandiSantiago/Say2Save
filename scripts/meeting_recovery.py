"""Inspect the recovery window, suspend historical audio, or restore from a local authority."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import zlib
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from scripts.meeting_package import (
    PackageError,
    _read_manifest,
    hold_historical_audio,
    restore_current_meeting,
)

from local_meeting_ai.config import AppSettings
from local_meeting_ai.infrastructure.database.connection import Database
from local_meeting_ai.infrastructure.storage import MeetingStorage
from local_meeting_ai.paths import AppPaths

RECOVERY_WINDOW = timedelta(days=30)


def recovery_status(database, uid, *, now=None):
    now = now or datetime.now(UTC)
    with database.read() as connection:
        connection.execute("BEGIN")
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        held = (
            "meeting_package_audio_holds" in tables
            and connection.execute(
                "SELECT 1 FROM meeting_package_audio_holds WHERE uuid=?", (uid,)
            ).fetchone()
            is not None
        )
        confirmation = None
        if "meeting_package_confirmations" in tables:
            confirmation = connection.execute(
                "SELECT c.confirmed_at FROM meeting_package_confirmations c "
                "JOIN meetings m ON m.id=c.meeting_id WHERE m.uuid=?",
                (uid,),
            ).fetchone()
    deadline = None
    status = "unknown"
    if confirmation:
        confirmed = datetime.fromisoformat(confirmation[0]).replace(tzinfo=UTC)
        deadline = confirmed + RECOVERY_WINDOW
        if now >= confirmed:
            status = "incremental" if now <= deadline else "verify_current_source"
    return {
        "status": "historical_audio_suspended" if held else status,
        "confirmed_at": confirmation[0] if confirmation else None,
        "recover_incrementally_until": deadline.isoformat() if deadline else None,
    }


def library(root):
    root = root.resolve()
    settings = AppSettings(data_dir=root, models_dir=root / "models")
    paths = AppPaths.from_settings(settings)
    if not paths.database.is_file():
        raise PackageError("Select an initialized library")
    return Database(paths.database), MeetingStorage(paths, settings.max_upload_bytes)


def purge_archives(peers, exchange, uid):
    """Maintenance of a stopped, explicitly enumerated exchange. Preserve each manifest."""
    exchange = exchange.resolve()
    roots = [storage.paths.root.resolve() for _, storage in peers]
    if (
        not peers
        or len(roots) != len(set(roots))
        or any(exchange.is_relative_to(root) or root.is_relative_to(exchange) for root in roots)
    ):
        raise PackageError("Use distinct libraries and a separate exchange folder")
    if not exchange.is_dir():
        raise PackageError("Exchange offline; historical erasure is pending")
    if any(recovery_status(db, uid)["status"] != "historical_audio_suspended" for db, _ in peers):
        raise PackageError("Register the historical audio hold in every listed library first")
    replaced = 0
    pending = 0
    for folder in [*(root / "meeting-exchange" / "outbox" for root in roots), exchange]:
        if folder.resolve() != folder:
            raise PackageError("A managed archive directory is redirected")
        if not folder.exists() and folder != exchange:
            continue
        for package in folder.iterdir():
            if package.suffix == ".partial":
                pending += 1
            if not re.fullmatch(r"[a-f0-9]{64}\.zip", package.name):
                continue
            if package.is_symlink() or not package.is_file():
                pending += 1
                continue
            try:
                with ZipFile(package) as archive:
                    manifest, _, media = _read_manifest(archive, package, peers[0][1])
                    if manifest.meeting.uuid != uid or not media:
                        continue
                    payload = archive.read("manifest.json")
            except (PackageError, BadZipFile, RuntimeError, EOFError, zlib.error):
                pending += 1
                continue
            target = package.with_suffix(".manifest.json")
            if target.is_symlink():
                raise PackageError("Preserved manifest is redirected; archive retained")
            if target.exists():
                if target.read_bytes() != payload:
                    raise PackageError("Preserved manifest differs; archive retained")
            else:
                with NamedTemporaryFile(dir=folder, suffix=".partial", delete=False) as stream:
                    tmp = Path(stream.name)
                try:
                    with tmp.open("wb") as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
                    tmp.replace(target)
                finally:
                    tmp.unlink(missing_ok=True)
            package.unlink()
            replaced += 1
    return {"archives_replaced": replaced, "unclassified_files": pending}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "hold-audio", "restore-current", "purge-archives"):
        command = commands.add_parser(name)
        command.add_argument(
            "--library",
            required=True,
            type=Path,
            action="append" if name == "purge-archives" else "store",
        )
        command.add_argument("--meeting", required=True, type=UUID)
        if name == "restore-current":
            command.add_argument("--source-library", required=True, type=Path)
        if name == "purge-archives":
            command.add_argument("--exchange", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        uid = str(args.meeting)
        if args.action == "purge-archives":
            result = purge_archives([library(root) for root in args.library], args.exchange, uid)
        else:
            db, storage = library(args.library)
            if args.action == "restore-current":
                result = asdict(
                    restore_current_meeting(*library(args.source_library), db, storage, uid)
                )
            else:
                if args.action == "hold-audio":
                    hold_historical_audio(db, uid)
                result = recovery_status(db, uid)
    except (OSError, PackageError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result))
    return int(bool(result.get("unclassified_files")))


if __name__ == "__main__":
    raise SystemExit(main())
