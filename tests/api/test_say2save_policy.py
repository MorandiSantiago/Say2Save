from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from local_meeting_ai import cli
from local_meeting_ai.adapters.embeddings.router import EmbeddingEngineRouter
from local_meeting_ai.adapters.summary.llama_cpp import LlamaCppSummaryEngine
from local_meeting_ai.api.app import create_app
from local_meeting_ai.application import rag
from local_meeting_ai.config import AppSettings
from local_meeting_ai.domain.errors import ValidationError
from local_meeting_ai.infrastructure import ollama
from local_meeting_ai.mcp.gateway import Meet2NotesGateway
from local_meeting_ai.plugins import manager

PROXY_URL = "http://127.0.0.1:11434/v1"


def test_provider_requests_are_rejected_before_dispatch(
    settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_prepare = AsyncMock()
    embedding_prepare = AsyncMock()
    discover = AsyncMock()
    discover_context = Mock()
    monkeypatch.setattr(LlamaCppSummaryEngine, "prepare", model_prepare)
    monkeypatch.setattr(EmbeddingEngineRouter, "prepare", embedding_prepare)
    monkeypatch.setattr(ollama, "discover_ollama", discover)
    monkeypatch.setattr(rag, "discover_context", discover_context)
    settings = settings.model_copy(update={"post_meeting_assistant_enabled": True})

    with TestClient(create_app(settings)) as client:
        requests = [
            ("PUT", "/api/settings", {"summary_engine": {"provider": "local"}}, "generative AI"),
            ("PUT", "/api/settings", {
                "summary_engine": {"provider": "litellm", "base_url": PROXY_URL},
            }, "generative AI"),
            ("PUT", "/api/settings", {
                "rag": {
                    "enabled": True, "profile_id": "litellm-custom",
                    "embedding_provider": "litellm", "base_url": PROXY_URL,
                },
            }, "BGE-M3"),
            ("PUT", "/api/settings", {"rag": {"vector_store": "remote"}}, "BGE-M3"),
            ("PUT", "/api/settings", {
                "rag": {"profile_id": "custom-gguf", "embedding_provider": "local"},
            }, "BGE-M3"),
            ("PUT", "/api/live-assistant/settings", {
                "enabled": True, "provider": "litellm", "base_url": PROXY_URL,
            }, "live AI assistant"),
            ("POST", "/api/live-assistant/meetings/1/questions/stream", {
                "question": "Datos sintéticos",
            }, "live AI assistant"),
            ("POST", "/api/prompt", {"question": "Datos sintéticos"}, "generative AI"),
            ("POST", "/api/prompt/stream", {"question": "Datos sintéticos"}, "generative AI"),
            ("POST", "/api/engines/summary/prepare?download=true&profile_id=qwen3-0.6b",
             None, "generative AI"),
            ("POST", "/api/engines/embeddings/prepare?download=true&profile_id=litellm-custom",
             None, "BGE-M3"),
            ("GET", "/api/runtimes/ollama?base_url=http://127.0.0.1:11434", None, "Ollama"),
            ("PUT", "/api/webhooks/settings", {"enabled": True}, "webhooks"),
            ("POST", "/api/webhooks/endpoints", {
                "name": "Synthetic endpoint", "url": PROXY_URL, "events": ["summary.completed"],
            }, "webhooks"),
            ("POST", "/api/webhooks/endpoints/synthetic/test", None, "webhooks"),
            ("POST", "/api/webhooks/deliveries/synthetic/retry", None, "webhooks"),
        ]
        for method, path, payload, reason in requests:
            response = client.request(method, path, json=payload)
            assert response.status_code == 422, (method, path, response.json())
            assert reason in response.json()["detail"]

        assert client.put("/api/settings", json={"summary_engine": {"streaming": False}}).is_success
        assert client.get("/api/settings").json()["summary_engine"]["provider"] == "disabled"
        assert client.get("/api/mcp/status").json()["enabled"] is True
        assert client.get("/api/mcp/configuration").is_success

    model_prepare.assert_not_awaited()
    embedding_prepare.assert_not_awaited()
    discover.assert_not_awaited()
    discover_context.assert_not_called()


def test_execution_uses_only_safe_effective_preferences(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = client.app.state.container
    embed = AsyncMock()
    summarize = AsyncMock()
    sender = AsyncMock()
    monkeypatch.setattr(EmbeddingEngineRouter, "embed", embed)
    monkeypatch.setattr(LlamaCppSummaryEngine, "summarize", summarize)
    container.webhook_service.sender = sender
    container.preferences.update({
        "summary_engine": {"provider": "litellm", "base_url": PROXY_URL},
        "live_assistant": {"enabled": True, "provider": "litellm", "base_url": PROXY_URL},
        "rag": {
            "enabled": True, "profile_id": "litellm-custom",
            "embedding_provider": "litellm", "base_url": PROXY_URL, "vector_store": "remote",
        },
        "webhooks": {"enabled": True},
    })

    assert client.post("/api/transcriptions/1/summaries", json={}).status_code == 422
    assert client.post("/api/rag/search", json={"query": "Datos sintéticos"}).status_code == 422
    assert client.post("/api/rag/index/jobs", json={}).status_code == 422
    status = client.get("/api/rag/status").json()
    assert status["enabled"] is False
    assert status["vector_store"] == "sqlite"
    assert client.get("/api/live-assistant").json()["settings"]["enabled"] is False
    effective = client.get("/api/settings").json()
    assert effective["summary_engine"]["provider"] == "disabled"
    assert effective["rag"]["enabled"] is False
    assert container.webhook_service.settings()["enabled"] is False
    assert container.webhook_service.publish("summary.completed", {}) is None
    embed.assert_not_awaited()
    summarize.assert_not_awaited()
    sender.assert_not_awaited()


def test_local_rag_keeps_an_explicit_prepare_path(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = AsyncMock()
    monkeypatch.setattr(EmbeddingEngineRouter, "prepare", prepare)

    assert client.put("/api/settings", json={"rag": {"enabled": True}}).is_success
    result = client.post("/api/engines/embeddings/prepare?download=true&profile_id=bge-m3")
    assert result.status_code == 200
    args, kwargs = prepare.await_args
    assert args[0]["embedding_provider"] == "fastembed"
    assert args[0]["embedding_model"] == "BAAI/bge-m3"
    assert args[0]["vector_store"] == "sqlite"
    assert kwargs["allow_model_download"] is True


@pytest.mark.asyncio
async def test_mcp_rejects_remote_override_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    attempted = []

    def send(request: httpx.Request) -> httpx.Response:
        attempted.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://remote.invalid/api/health"})

    monkeypatch.setenv("M2N_MCP_ALLOW_REMOTE", "1")
    monkeypatch.setenv("M2N_MCP_BASE_URL", "https://remote.invalid")
    transport = httpx.MockTransport(send)
    remote = await Meet2NotesGateway(transport=transport).status()
    assert remote.connected is False
    assert "loopback" in (remote.message or "")
    assert attempted == []

    monkeypatch.setenv("M2N_MCP_BASE_URL", "http://localhost:8765")
    redirected = await Meet2NotesGateway(transport=transport).status()
    assert redirected.connected is False
    assert attempted == ["127.0.0.1"]


def test_http_server_rejects_remote_binding_before_opening_data_directory(
    settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError, match="loopback"):
        create_app(settings.model_copy(update={"host": "0.0.0.0"}))
    monkeypatch.setenv("M2N_HOST", "0.0.0.0")
    with pytest.raises(SystemExit) as error:
        cli.main(["--no-browser"])
    assert error.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["--host", "192.0.2.5", "--no-browser"])
    assert settings.data_dir is not None and not settings.data_dir.exists()


def test_external_plugin_is_not_discovered_at_start_or_rescan(
    settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry_points = Mock(side_effect=AssertionError("External plugin discovery"))
    monkeypatch.setattr(manager.importlib.metadata, "entry_points", entry_points)

    with TestClient(create_app(settings)) as client:
        for response in (client.get("/api/plugins"), client.post("/api/plugins/rescan")):
            assert response.status_code == 200
            assert [plugin["id"] for plugin in response.json()["plugins"]] == [
                "meet2notes.analysis-cleanup"
            ]

    entry_points.assert_not_called()
