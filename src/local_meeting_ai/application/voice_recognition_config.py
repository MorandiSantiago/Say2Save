from typing import Any, Literal

VoiceRecognitionModel = Literal["3d-speaker", "nemo-titanet"]
DEFAULT_VOICE_RECOGNITION_MODEL: VoiceRecognitionModel = "nemo-titanet"


def voice_recognition_enabled(preferences: dict[str, Any]) -> bool:
    diarization = preferences.get("diarization")
    return (
        not isinstance(diarization, dict)
        or diarization.get("recognize_saved_speakers") is not False
    )


def voice_recognition_model(preferences: dict[str, Any]) -> VoiceRecognitionModel:
    """Resolve the nominal model without treating merged Sherpa defaults as saved choices."""
    legacy = preferences.get("diarization")
    for model in (
        preferences.get("voice_recognition_model"),
        legacy.get("embedding_model") if isinstance(legacy, dict) else None,
    ):
        if model == "3d-speaker":
            return "3d-speaker"
        if model == "nemo-titanet":
            return "nemo-titanet"
    return DEFAULT_VOICE_RECOGNITION_MODEL
