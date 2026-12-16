from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from local_meeting_ai.infrastructure import ollama


def test_ollama_discovery_is_blocked_without_changing_preferences(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = client.get("/api/settings").json()["summary_engine"]

    discover = AsyncMock()
    monkeypatch.setattr(ollama, "discover_ollama", discover)
    response = client.get("/api/runtimes/ollama", params={"base_url": "http://127.0.0.1:11434"})
    assert response.status_code == 422
    discover.assert_not_awaited()
    assert client.get("/api/settings").json()["summary_engine"] == before


def test_ollama_selection_cannot_activate_generation(client: TestClient) -> None:
    config = {
        "provider": "litellm",
        "profile_id": "ollama",
        "model": "ollama_chat/qwen3:8b",
        "base_url": "http://127.0.0.1:11434",
        "context_length": 8192,
    }
    response = client.put("/api/settings", json={"summary_engine": config})
    assert response.status_code == 422
    saved = client.get("/api/settings").json()["summary_engine"]
    assert saved["provider"] == "disabled"
    config["model"] = "openai/example"
    assert client.put("/api/settings", json={"summary_engine": config}).status_code == 422
