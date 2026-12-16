from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from local_meeting_ai.adapters.summary.llama_cpp import LlamaCppSummaryEngine
from local_meeting_ai.api.app import create_app
from local_meeting_ai.config import AppSettings
from local_meeting_ai.domain.enums import JobType, SourceType


def test_new_install_uses_say2save_defaults(client: TestClient) -> None:
    container = client.app.state.container
    saved = container.preferences.get_all()
    settings = client.get("/api/settings").json()

    assert settings["ui_language"] == "es"
    assert settings["default_transcription_language"] == "es"
    assert settings["faster_whisper"]["language"] == "es"
    assert settings["faster_whisper"]["preload_on_start"] is False
    assert settings["diarization"]["recognize_saved_speakers"] is True
    assert settings["diarization"]["preload_on_start"] is False
    assert settings["summary_engine"]["provider"] == "disabled"
    assert client.get("/api/live-assistant").json()["settings"]["enabled"] is False
    assert client.get("/api/webhooks").json()["settings"]["enabled"] is False
    assert settings["rag"]["enabled"] is False
    assert client.get("/api/mcp/status").json()["enabled"] is True
    assert not {"faster_whisper", "diarization", "live_transcription_profile"} & saved.keys()
    assert "settings.say2save_startup_notice" not in client.get("/settings").text


def test_upgrade_disables_legacy_services_and_preserves_library(
    settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = AsyncMock(side_effect=AssertionError("Unexpected model preparation"))
    summarize = AsyncMock(side_effect=AssertionError("Unexpected summary execution"))
    monkeypatch.setattr(LlamaCppSummaryEngine, "prepare", prepare)
    monkeypatch.setattr(LlamaCppSummaryEngine, "summarize", summarize)

    first_app = create_app(settings)
    original = first_app.state.container
    original.preferences.update(
        {
            "ui_language": "en",
            "ui_theme": "dark",
            "faster_whisper": {"language": "pt", "cpu_threads": 2},
            "summary_engine": {"provider": "litellm", "streaming": False},
            "live_assistant": {"provider": "litellm", "enabled": True},
            "rag": {"enabled": True, "embedding_provider": "litellm"},
            "webhooks": {"enabled": True, "retention_days": 90},
        }
    )
    meeting = original.meetings.create(
        title="Synthetic meeting", description=None, source_type=SourceType.MANUAL, language="es"
    )
    transcript = original.transcriptions.create(
        meeting_id=meeting.id,
        title="Synthetic transcript",
        engine="test",
        model="test",
        language="es",
        settings={},
    )
    profile = original.speaker_profiles.create(name="Persona de prueba", sample_path=None)
    note = original.summaries.create(
        meeting_id=meeting.id, transcription_id=transcript.id, provider="test", model="test"
    )
    original.summaries.complete(note.id, "Nota guardada")
    queued = original.summaries.create(
        meeting_id=meeting.id, transcription_id=transcript.id, provider="litellm", model="test"
    )
    job = original.jobs.create(
        meeting_id=meeting.id,
        job_type=JobType.SUMMARIZE,
        payload={"transcription_id": transcript.id, "summary_id": queued.id},
    )

    with TestClient(create_app(settings)) as restarted:
        reloaded = restarted.app.state.container
        saved = reloaded.preferences.get_all()
        assert saved["ui_language"] == "en"
        assert saved["ui_theme"] == "dark"
        assert saved["faster_whisper"] == {"language": "pt", "cpu_threads": 2}
        assert saved["summary_engine"] == {"provider": "disabled", "streaming": False}
        assert saved["live_assistant"]["enabled"] is False
        assert saved["rag"] == {"enabled": False, "embedding_provider": "litellm"}
        assert saved["webhooks"] == {"enabled": False, "retention_days": 90}
        assert reloaded.meetings.get(meeting.id) == meeting
        assert reloaded.speaker_profiles.get(profile.id) == profile
        assert restarted.get(f"/api/summaries/{note.id}").json()["content_markdown"] == (
            "Nota guardada"
        )
        assert "settings.say2save_startup_notice" in restarted.get("/settings").text
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and reloaded.jobs.get(job.uuid).status != "failed":
            time.sleep(0.01)
        assert reloaded.jobs.get(job.uuid).status == "failed"
        assert reloaded.summaries.get(queued.id).status == "failed"

    prepare.assert_not_awaited()
    summarize.assert_not_awaited()


def test_restart_keeps_explicit_local_rag_and_mcp_preferences(client: TestClient) -> None:
    container = client.app.state.container
    container.preferences.update({"rag": {"enabled": True}, "mcp": {"enabled": False}})

    with TestClient(create_app(container.settings)) as restarted:
        saved = restarted.get("/api/settings").json()
        assert saved["rag"]["enabled"] is True
        assert saved["rag"]["embedding_provider"] == "fastembed"
        assert saved["mcp"]["enabled"] is False
        assert "settings.say2save_startup_notice" not in restarted.get("/settings").text


def test_upgrade_disables_legacy_voice_preload_once(settings: AppSettings) -> None:
    initial = create_app(settings).state.container
    initial.preferences.update(
        {
            "voice_preload_migrated": False,
            "faster_whisper": {"model": "turbo", "preload_on_start": True},
            "diarization": {"embedding_model": "nemo-titanet", "preload_on_start": True},
        }
    )

    upgraded = create_app(settings).state.container
    saved = upgraded.preferences.get_all()
    assert saved["faster_whisper"] == {"model": "turbo", "preload_on_start": False}
    assert saved["diarization"] == {"embedding_model": "nemo-titanet", "preload_on_start": False}

    upgraded.preferences.update({"faster_whisper": {"model": "turbo", "preload_on_start": True}})
    restarted = create_app(settings).state.container
    assert restarted.preferences.get_all()["faster_whisper"]["preload_on_start"] is True
