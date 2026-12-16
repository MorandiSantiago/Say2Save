from __future__ import annotations

from ipaddress import ip_address
from typing import Any

from local_meeting_ai.domain.errors import ValidationError

RESTRICTED_INTEGRATIONS = frozenset({"generative AI", "live AI assistant", "webhooks", "Ollama"})


def integration_allowed(name: str) -> bool:
    return name not in RESTRICTED_INTEGRATIONS


def require_integration(name: str) -> None:
    if not integration_allowed(name):
        raise ValidationError(f"The Say2Save local profile disables {name}.")


def is_local_rag(config: dict[str, Any]) -> bool:
    return (
        config.get("profile_id", "bge-m3") == "bge-m3"
        and config.get("embedding_provider", "fastembed") == "fastembed"
        and config.get("embedding_model", "BAAI/bge-m3") == "BAAI/bge-m3"
        and config.get("vector_store", "sqlite") == "sqlite"
        and not config.get("base_url")
        and not config.get("model_path")
    )


def require_local_rag(config: dict[str, Any]) -> None:
    if not is_local_rag(config):
        raise ValidationError("Say2Save only allows local BGE-M3 RAG with SQLite.")


def is_loopback_host(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False
