"""Small, dependency-free configuration helpers for file transcription."""


def configured_model_name(transcription_config: dict | None) -> str:
    """Return the model identifier used by the backend and transcript metadata."""
    config = transcription_config or {}
    return config.get("model_size") or config.get("model") or "large-v3-turbo"
