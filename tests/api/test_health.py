from __future__ import annotations

from fastapi.testclient import TestClient

from local_meeting_ai import __version__


def test_health_and_capabilities_are_explicit(client: TestClient) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "version": __version__,
        "database": "ok",
        "queue": "running",
    }

    capabilities = client.get("/api/capabilities")
    assert capabilities.status_code == 200
    features = capabilities.json()["features"]
    assert features["media_import"] == "available"
    assert features["transcription"] in {"available", "requires_install"}
    assert features["microphone_recording"] in {"available", "requires_install"}
    assert features["system_audio_capture"] in {"available", "unavailable"}
    assert features["summaries"] == "disabled"
    assert features["chat"] == "disabled"
    assert features["diarization"] in {"available", "requires_install"}
    payload = capabilities.json()
    assert payload["diarization"]["worker"]["thread_prefix"] == "nvidia-nemotron-3-diarization"
    assert sorted(payload["diarization"]["engines"]) == [
        "diarize",
        "nvidia-nemotron-3-diarization",
        "pyannote-community-1",
        "sherpa-onnx",
    ]
    assert payload["diarization"]["speaker_profile_matcher"]["engine"] == (
        "sherpa-onnx-speaker-profiles"
    )
    assert payload["summaries"] == {"available": False, "installed": False}

    pytorch_cuda = client.get("/api/runtimes/pytorch-cuda")
    assert pytorch_cuda.status_code == 200
    runtime = pytorch_cuda.json()
    assert runtime["state"] in {"ready", "cpu_only", "not_installed"}
    assert isinstance(runtime["cuda_available"], bool)
    assert isinstance(runtime["can_install"], bool)

    sidebar = client.get("/api/sidebar-system")
    assert sidebar.status_code == 200
    sidebar_payload = sidebar.json()
    assert [engine["role"] for engine in sidebar_payload["engines"]] == [
        "live_transcription",
        "final_transcription",
        "diarization",
        "summary",
    ]
    assert sidebar_payload["process_id"] > 0
    assert "available_bytes" in sidebar_payload["memory"]
    assert isinstance(sidebar_payload["gpus"], list)


def test_web_pages_and_security_headers(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "media-src 'self' blob:" in response.headers["Content-Security-Policy"]
    assert 'id="extra-take"' in response.text
    assert "media-src" not in client.get("/settings").headers["Content-Security-Policy"]
    detail = client.get("/meetings/1/transcript")
    assert "media-src 'self' blob:" in detail.headers["Content-Security-Policy"]
    assert "Transcription" in response.text
    assert 'id="start-transcription"' in response.text
    assert 'id="transcription-title-display"' in response.text
    assert 'id="workspace-meeting-select"' not in response.text
    assert "data-ui-language" not in response.text
    assert 'class="classic-menu-bar"' not in response.text
    assert "data-theme-toggle" in response.text
    assert 'href="/settings"' in response.text
    assert 'id="activity-log-card"' not in response.text
    assert 'id="activity-log-resizer"' not in response.text
    assert 'id="activity-log-output"' not in response.text
    assert 'id="global-engine-list"' in response.text
    assert 'id="sidebar-brand"' in response.text
    assert 'id="sidebar-collapse-toggle"' in response.text
    assert 'id="global-hardware-list"' in response.text
    assert 'id="application-shutdown"' in response.text
    assert 'id="shutdown-dialog"' in response.text
    assert 'id="postprocess-log"' not in response.text
    assert 'id="postprocess-progress"' in response.text
    assert 'id="postprocess-summary-template"' not in response.text
    assert 'id="postprocess-summary-sizing"' not in response.text
    assert 'id="remember-voice-dialog"' in response.text
    assert 'id="ai-rebuild-dialog"' not in response.text
    assert 'id="ai-rebuild-format"' not in response.text
    assert 'id="ai-copy-notes"' in response.text
    assert 'id="ai-edit-notes"' in response.text
    assert 'id="ai-save-notes"' in response.text
    assert 'id="ai-report-editor"' in response.text
    assert 'id="ai-unsaved-dialog"' in response.text
    assert 'id="ai-unsaved-discard"' in response.text
    assert 'id="ai-cancel-notes"' not in response.text
    assert 'data-export-source="transcript" data-export-format="clipboard"' in response.text
    assert 'data-export-source="transcript" data-export-format="pdf"' in response.text
    assert 'id="export-dialog"' in response.text
    assert "start-transcription-button hidden" in response.text
    assert f"?v={__version__}-" in response.text
    assert "Find and replace" not in response.text
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]

    new_meeting = client.get("/?new=1")
    assert "start-transcription-button hidden" not in new_meeting.text
    assert 'data-meeting-id=""' in new_meeting.text
    assert 'class="canvas-audio-row hidden"' in new_meeting.text
    assert 'id="capture-file"' not in new_meeting.text
    assert "data-open-import" not in new_meeting.text
    assert 'id="postprocess-advanced"' in new_meeting.text
    assert 'id="postprocess-summary"' not in new_meeting.text

    meetings = client.get("/meetings")
    assert meetings.status_code == 200
    assert "Meeting library" in meetings.text
    assert 'id="library-query"' in meetings.text
    assert "data-open-import" in meetings.text
    for page in (response, new_meeting, meetings):
        assert 'href="/prompt"' not in page.text
        assert "data-open-post-meeting-assistant" not in page.text
        assert "post-meeting-assistant.js" not in page.text
        assert "quick-actions.js" not in page.text
        assert 'href="/settings" title="Settings" data-i18n-title="say2save.settings"' in page.text
    assert client.get("/prompt").status_code == 404
    assert client.post("/api/prompt", json={"question": "Test"}).status_code == 404
    assert client.post("/api/prompt/stream", json={"question": "Test"}).status_code == 404

    speakers = client.get("/speakers")
    assert speakers.status_code == 200
    assert "Meeting finder" in speakers.text
    assert 'id="speaker-meeting-results"' in speakers.text
    speaker_script = client.get("/static/js/speakers.js")
    assert 'data-play-profile' in speaker_script.text
    assert '"Stop"' in speaker_script.text
    assert client.get("/api/speaker-profiles/99999/audio").status_code == 404

    static_asset = client.get("/static/js/transcript.js")
    assert static_asset.headers["cache-control"] == "no-cache, must-revalidate"
    assert "plainTextExportHtml" in static_asset.text

    missing = client.get("/meetings/99999")
    assert missing.status_code == 404
    assert "could not be found" in missing.text

    settings = client.get("/settings")
    assert settings.status_code == 200
    assert 'id="ui-theme"' in settings.text
    assert 'id="activity-diagnostics"' in settings.text
    assert 'id="activity-log-output"' in settings.text
    assert 'id="models-directory"' in settings.text
    assert 'id="storage-models-directory"' in settings.text
    assert 'id="run-diagnostics"' in settings.text
    assert 'value="system"' in settings.text
    assert 'id="live-transcription-settings"' in settings.text
    assert 'id="final-transcription-settings"' in settings.text
    assert 'id="live-transcription-model-list"' in settings.text
    assert 'id="final-transcription-model-list"' in settings.text
    assert 'id="pytorch-cuda-dialog"' in settings.text
    assert 'id="diarization-engine"' in settings.text
    assert 'id="rag-reindex-dialog"' in settings.text
    assert 'id="rag-reindex-log"' in settings.text
    assert 'id="transcription-technical-options">' in settings.text
    assert 'id="speaker-technical-options">' in settings.text
    assert 'id="local-rag-options">' in settings.text
    assert 'data-settings-tab="mcp"' in settings.text
    assert 'data-settings-tab="rag"' not in settings.text
    assert 'id="rag" role="tabpanel" data-settings-panel hidden' in settings.text
    assert client.get("/api/settings").json()["rag"]["enabled"] is False
    assert settings.text.count('id="mcp-enabled"') == 1
    mcp_panel = settings.text.split('id="mcp" role="tabpanel"', 1)[1]
    mcp_panel = mcp_panel.split('id="rag" role="tabpanel"', 1)[0]
    assert 'id="mcp-enabled"' in mcp_panel
    assert 'id="mcp-codex-config"' in mcp_panel
    assert 'id="mcp-claude-config"' in mcp_panel
    for section in ("ai-engine", "live-assistant", "note-formats", "webhooks", "plugins"):
        assert f'data-settings-tab="{section}"' not in settings.text
    for control in ("rag-litellm-basic", "rag-custom-gguf-basic", "rag-vector-store"):
        assert f'id="{control}"' not in settings.text

    speakers = client.get("/speakers")
    assert speakers.status_code == 200
    assert "media-src 'self' blob:" in speakers.headers["Content-Security-Policy"]
    assert "microphone=(self)" in speakers.headers["Permissions-Policy"]
    assert 'id="speaker-sample-preview"' in speakers.text
    assert 'data-close-speaker-profile aria-label="Close"' in speakers.text
    assert 'data-close-speaker-profile>Cancel</button>' in speakers.text


def test_basic_audio_settings_preserve_the_existing_profile(client: TestClient) -> None:
    container = client.app.state.container
    container.preferences.update({
        "audio_setup": {"mode": "auto"},
        "faster_whisper": {"model": "small", "cpu_threads": 2, "language": "es"},
        "diarization": {
            "engine": "sherpa-onnx", "num_threads": 3, "recognize_saved_speakers": True,
        },
    })
    response = client.put("/api/settings", json={
        "faster_whisper": {"language": None},
        "diarization": {"recognize_saved_speakers": False},
    })
    assert response.status_code == 200
    assert response.json()["default_transcription_language"] is None
    saved = container.preferences.get_all()
    assert saved["audio_setup"] == {"mode": "auto"}
    assert saved["faster_whisper"] == {"model": "small", "cpu_threads": 2, "language": None}
    assert saved["diarization"] == {
        "engine": "sherpa-onnx", "num_threads": 3, "recognize_saved_speakers": False,
    }
    assert not client.app.state.background_tasks


def test_application_shutdown_uses_the_cli_graceful_shutdown_callback(client: TestClient) -> None:
    requested: list[bool] = []
    client.app.state.request_shutdown = lambda: requested.append(True)

    response = client.post("/api/application/shutdown")

    assert response.status_code == 200
    assert response.json()["status"] == "shutting_down"
    assert requested == [True]
    assert client.app.state.shutdown_requested is True


def test_activity_feed_is_incremental(client: TestClient) -> None:
    activity_log = client.app.state.container.activity_log
    activity_log.append("INFO", "test.engine", "Whisper model loaded")
    activity_log.append("ERROR", "test.capture", "Audio source disconnected")

    response = client.get("/api/activity")
    assert response.status_code == 200
    entries = response.json()
    assert entries[-2]["message"] == "Whisper model loaded"
    assert entries[-1]["level"] == "error"

    incremental = client.get(f"/api/activity?after={entries[-2]['id']}")
    # The first GET can itself log a slow HTTP request on a busy machine.
    updates = incremental.json()
    assert updates[0] == entries[-1]
    assert updates[0]["message"] == "Audio source disconnected"
    assert all(entry["id"] > entries[-2]["id"] for entry in updates)
    assert all(entry["message"].startswith("Slow HTTP request: GET /api/activity ")
               for entry in updates[1:])


def test_diagnostic_report_continues_and_is_shareable(client: TestClient) -> None:
    response = client.get("/api/diagnostics/report")

    assert response.status_code == 200
    payload = response.json()
    assert payload["filename"].startswith("meet2notes-diagnostics-")
    assert "== Hardware ==" in payload["report"]
    assert "== Non-blocking component checks ==" in payload["report"]
    assert "== Recent application log" in payload["report"]


def test_meeting_groups_are_removed(client: TestClient) -> None:
    assert client.get("/api/groups").status_code == 404
    assert client.post("/api/groups/share", json={}).status_code == 404
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "group-settings" not in settings.text
    assert "/static/js/groups.js" not in settings.text
