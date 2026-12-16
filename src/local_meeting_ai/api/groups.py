"""Opt-in, folder-backed group exchange for the local desktop app."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from local_meeting_ai.bootstrap import Container

logger = logging.getLogger(__name__)


class Folder(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    directory: str = Field(min_length=1, max_length=2048)
    action: Literal["create", "join"]


class Assignment(BaseModel):
    meeting_id: int
    group_id: UUID


def check_request(request: Request) -> None:
    # Only same-origin desktop requests may configure folders or publish data.
    origin = request.headers.get("origin")
    if request.headers.get("x-say2save") != "groups" or (
        origin and origin != str(request.base_url).rstrip("/")
    ):
        raise HTTPException(403, "Solicitud no autorizada")


def exchange_path(directory: Path, uid: str) -> Path:
    path = directory / f"Say2Save-{uid}"
    if directory.resolve(strict=True) != directory or path.resolve(strict=True) != path:
        raise ValueError("La carpeta cambió de ubicación")
    if not path.is_dir() or list(directory.glob("Say2Save-*")) != [path]:
        raise ValueError("La carpeta no identifica un único grupo")
    with (path / "grupo.txt").open("rb") as marker:
        if marker.read(37) != uid.encode("ascii"):
            raise ValueError("La carpeta no corresponde al grupo")
    return path


class GroupSync:
    def __init__(self, container: Container):
        self.container = container
        self.db = container.database
        self.stop = threading.Event()
        self.wakeup = threading.Event()
        self.status: dict[str, str] = {}
        self.thread = threading.Thread(target=self.run, daemon=True, name="group-sync")
        with self.db.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS meeting_sync_groups (
                id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                directory TEXT UNIQUE NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS meeting_sync_scope (
                uuid TEXT PRIMARY KEY, group_id TEXT NOT NULL
            )""")

    def groups(self) -> list[dict]:
        with self.db.read() as db:
            return [dict(row) for row in db.execute("SELECT * FROM meeting_sync_groups")]

    def configure(self, folder: Folder) -> None:
        name = folder.name.strip()
        raw = Path(folder.directory.strip())
        if not raw.is_absolute() or not name:
            raise ValueError("Ingresá un nombre y una ruta absoluta")
        path = raw.resolve(strict=True)
        if not path.is_dir() or path == path.parent:
            raise ValueError("Elegí una carpeta exclusiva para el grupo")
        with self.db.transaction(immediate=True) as db:
            others = [self.container.paths.root.resolve(), self.container.paths.models.resolve()]
            for row in db.execute("SELECT * FROM meeting_sync_groups"):
                if row["name"].casefold() == name.casefold():
                    raise ValueError("Ya existe un grupo con ese nombre")
                others.append(Path(row["directory"]))
            if any(path.is_relative_to(p) or p.is_relative_to(path) for p in others):
                raise ValueError("Usá una carpeta separada de los datos, modelos y grupos")
            if folder.action == "create":
                if any(path.iterdir()):
                    raise ValueError("Para crear un grupo elegí una carpeta vacía")
                uid = str(uuid4())
                exchange = path / f"Say2Save-{uid}"
                exchange.mkdir()
                # Some file providers skip empty directories.
                (exchange / "grupo.txt").write_text(uid, encoding="ascii")
            else:
                entries = list(path.glob("Say2Save-*"))
                if len(entries) != 1:
                    raise ValueError("No se encontró un único grupo en esta carpeta")
                uid = str(UUID(entries[0].name.removeprefix("Say2Save-")))
            exchange_path(path, uid)
            if db.execute("SELECT 1 FROM meeting_sync_groups WHERE id=?", (uid,)).fetchone():
                raise ValueError("Ya pertenecés a ese grupo")
            db.execute(
                "INSERT INTO meeting_sync_groups(id,name,directory) VALUES (?,?,?)",
                (uid, name, str(path)),
            )
        self.wakeup.set()

    def assign(self, assignment: Assignment) -> None:
        uid = str(assignment.group_id)
        with self.db.transaction(immediate=True) as db:
            group = db.execute(
                "SELECT 1 FROM meeting_sync_groups WHERE id=? AND enabled=1", (uid,)
            ).fetchone()
            meeting = db.execute(
                "SELECT uuid FROM meetings WHERE id=? AND audio_deleted_at IS NULL",
                (assignment.meeting_id,),
            ).fetchone()
            if not group or not meeting:
                raise HTTPException(409, "El grupo o la reunión no están disponibles")
            if db.execute(
                "SELECT 1 FROM meeting_sync_scope WHERE uuid=?", (meeting[0],)
            ).fetchone():
                raise HTTPException(409, "La reunión ya está vinculada a un grupo")
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='meeting_package_receipts'"
                ).fetchone()
                and db.execute(
                    "SELECT 1 FROM meeting_package_receipts WHERE meeting_id=?",
                    (assignment.meeting_id,),
                ).fetchone()
            ):
                raise HTTPException(409, "Esta reunión ya tiene un historial de intercambio previo")
            db.execute("INSERT INTO meeting_sync_scope VALUES (?,?)", (meeting[0], uid))
        self.status[uid] = "waiting"
        self.wakeup.set()

    def run(self) -> None:
        workers = {}
        try:
            while not self.stop.is_set():
                self.wakeup.clear()
                if self.stop.is_set():
                    break
                try:
                    groups = self.groups()
                    if not groups:
                        self.wakeup.wait()
                        continue
                except Exception:
                    logger.exception("No se pudo consultar la configuración de grupos")
                    groups = []
                for group in groups:
                    if self.stop.is_set():
                        break
                    uid = group["id"]
                    if not group["enabled"]:
                        if uid in workers:
                            workers.pop(uid).__exit__()
                        continue
                    try:
                        from scripts.meeting_sync import FolderSync

                        path = exchange_path(Path(group["directory"]), uid)
                        if uid not in workers:
                            workers[uid] = FolderSync(
                                self.db, self.container.storage, path, "both", group_id=uid
                            )
                        result = workers[uid].cycle()
                        self.status[uid] = (
                            "offline"
                            if result.offline
                            else "conflict"
                            if result.conflicts
                            else "error"
                            if result.errors
                            else "waiting"
                            if result.waiting
                            else "ok"
                        )
                    except OSError:
                        self.status[uid] = "offline"
                    except Exception:
                        logger.exception("No se pudo sincronizar el grupo")
                        self.status[uid] = "error"
                self.wakeup.wait(10)
        finally:
            for worker in workers.values():
                worker.__exit__()

    def shutdown(self) -> None:
        self.stop.set()
        self.wakeup.set()
        self.thread.join()


def register_groups(app: FastAPI, sync: GroupSync) -> None:
    @app.get("/api/groups")
    def groups() -> dict:
        result = sync.groups()
        for row in result:
            row["status"] = sync.status.get(row["id"], "waiting") if row["enabled"] else "paused"
        with sync.db.read() as db:
            assigned = dict(
                db.execute(
                    "SELECT m.id,s.group_id FROM meetings m "
                    "JOIN meeting_sync_scope s ON m.uuid=s.uuid"
                )
            )
        return {"groups": result, "assigned": assigned}

    @app.post("/api/groups")
    def configure(request: Request, folder: Folder) -> None:
        check_request(request)
        try:
            sync.configure(folder)
        except OSError as error:
            raise HTTPException(400, "No se pudo acceder a la carpeta compartida") from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/groups/share")
    def share(request: Request, assignment: Assignment) -> None:
        check_request(request)
        sync.assign(assignment)

    @app.put("/api/groups/{uid}")
    def toggle(request: Request, uid: UUID, enabled: bool) -> None:
        check_request(request)
        with sync.db.transaction(immediate=True) as db:
            db.execute("UPDATE meeting_sync_groups SET enabled=? WHERE id=?", (enabled, str(uid)))
        sync.status.pop(str(uid), None)
        sync.wakeup.set()
