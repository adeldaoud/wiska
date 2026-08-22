from .base import TranscriptionBackend, TranscriptionResult, TranscriptionSegment
from .whisper_backend import WhisperBackend


def create_backend(config: dict) -> TranscriptionBackend:
    """Instantiate and return a TranscriptionBackend from *config*.

    The ``backend`` key selects the implementation (default: "whisper").
    The returned backend is NOT yet loaded — call ``backend.load_model(config)``
    before transcribing.
    """
    backend_name = config.get("backend", "whisper")
    if backend_name == "whisper":
        return WhisperBackend()
    elif backend_name == "parakeet":
        from .parakeet_backend import ParakeetBackend
        return ParakeetBackend()
    else:
        raise ValueError(
            f"Unknown transcription backend: '{backend_name}'. Available: whisper, parakeet"
        )


__all__ = [
    "TranscriptionBackend",
    "TranscriptionResult",
    "TranscriptionSegment",
    "WhisperBackend",
    "create_backend",
]
