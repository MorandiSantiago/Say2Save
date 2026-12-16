from __future__ import annotations

from typing import Any

from local_meeting_ai.application.local_policy import is_local_rag
from local_meeting_ai.infrastructure.database.repositories import SettingsRepository


def apply_initial_preferences(preferences: SettingsRepository) -> None:
    """Apply the Say2Save startup profile before starting workers."""
    saved = preferences.get_all()
    whisper = saved.get("faster_whisper")
    transcription_language = whisper.get("language", "es") if isinstance(whisper, dict) else "es"
    defaults: dict[str, Any] = {
        "ui_language": "es",
        "default_transcription_language": transcription_language,
        "summary_engine": {"provider": "disabled"},
        "live_assistant": {"enabled": False, "behavior_mode": "questions"},
        "rag": {"enabled": False},
        "webhooks": {"enabled": False},
        "mcp": {"enabled": True},
    }
    changes = {key: value for key, value in defaults.items() if key not in saved}
    if not saved.get("voice_preload_migrated", bool(saved)):
        for key in ("faster_whisper", "diarization"):
            configured = saved.get(key)
            if isinstance(configured, dict) and configured.get("preload_on_start"):
                changes[key] = {**configured, "preload_on_start": False}
        changes["voice_preload_migrated"] = True
    for key in ("summary_engine", "live_assistant", "rag", "webhooks", "mcp"):
        section = saved.get(key)
        if not isinstance(section, dict):
            continue
        section_defaults = defaults[key]
        if key == "live_assistant" and "behavior_mode" not in section:
            # Preserve the mode inferred by upstream for legacy preferences.
            section_defaults = {
                **section_defaults,
                "behavior_mode": "triggers" if section.get("trigger_phrases") else "continuous",
            }
        effective = {**section_defaults, **section}
        if _disable_at_startup(key, effective):
            if key == "summary_engine":
                effective["provider"] = "disabled"
            else:
                effective["enabled"] = False
            changes["say2save_startup_notice"] = True
        if effective != section:
            changes[key] = effective

    if changes:
        preferences.update(changes)


def _disable_at_startup(key: str, section: dict[str, Any]) -> bool:
    if key == "summary_engine":
        return section["provider"] != "disabled"
    if key in {"live_assistant", "webhooks"}:
        return bool(section["enabled"])
    return key == "rag" and bool(section["enabled"]) and not is_local_rag(section)
