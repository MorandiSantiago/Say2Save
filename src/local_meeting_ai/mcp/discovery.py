from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

from platformdirs import user_data_path

from local_meeting_ai.application.local_policy import is_loopback_host
from local_meeting_ai.paths import data_location_file, default_data_directory


class DiscoveryError(RuntimeError):
    """Raised when an MCP backend location is unsafe or invalid."""


def candidate_base_urls() -> list[str]:
    override = os.environ.get("M2N_MCP_BASE_URL", "").strip()
    if override:
        return [validate_base_url(override)]

    urls: list[str] = []
    for directory in _candidate_data_directories():
        metadata_path = directory / "meet2notes.instance.lock.json"
        try:
            decoded = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(decoded, dict):
            continue
        raw_url = decoded.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue
        try:
            url = validate_base_url(raw_url)
        except DiscoveryError:
            continue
        if url not in urls:
            urls.append(url)

    fallback = validate_base_url("http://127.0.0.1:8765")
    if fallback not in urls:
        urls.append(fallback)
    return urls


def _candidate_data_directories() -> list[Path]:
    candidates: list[Path] = []
    configured = os.environ.get("M2N_DATA_DIR", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser().resolve())

    marker = data_location_file()
    try:
        marker_state = json.loads(marker.read_text(encoding="utf-8"))
        marker_root = marker_state.get("root") if isinstance(marker_state, dict) else None
        if isinstance(marker_root, str) and marker_root.strip():
            candidates.append(Path(marker_root).expanduser().resolve())
    except (OSError, json.JSONDecodeError):
        pass

    candidates.extend(
        [
            user_data_path("Meet2Notes", appauthor=False).resolve(),
            default_data_directory(),
            user_data_path("LocalMeet2Resume", appauthor=False).resolve(),
        ]
    )
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def validate_base_url(value: str) -> str:
    try:
        parsed = urlparse(value.strip())
        port = parsed.port
    except ValueError as error:
        raise DiscoveryError("Say2Save MCP requires a valid HTTP backend URL") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path not in {"", "/"}
        or parsed.params or parsed.query or parsed.fragment
    ):
        raise DiscoveryError("Say2Save MCP requires a valid HTTP backend URL")
    if not is_loopback_host(parsed.hostname):
        raise DiscoveryError("The Say2Save local profile only connects MCP to loopback addresses.")
    host = "127.0.0.1" if parsed.hostname == "localhost" else parsed.hostname
    address = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{address}" + (f":{port}" if port is not None else "")
