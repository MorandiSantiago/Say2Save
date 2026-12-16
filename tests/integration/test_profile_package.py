"""Single-PC exchange of consented voice profiles between isolated libraries."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import wave
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from scripts import meeting_sync
from scripts import profile_package as profiles
from scripts.meeting_package import PackageError
from scripts.meeting_sync import FolderSync
from test_meeting_package import seed_meeting

from local_meeting_ai.adapters.diarization.profile_matching import (
    SherpaOnnxSpeakerProfileMatcher,
)
from local_meeting_ai.api.app import create_app
from local_meeting_ai.config import AppSettings
from local_meeting_ai.domain.entities import DiarizationSegment
from local_meeting_ai.infrastructure.voiceprint_cache import voiceprint_cache_path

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


def write_wav(path, seed, seconds=2, channels=1):
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(RATE)
        frames = b"".join(struct.pack("<h", (seed * 37 + i) % 2000) for i in range(RATE))
        audio.writeframes(frames * seconds * channels)


def add_voice(client, name, seed):
    c = client.app.state.container
    profile = c.speaker_profiles.create(name=name, sample_path=None, allow_homonym=True)
    path = c.storage.speaker_profile_path(profile.id)
    write_wav(path, seed)
    return c.speaker_profiles.update(profile.id, sample_path=str(path))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def voices(client):
    return {p.name: p for p in client.app.state.container.speaker_profiles.list()}


def received(client, uid):
    with client.app.state.container.database.read() as connection:
        row = connection.execute(
            "SELECT * FROM profile_package_received WHERE uuid=?", (uid,)
        ).fetchone()
    return dict(row) if row else None


@pytest.fixture
def pair(tmp_path):
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    with client_for(tmp_path / "A") as a, client_for(tmp_path / "B") as b:
        ca, cb = a.app.state.container, b.app.state.container
        with (
            FolderSync(ca.database, ca.storage, exchange, "send") as sender,
            FolderSync(cb.database, cb.storage, exchange, "receive") as receiver,
        ):
            yield a, b, sender, receiver, exchange


def share(client, profile, consent=True):
    database = client.app.state.container.database
    return profiles.share_profile(database, profile.id, consent_confirmed=consent)


def exchanged(exchange):
    return sorted((exchange / "profiles").glob("*.zip"))


def decide(client, uid, decision):
    database = client.app.state.container.database
    (held,) = [p for p in profiles.profile_status(database)["pending"] if p["uuid"] == uid]
    profiles.resolve_homonym(database, uid, decision, held["revision"])


def test_shared_voice_round_trip(pair):
    a, b, sender, receiver, exchange = pair
    ana = add_voice(a, "Ana Pérez", 1)
    add_voice(a, "Beto", 2)
    with pytest.raises(PackageError):
        share(a, ana, consent=False)
    uid = share(a, ana)
    assert share(a, ana) == uid

    sent = sender.cycle()
    assert sent.profiles_published == 1 and not sent.errors
    got = receiver.cycle()
    assert got.profiles_received == 1 and not got.errors and not got.warnings
    copy = voices(b)
    assert set(copy) == {"Ana Pérez"}
    assert digest(copy["Ana Pérez"].sample_path) == digest(ana.sample_path)
    response = b.get(f"/api/speaker-profiles/{copy['Ana Pérez'].id}/audio")
    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == digest(ana.sample_path)
    assert received(b, uid)["state"] == "active"

    (package,) = exchanged(exchange)
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["name"] == "Ana Pérez" and manifest["sequence"] == 1
    assert manifest["recognizer_hint"] == "nemo-titanet"
    assert set(manifest) >= {"origin", "consent", "sample"}
    assert "profile_id" not in json.dumps(manifest)

    assert sender.cycle().profiles_published == 0
    assert receiver.cycle().profiles_received == 0
    cb = b.app.state.container
    with FolderSync(cb.database, cb.storage, exchange, "receive") as fresh:
        assert fresh.cycle().profiles_received == 0
    assert len(voices(b)) == 1


def test_receiver_imports_audio_and_warns_when_recognizers_differ(pair):
    a, b, sender, receiver, _ = pair
    setting = b.put("/api/settings", json={"voice_recognition_model": "3d-speaker"})
    assert setting.status_code == 200
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    assert sender.cycle().profiles_published == 1

    result = receiver.cycle()
    assert result.profiles_received == 1 and not result.errors
    assert result.warnings == [
        f"profile:{uid}: Origin recognizer nemo-titanet differs from local 3d-speaker"
    ]
    assert digest(voices(b)["Ana"].sample_path) == digest(ana.sample_path)


def test_own_packages_are_not_imported_back(pair):
    a, _, _, _, exchange = pair
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    ca = a.app.state.container
    with FolderSync(ca.database, ca.storage, exchange, "both") as both:
        first = both.cycle()
        assert first.profiles_published == 1 and first.profiles_received == 0
        assert both.cycle().profiles_received == 0
    assert len(voices(a)) == 1


def test_received_voice_cannot_be_reshared(pair):
    a, b, sender, receiver, _ = pair
    share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    receiver.cycle()
    with pytest.raises(PackageError, match="registered"):
        share(b, voices(b)["Ana"])


def test_rename_reaches_late_receiver_and_revocation_removes_audio(pair):
    a, b, sender, receiver, exchange = pair
    ca, cb = a.app.state.container, b.app.state.container
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    assert sender.cycle().profiles_published == 1
    ca.speaker_profiles.update(ana.id, name="Ana María")
    assert sender.cycle().profiles_published == 1
    (head,) = exchanged(exchange)
    assert json.loads(ZipFile(head).read("manifest.json"))["sequence"] == 2

    # B joins after the rename and only ever sees the current snapshot.
    assert receiver.cycle().profiles_received == 1
    voice = voices(b)["Ana María"]
    cache = voiceprint_cache_path(Path(voice.sample_path))
    cache.write_text("{}", encoding="utf-8")
    meeting = seed_meeting(b, "Con Ana")
    version = cb.transcriptions.active_for_meeting(meeting.id)
    speaker = cb.transcriptions.speakers_for_transcription(version.id)[0]
    cb.speaker_profiles.set_speaker_identity(version.id, speaker.id, voice.id)

    ca.speaker_profiles.update(ana.id, name="Ana M.")
    sender.cycle()
    assert receiver.cycle().profiles_received == 1
    renamed = voices(b)["Ana M."]
    assert renamed.id == voice.id and cache.is_file()

    assert profiles.withdraw_profile(ca.database, ana.id) == [uid]
    assert sender.cycle().profiles_published == 1
    (revocation,) = exchanged(exchange)
    with ZipFile(revocation) as archive:
        assert archive.namelist() == ["manifest.json"]
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["state"] == "revoked" and "name" not in manifest
    assert not list((ca.storage.paths.root / "profile-exchange" / "outbox").glob("*.zip"))[1:]

    assert receiver.cycle().profiles_received == 1
    assert voices(b) == {}
    assert not Path(voice.sample_path).exists() and not cache.exists()
    kept = cb.transcriptions.get_speaker(speaker.id)
    assert kept.profile_id is None and kept.display_name == "Ana María"
    assert received(b, uid)["state"] == "revoked"
    assert voices(a)["Ana M."].id == ana.id  # The origin keeps its own voice.

    # Sharing again starts a new identity with fresh consent.
    second = share(a, voices(a)["Ana M."])
    assert second != uid
    sender.cycle()
    assert receiver.cycle().profiles_received == 1
    assert set(voices(b)) == {"Ana M."}


def test_deleting_shared_voice_at_origin_revokes_it(pair):
    a, b, sender, receiver, _ = pair
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    sender.cycle()
    receiver.cycle()
    a.app.state.container.speaker_service.delete_profile(ana.id)
    assert sender.cycle().profiles_published == 1
    receiver.cycle()
    assert voices(b) == {}


def test_withdrawal_before_publication_sends_nothing(pair):
    a, _, sender, _, exchange = pair
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    profiles.withdraw_profile(a.app.state.container.database, ana.id)
    for _ in range(3):  # The closed share must stay quiet on later cycles too.
        result = sender.cycle()
        assert result.profiles_published == 0 and not result.errors
    assert not (exchange / "profiles").exists() or not exchanged(exchange)


@pytest.mark.parametrize("decision", ["keep-both", "discard", "replace-local"])
def test_homonym_waits_for_operator(pair, decision):
    a, b, sender, receiver, _ = pair
    cb = b.app.state.container
    local = add_voice(b, "ana pérez", 9)
    meeting = seed_meeting(b, "Local")
    version = cb.transcriptions.active_for_meeting(meeting.id)
    speaker = cb.transcriptions.speakers_for_transcription(version.id)[0]
    cb.speaker_profiles.set_speaker_identity(version.id, speaker.id, local.id)
    ana = add_voice(a, "Ana Pérez", 1)
    uid = share(a, ana)
    sender.cycle()

    for _ in range(2):
        held = receiver.cycle()
        assert held.homonyms == [uid] and held.profiles_received == 0
    assert list(voices(b)) == ["ana pérez"]
    with pytest.raises(PackageError):
        profiles.resolve_homonym(cb.database, uid, "merge", "0" * 64)

    decide(b, uid, decision)
    done = receiver.cycle()
    assert not done.homonyms and not done.errors and done.profiles_received == 1
    names = sorted(voices(b))
    if decision == "keep-both":
        assert names == ["Ana Pérez", "ana pérez"]
    elif decision == "discard":
        assert names == ["ana pérez"] and received(b, uid)["state"] == "excluded"
        a.app.state.container.speaker_profiles.update(ana.id, name="Ana P.")
        sender.cycle()
        receiver.cycle()
        assert sorted(voices(b)) == ["ana pérez"]
    else:
        assert names == ["Ana Pérez"]
        assert not Path(local.sample_path).exists()
        moved = cb.transcriptions.get_speaker(speaker.id)
        assert moved.profile_id == voices(b)["Ana Pérez"].id
    assert profiles.profile_status(cb.database)["pending"] == []


def test_local_changes_in_receiver_are_respected(pair):
    a, b, sender, receiver, _ = pair
    ca, cb = a.app.state.container, b.app.state.container
    ana, beto = add_voice(a, "Ana", 1), add_voice(a, "Beto", 2)
    ana_uid, beto_uid = share(a, ana), share(a, beto)
    sender.cycle()
    receiver.cycle()

    cb.speaker_service.delete_profile(voices(b)["Ana"].id)
    cb.speaker_profiles.update(voices(b)["Beto"].id, name="Roberto")
    ca.speaker_profiles.update(ana.id, name="Ana 2")
    ca.speaker_profiles.update(beto.id, name="Beto 2")
    sender.cycle()
    result = receiver.cycle()
    assert result.conflicts == [f"profile:{beto_uid}"]
    assert received(b, ana_uid)["state"] == "excluded"
    assert sorted(voices(b)) == ["Roberto"]

    cb.speaker_profiles.update(voices(b)["Roberto"].id, name="Beto")
    result = receiver.cycle()
    assert not result.conflicts and sorted(voices(b)) == ["Beto 2"]


def forged(package, folder, **changes):
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        media = {n: archive.read(n) for n in archive.namelist() if n.startswith("media/")}
    manifest.update(changes.pop("manifest", {}))
    payload = json.dumps(manifest).encode()
    target = folder / f"{hashlib.sha256(payload).hexdigest()}.zip"
    with ZipFile(target, "w") as archive:
        archive.writestr("manifest.json", payload)
        for name, data in changes.pop("media", media).items():
            archive.writestr(name, data)
    return target


def test_receiver_rejects_invalid_or_foreign_packages(pair, tmp_path):
    a, b, sender, receiver, exchange = pair
    cb = b.app.state.container
    share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    (package,) = exchanged(exchange)
    bad = tmp_path / "bad"
    bad.mkdir()
    name = next(n for n in ZipFile(package).namelist() if n.startswith("media/"))
    original = ZipFile(package).read(name)
    altered = forged(package, bad, media={name: original[:-2] + b"\x01\x02"})
    extra = forged(package, bad, media={name: original, "notes.txt": b"x"})
    for candidate in (altered, extra):
        with pytest.raises(PackageError):
            profiles.import_profile(cb.database, cb.storage, candidate)
    renamed = bad / ("0" * 64 + ".zip")
    renamed.write_bytes(package.read_bytes())
    with pytest.raises(PackageError, match="SHA-256"):
        profiles.import_profile(cb.database, cb.storage, renamed)
    assert voices(b) == {}
    assert not list((cb.storage.paths.root / "speaker_profiles").glob("*.partial"))

    receiver.cycle()
    uid = next(iter(profiles.profile_status(cb.database)["received"]))["uuid"]
    foreign = forged(
        package,
        bad,
        manifest={
            "origin": "00000000-0000-4000-8000-000000000000",
            "sequence": 9,
            "parent_revision": "f" * 64,
        },
    )
    outcome = profiles.import_profile(cb.database, cb.storage, foreign)
    assert (outcome.status, outcome.uuid) == ("conflict", uid)
    assert list(voices(b)) == ["Ana"]


def test_origin_rejects_samples_outside_the_contract(pair):
    a, _, sender, _, _ = pair
    ana = add_voice(a, "Ana", 1)
    write_wav(Path(ana.sample_path), 1, channels=2)
    uid = share(a, ana)
    result = sender.cycle()
    assert "16 kHz mono" in result.errors[f"profile:{uid}"]
    assert result.profiles_published == 0


def test_shares_wait_for_a_disconnected_exchange(pair):
    a, b, sender, receiver, exchange = pair
    exchange.rmdir()
    share(a, add_voice(a, "Ana", 1))
    assert sender.cycle().offline and not exchange.exists()
    exchange.mkdir()
    assert sender.cycle().profiles_published == 1
    assert receiver.cycle().profiles_received == 1
    assert list(voices(b)) == ["Ana"]


def outbox(client):
    return client.app.state.container.storage.paths.root / "profile-exchange" / "outbox"


def pending(client):
    return profiles.profile_status(client.app.state.container.database)["pending"]


def wav_bytes(channels=1, rate=RATE, seconds=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b"\x01\x00" * rate * seconds * channels)
    return buffer.getvalue()


def with_chunk(data, tag, body):
    body += b"\x00" * (len(body) % 2)
    data = data + tag + len(body).to_bytes(4, "little") + body
    return data[:4] + (len(data) - 8).to_bytes(4, "little") + data[8:]


def raw_package(folder, payload, media=None):
    target = folder / f"{hashlib.sha256(payload).hexdigest()}.zip"
    with ZipFile(target, "w") as archive:
        archive.writestr("manifest.json", payload)
        for name, data in (media or {}).items():
            archive.writestr(name, data)
    return target


def with_sample(package, folder, audio, duration_ms=1000):
    manifest = json.loads(ZipFile(package).read("manifest.json"))
    sha = hashlib.sha256(audio).hexdigest()
    manifest["sample"] = {
        "sha256": sha,
        "size": len(audio),
        "duration_ms": duration_ms,
        "sample_rate": RATE,
        "channels": 1,
    }
    return raw_package(folder, json.dumps(manifest).encode(), {f"media/{sha}": audio})


def test_receiver_rejects_samples_and_manifests_outside_the_contract(pair, tmp_path):
    a, b, sender, receiver, exchange = pair
    cb = b.app.state.container
    share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    (package,) = exchanged(exchange)
    manifest = json.loads(ZipFile(package).read("manifest.json"))
    media = {n: ZipFile(package).read(n) for n in ZipFile(package).namelist() if "/" in n}
    bad = tmp_path / "bad"
    bad.mkdir()
    revoked = {
        k: v
        for k, v in manifest.items()
        if k not in {"name", "consent", "sample", "recognizer_hint"}
    }
    candidates = {
        "stereo": with_sample(package, bad, wav_bytes(channels=2), duration_ms=1000),
        "8 kHz": with_sample(package, bad, wav_bytes(rate=8000), duration_ms=2000),
        "duration": with_sample(package, bad, wav_bytes(), duration_ms=900),
        "metadata": with_sample(package, bad, with_chunk(wav_bytes(), b"LIST", b"INFOx")),
        "duplicate key": raw_package(
            bad, json.dumps(manifest).encode()[:-1] + b', "name": "Otra"}', media
        ),
        "extra field": raw_package(bad, json.dumps({**manifest, "extra": 1}).encode(), media),
        "oversized": raw_package(
            bad, json.dumps(manifest).encode() + b" " * profiles.MAX_MANIFEST, media
        ),
        "named revocation": raw_package(
            bad, json.dumps({**revoked, "state": "revoked", "name": "Ana"}).encode()
        ),
        "overflow": raw_package(
            bad,
            json.dumps(
                {**revoked, "state": "revoked", "sequence": 2**63, "parent_revision": "0" * 64}
            ).encode(),
        ),
    }
    for case, candidate in candidates.items():
        with pytest.raises(PackageError):
            profiles.import_profile(cb.database, cb.storage, candidate)
            pytest.fail(case)
    folder = cb.storage.paths.root / "speaker_profiles"
    assert voices(b) == {} and not list(folder.glob("*.partial"))

    # A forged package in the exchange is reported and never stops the receiver.
    shutil.copy(candidates["overflow"], exchange / "profiles")
    result = receiver.cycle()
    assert f"profile:{candidates['overflow'].stem}" in result.errors
    assert result.profiles_received == 1 and list(voices(b)) == ["Ana"]


def test_only_canonical_audio_leaves_the_origin(pair):
    a, b, sender, receiver, exchange = pair
    ana = add_voice(a, "Ana", 1)
    path = Path(ana.sample_path)
    with wave.open(str(path)) as audio:
        frames = audio.readframes(audio.getnframes())
    path.write_bytes(
        with_chunk(path.read_bytes(), b"LIST", b"INFOINAM\x10\x00\x00\x00Reunion secreta")
    )
    share(a, ana)
    sender.cycle()
    assert receiver.cycle().profiles_received == 1
    (package,) = exchanged(exchange)
    assert b"secreta" not in package.read_bytes()
    copy = Path(voices(b)["Ana"].sample_path)
    assert b"LIST" not in copy.read_bytes()
    with wave.open(str(copy)) as audio:
        assert audio.readframes(audio.getnframes()) == frames
    assert not list(outbox(a).glob("*.partial"))


def test_older_revision_arriving_late_is_stale(pair, tmp_path):
    a, b, sender, receiver, exchange = pair
    ca, cb = a.app.state.container, b.app.state.container
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    sender.cycle()
    (first,) = exchanged(exchange)
    old = Path(shutil.copy(first, tmp_path / first.name))
    ca.speaker_profiles.update(ana.id, name="Ana María")
    sender.cycle()
    receiver.cycle()
    assert profiles.import_profile(cb.database, cb.storage, old).status == "stale"
    assert list(voices(b)) == ["Ana María"]


def test_decision_covers_only_the_revision_the_operator_saw(pair):
    a, b, sender, receiver, _ = pair
    cb = b.app.state.container
    add_voice(b, "ana pérez", 8)
    beto = add_voice(b, "beto", 9)
    ana = add_voice(a, "Ana Pérez", 1)
    uid = share(a, ana)
    sender.cycle()
    assert receiver.cycle().homonyms == [uid]
    (held,) = pending(b)
    with pytest.raises(PackageError, match="changed"):
        profiles.resolve_homonym(cb.database, uid, "replace-local", "0" * 64)
    with pytest.raises(SystemExit):  # The CLI never decides without the revision shown.
        profiles.main(
            [
                *("--library", str(cb.storage.paths.root), "resolve", "--uuid", uid),
                *("--decision", "replace-local"),
            ]
        )
    profiles.resolve_homonym(cb.database, uid, "replace-local", held["revision"])

    # The origin renames the voice before B applies the decision.
    a.app.state.container.speaker_profiles.update(ana.id, name="Beto")
    sender.cycle()
    result = receiver.cycle()
    assert result.homonyms == [uid] and not result.errors
    assert sorted(voices(b)) == ["ana pérez", "beto"] and Path(beto.sample_path).exists()
    (again,) = pending(b)
    assert again["decision"] is None and again["name"] == "Beto"
    assert again["revision"] != held["revision"]


def test_replace_local_needs_a_single_local_homonym(pair):
    a, b, sender, receiver, _ = pair
    add_voice(b, "Ana", 8)
    add_voice(b, "ana", 9)
    uid = share(a, add_voice(a, "ANA", 1))
    sender.cycle()
    receiver.cycle()
    decide(b, uid, "replace-local")
    result = receiver.cycle()
    assert any("exactly one" in message for message in result.errors.values())
    assert sorted(voices(b)) == ["Ana", "ana"]
    decide(b, uid, "keep-both")
    assert receiver.cycle().profiles_received == 1
    assert sorted(voices(b)) == ["ANA", "Ana", "ana"]


def test_revocation_clears_a_held_homonym(pair):
    a, b, sender, receiver, _ = pair
    local = add_voice(b, "Ana", 9)
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    sender.cycle()
    assert receiver.cycle().homonyms == [uid]
    profiles.withdraw_profile(a.app.state.container.database, ana.id)
    sender.cycle()
    result = receiver.cycle()
    assert not result.homonyms and result.profiles_received == 1
    assert voices(b)["Ana"].id == local.id and pending(b) == []
    assert received(b, uid)["state"] == "revoked"


def test_discard_of_a_held_rename_drops_the_received_voice(pair):
    a, b, sender, receiver, _ = pair
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    sender.cycle()
    receiver.cycle()
    sample = Path(voices(b)["Ana"].sample_path)
    add_voice(b, "Beto", 9)
    a.app.state.container.speaker_profiles.update(ana.id, name="Beto")
    sender.cycle()
    assert receiver.cycle().homonyms == [uid]
    decide(b, uid, "discard")
    receiver.cycle()
    assert list(voices(b)) == ["Beto"] and received(b, uid)["state"] == "excluded"
    assert not sample.exists()


def test_receiver_applies_revocation_alongside_invalid_manifest(pair):
    a, b, sender, receiver, exchange = pair
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    sender.cycle()
    receiver.cycle()
    sample = Path(voices(b)["Ana"].sample_path)
    profiles.withdraw_profile(a.app.state.container.database, ana.id)
    assert sender.cycle().profiles_published == 1
    invalid = raw_package(exchange / "profiles", b'{"state":[]}')

    result = receiver.cycle()
    assert set(result.errors) == {f"profile:{invalid.stem}"}
    assert result.profiles_received == 1 and received(b, uid)["state"] == "revoked"
    assert not voices(b) and not sample.exists()


def test_revocation_is_applied_before_a_new_share(pair):
    a, b, sender, receiver, _ = pair
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    sender.cycle()
    receiver.cycle()
    profiles.withdraw_profile(a.app.state.container.database, ana.id)
    second = share(a, ana)
    sender.cycle()
    result = receiver.cycle()
    assert not result.homonyms and result.profiles_received == 2
    assert list(voices(b)) == ["Ana"] and received(b, second)["state"] == "active"


def test_failed_import_leaves_no_rows_or_files(pair, monkeypatch):
    a, b, sender, receiver, exchange = pair
    cb = b.app.state.container
    share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    (package,) = exchanged(exchange)
    folder = cb.storage.paths.root / "speaker_profiles"

    def broken_move(*_):
        raise OSError("disk full")

    def broken_commit(*_):
        raise sqlite3.OperationalError("database is locked")

    for target, error in (("os.replace", OSError), ("_recognizer", sqlite3.Error)):
        with monkeypatch.context() as patch:
            if target == "os.replace":
                patch.setattr(profiles.os, "replace", broken_move)
            else:
                patch.setattr(profiles, "_recognizer", broken_commit)
            with pytest.raises(error):
                profiles.import_profile(cb.database, cb.storage, package)
        assert voices(b) == {} and profiles.profile_status(cb.database)["received"] == []
        assert not list(folder.glob("received-*")) and not list(folder.glob("*.partial"))
    assert receiver.cycle().profiles_received == 1


def test_failing_voice_does_not_reexport_meetings(pair, monkeypatch):
    a, _, sender, _, _ = pair
    seed_meeting(a, "Reunión")
    ana = add_voice(a, "Ana", 1)
    write_wav(Path(ana.sample_path), 1, channels=2)
    uid = share(a, ana)
    calls = []
    real = meeting_sync.export_meeting
    monkeypatch.setattr(
        meeting_sync, "export_meeting", lambda *args: calls.append(args) or real(*args)
    )
    sender.cycle()
    sender.cycle()
    assert calls
    calls.clear()
    result = sender.cycle()
    assert f"profile:{uid}" in result.errors and calls == []


def test_outbox_drops_superseded_audio_while_offline(pair):
    a, _, sender, _, exchange = pair
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    sender.cycle()
    shutil.rmtree(exchange)
    a.app.state.container.speaker_service.delete_profile(ana.id)
    assert sender.cycle().offline
    (package,) = outbox(a).glob("*.zip")
    assert ZipFile(package).namelist() == ["manifest.json"]


def test_lost_current_package_is_rebuilt(pair):
    a, _, sender, receiver, exchange = pair
    share(a, add_voice(a, "Ana", 1))
    for _ in range(3):
        sender.cycle()  # Settle, so no pending SQLite change triggers the rebuild.
    (package,) = exchanged(exchange)
    package.unlink()
    (outbox(a) / package.name).unlink()
    sender.cycle()
    sender.cycle()
    assert exchanged(exchange) == [package]
    assert receiver.cycle().profiles_received == 1


def test_receiver_retries_removal_of_revoked_audio(pair, monkeypatch):
    a, b, sender, receiver, exchange = pair
    cb = b.app.state.container
    ana = add_voice(a, "Ana", 1)
    share(a, ana)
    sender.cycle()
    receiver.cycle()
    sample = Path(voices(b)["Ana"].sample_path)
    profiles.withdraw_profile(a.app.state.container.database, ana.id)
    sender.cycle()
    real = Path.unlink

    def locked(self, *args, **kwargs):
        if self.name == sample.name:
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", locked)
        first = receiver.cycle()
    assert first.profiles_received == 1 and "profile-cleanup" in first.errors
    assert voices(b) == {} and sample.exists()
    assert profiles.profile_status(cb.database)["cleanup"] == [{"path": sample.name}]

    shutil.rmtree(exchange)  # The retry does not wait for the exchange.
    retry = receiver.cycle()
    assert retry.offline and "profile-cleanup" not in retry.errors
    assert not sample.exists() and profiles.profile_status(cb.database)["cleanup"] == []


def test_receiver_sweeps_interrupted_imports(pair):
    _, b, _, receiver, _ = pair
    local = add_voice(b, "Local", 3)
    folder = b.app.state.container.storage.paths.root / "speaker_profiles"
    leftovers = [
        folder / f"{profiles.STAGE_PREFIX}x.partial",
        folder / f"received-{'0' * 36}-{'0' * 16}.wav",
    ]
    for path in leftovers:
        path.write_bytes(b"x")
    receiver.cycle()
    assert not any(path.exists() for path in leftovers)
    assert Path(local.sample_path).exists()


def unlocked(database):
    probe = database.connect()
    try:
        probe.execute("PRAGMA busy_timeout = 0")
        probe.execute("BEGIN IMMEDIATE")
        probe.execute("ROLLBACK")
    finally:
        probe.close()


def test_samples_are_copied_without_the_write_lock(pair, monkeypatch):
    a, b, sender, receiver, _ = pair
    ca, cb = a.app.state.container, b.app.state.container
    copy, stage = profiles._canonical_copy, profiles._stage_sample

    def checked_copy(*args):
        unlocked(ca.database)
        return copy(*args)

    def checked_stage(*args):
        unlocked(cb.database)
        return stage(*args)

    build = profiles._build

    def checked_build(*args):
        unlocked(ca.database)
        return build(*args)

    monkeypatch.setattr(profiles, "_canonical_copy", checked_copy)
    monkeypatch.setattr(profiles, "_stage_sample", checked_stage)
    monkeypatch.setattr(profiles, "_build", checked_build)
    share(a, add_voice(a, "Ana", 1))
    sent = sender.cycle()
    assert sent.profiles_published == 1 and not sent.errors
    got = receiver.cycle()
    assert got.profiles_received == 1 and not got.errors


def test_second_pass_that_no_longer_stores_leaves_no_copy(pair, monkeypatch):
    a, b, sender, receiver, _ = pair
    folder = b.app.state.container.storage.paths.root / "speaker_profiles"
    uid = share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    stage = profiles._stage_sample

    def homonym_appears(*args):
        staged = stage(*args)
        add_voice(b, "Ana", 9)  # The operator registers a homonym while the sample is copied.
        return staged

    monkeypatch.setattr(profiles, "_stage_sample", homonym_appears)
    assert receiver.cycle().homonyms == [uid]
    assert not list(folder.glob("*.partial")) and not list(folder.glob("received-*"))


def test_older_held_revision_does_not_displace_the_newer(pair, tmp_path):
    a, b, sender, receiver, exchange = pair
    add_voice(b, "Ana", 8)
    add_voice(b, "Ana María", 9)
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    sender.cycle()
    (first,) = exchanged(exchange)
    old = Path(shutil.copy(first, tmp_path / first.name))
    a.app.state.container.speaker_profiles.update(ana.id, name="Ana María")
    sender.cycle()
    assert receiver.cycle().homonyms == [uid]
    shutil.copy(old, exchange / "profiles")  # The origin's withdrawal has not arrived yet.
    receiver.cycle()
    (held,) = pending(b)
    assert held["name"] == "Ana María"
    decide(b, uid, "keep-both")
    watcher = b.app.state.container.database.connect()
    try:
        before = watcher.execute("PRAGMA data_version").fetchone()[0]
        receiver.cycle()
        assert receiver.cycle().homonyms == []
        after = watcher.execute("PRAGMA data_version").fetchone()[0]
    finally:
        watcher.close()
    assert after != before  # Only the decision itself was applied.
    names = sorted(v.name for v in b.app.state.container.speaker_profiles.list())
    assert names == ["Ana", "Ana María", "Ana María"]
    assert received(b, uid)["sequence"] == 2


def test_discard_stands_after_the_local_homonym_is_gone(pair):
    a, b, sender, receiver, _ = pair
    cb = b.app.state.container
    local = add_voice(b, "Ana", 9)
    uid = share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    receiver.cycle()
    decide(b, uid, "discard")
    cb.speaker_service.delete_profile(local.id)
    receiver.cycle()
    assert voices(b) == {} and received(b, uid)["state"] == "excluded"


def test_outbox_drops_interrupted_builds(pair):
    a, _, sender, _, _ = pair
    share(a, add_voice(a, "Ana", 1))
    outbox(a).mkdir(parents=True)
    leftovers = [outbox(a) / "tmp1234.partial", outbox(a) / f"{profiles.BUILD_PREFIX}x.partial"]
    for path in leftovers:
        path.write_bytes(b"audio")
    sender.cycle()
    assert not any(path.exists() for path in leftovers)


def test_sweep_keeps_files_still_in_use(pair, tmp_path):
    a, b, sender, receiver, _ = pair
    cb = b.app.state.container
    share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    receiver.cycle()
    voice = voices(b)["Ana"]
    sample = Path(voice.sample_path)
    local = add_voice(b, "Local", 3)
    with cb.database.transaction(immediate=True) as connection:
        # A stale path after moving the data folder must not cost the active received file.
        connection.execute(
            "UPDATE speaker_profiles SET sample_path=? WHERE id=?",
            (str(tmp_path / "old" / sample.name), voice.id),
        )
        connection.execute(
            "INSERT INTO profile_package_cleanup(path) VALUES (?)", (Path(local.sample_path).name,)
        )
    result = receiver.cycle()
    assert "profile-cleanup" not in result.errors
    assert sample.exists() and Path(local.sample_path).exists()
    assert profiles.profile_status(cb.database)["cleanup"] == []


def test_sweep_frees_a_received_voice_deleted_here(pair):
    a, b, sender, receiver, _ = pair
    cb = b.app.state.container
    share(a, add_voice(a, "Ana", 1))
    sender.cycle()
    receiver.cycle()
    voice = voices(b)["Ana"]
    sample = Path(voice.sample_path)
    cache = voiceprint_cache_path(sample)
    cache.write_text("{}", encoding="utf-8")
    temporary = cache.with_name(f"{cache.name}.1234.tmp")
    temporary.write_text("{}", encoding="utf-8")
    with cb.database.transaction(immediate=True) as connection:
        # The app deleted the voice but could not remove its file, e.g. it was open.
        connection.execute("DELETE FROM speaker_profiles WHERE id=?", (voice.id,))
    receiver.cycle()
    assert not sample.exists() and not cache.exists()
    assert temporary.exists()  # The app's own temporary cache files are not ours.


def test_locked_outbox_leftover_does_not_stop_the_cycle(pair, monkeypatch):
    a, _, sender, _, _ = pair
    share(a, add_voice(a, "Ana", 1))
    outbox(a).mkdir(parents=True)
    leftover = outbox(a) / "tmp1234.partial"
    leftover.write_bytes(b"audio")
    real = Path.unlink

    def locked(self, *args, **kwargs):
        if self.name == leftover.name:
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    result = sender.cycle()
    assert result.profiles_published == 1
    assert set(result.errors) == {f"profile:outbox:{leftover.name}"}
    sender.cycle()  # Settle the data_version change from the first export.
    monkeypatch.setattr(profiles, "_canonical_copy", lambda *_: pytest.fail("recopied voice"))
    assert sender.cycle().errors == result.errors
    monkeypatch.setattr(Path, "unlink", real)
    assert not sender.cycle().errors and not leftover.exists()


@pytest.mark.parametrize("folder", ["outbox", "exchange"])
def test_locked_old_profile_does_not_delay_revocation(pair, monkeypatch, folder):
    a, b, sender, receiver, exchange = pair
    ana = add_voice(a, "Ana", 1)
    uid = share(a, ana)
    sender.cycle()
    receiver.cycle()
    (old,) = exchanged(exchange)
    blocked = old if folder == "exchange" else outbox(a) / old.name
    real = Path.unlink

    def locked(self, *args, **kwargs):
        if self == blocked:
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    profiles.withdraw_profile(a.app.state.container.database, ana.id)
    share(a, add_voice(a, "Beto", 2))
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", locked)
        result = sender.cycle()
        assert result.profiles_published == 2
        assert result.errors and blocked.exists()
        assert receiver.cycle().profiles_received == 2
        assert received(b, uid)["state"] == "revoked"
        assert set(voices(b)) == {"Beto"}
    assert not sender.cycle().errors
    assert not old.exists() and not blocked.exists()


def test_idle_cycles_write_nothing(pair):
    a, b, sender, receiver, _ = pair
    add_voice(b, "Beto", 9)
    share(a, add_voice(a, "Ana", 1))
    share(a, add_voice(a, "Beto", 2))
    for _ in range(3):
        sender.cycle()
        receiver.cycle()
    watchers = [c.app.state.container.database.connect() for c in (a, b)]
    try:
        before = [w.execute("PRAGMA data_version").fetchone()[0] for w in watchers]
        for _ in range(3):
            assert sender.cycle().profiles_published == 0
            assert len(receiver.cycle().homonyms) == 1
        assert [w.execute("PRAGMA data_version").fetchone()[0] for w in watchers] == before
    finally:
        for watcher in watchers:
            watcher.close()


SAPI = r"""
param($voice, $path, $text)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($voice)
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($path, $f)
$s.Speak($text)
$s.Dispose()
"""
REGISTRATION = (
    "Buenos días a todos. Hoy vamos a repasar el estado del proyecto de inventario, "
    "las tareas pendientes de la semana y los riesgos que encontramos en las pruebas. "
    "Después revisamos el calendario de entregas y quién se ocupa de cada parte."
)
TURNS = (
    (
        "Microsoft Pablo",
        "Propongo que la migración de la base se haga el jueves a la tarde, "
        "cuando baja el uso del sistema y podemos detener el servicio sin afectar a nadie.",
    ),
    (
        "Microsoft Laura",
        "Me parece bien, pero antes necesitamos una copia completa y una "
        "prueba de restauración en el servidor de ensayo para estar tranquilos.",
    ),
    (
        "Microsoft Pablo",
        "De acuerdo. Yo preparo el guion de la migración y lo comparto "
        "mañana temprano para que lo revisen con calma antes de la reunión.",
    ),
    (
        "Microsoft Laura",
        "Perfecto. Yo me ocupo de coordinar con soporte el horario de la "
        "ventana de mantenimiento y de avisar a los usuarios por correo.",
    ),
)


def synthesize(script, voice, path, text):
    # Windows PowerShell 5.1 only sees the Desktop voices; PowerShell 7 also lists OneCore ones.
    shell = shutil.which("pwsh") or "powershell"
    subprocess.run(
        [
            shell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            voice,
            str(path),
            text,
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Uses Windows synthetic voices")
def test_received_voice_is_recognized_with_titanet(pair, tmp_path):
    """Acceptance: a voice registered in A is named in an independent recording in B."""
    models = Path(os.environ.get("M2N_MODELS_DIR", Path(__file__).parents[2] / "models"))
    weight = models / "diarization" / "sherpa-onnx" / "nemo_en_titanet_small.onnx"
    if not weight.is_file():
        pytest.skip("TitaNet Small weights are not available locally")
    a, b, sender, receiver, _ = pair
    script = tmp_path / "sapi.ps1"
    script.write_text(SAPI, encoding="utf-8")
    try:
        for name, voice in (
            ("Pablo sintético", "Microsoft Pablo"),
            ("Helena sintética", "Microsoft Helena"),
        ):
            c = a.app.state.container
            profile = c.speaker_profiles.create(name=name, sample_path=None)
            path = c.storage.speaker_profile_path(profile.id)
            synthesize(script, voice, path, REGISTRATION)
            share(a, c.speaker_profiles.update(profile.id, sample_path=str(path)))
        clips = []
        for index, (voice, text) in enumerate(TURNS):
            clip = tmp_path / f"turn-{index}.wav"
            synthesize(script, voice, clip, text)
            clips.append(clip)
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"Windows synthetic voices unavailable: {exc}")
    samples = [Path(p.sample_path) for p in voices(a).values()]
    assert len({digest(path) for path in samples}) == 2, "Both voices produced the same audio"
    assert sender.cycle().profiles_published == 2
    assert receiver.cycle().profiles_received == 2

    conversation, turns, cursor = tmp_path / "conversation.wav", [], 0
    silence = b"\x00\x00" * RATE
    with wave.open(str(conversation), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        for index, clip in enumerate(clips):
            with wave.open(str(clip), "rb") as source:
                frames = source.readframes(source.getnframes())
            output.writeframes(frames + silence)
            length = len(frames) // 2 * 1000 // RATE
            turns.append(DiarizationSegment(cursor, cursor + length, index % 2))
            cursor += length + 1000

    config = {"embedding_model": "nemo-titanet"}
    matcher = SherpaOnnxSpeakerProfileMatcher(models)
    try:
        matches = asyncio.run(
            matcher.match(
                conversation, turns, b.app.state.container.speaker_profiles.list(), config
            )
        )
        state = matcher.capability(config)
    finally:
        matcher.shutdown()
    # An internal failure also returns no matches: report it apart from an abstention.
    assert state["worker"]["last_error"] is None, state["worker"]["last_error"]
    assert {speaker: profile.name for speaker, profile in matches.items()} == {
        0: "Pablo sintético"
    }, state["last_match"]


def test_pair_upload_and_exchange(pair, tmp_path):
    a, b, sender, receiver, _ = pair
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    write_wav(first, 1)
    write_wav(second, 2, seconds=3)

    def upload(other):
        return a.post(
            "/api/speaker-profiles", headers={"Origin": "http://testserver"},
            data={"name": "Doble"},
            files={"file": (first.name, first.read_bytes(), "audio/wav"),
                   "second_file": (other.name, other.read_bytes(), "audio/wav")},
        )

    assert upload(first).is_client_error
    assert voices(a) == {}
    result = upload(second)
    assert result.is_success, result.text
    profile = voices(a)["Doble"]
    assert profile.sample_path.endswith(".pair-2000.wav")
    share(a, profile)
    assert sender.cycle().profiles_published == 1
    assert receiver.cycle().profiles_received == 1
    copied = voices(b)["Doble"]
    assert copied.sample_path.endswith(".pair-2000.wav")
    assert digest(copied.sample_path) == digest(profile.sample_path)
    with wave.open(copied.sample_path) as audio:
        assert audio.getnframes() == 5 * RATE
