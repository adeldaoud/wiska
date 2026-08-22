from .base import DiarizationBackend, SpeakerSegment
from .pyannote_backend import PyannoteDiarizationBackend

def create_backend(config: dict) -> DiarizationBackend:
    backend_name = config.get("backend", "pyannote")
    if backend_name == "pyannote":
        return PyannoteDiarizationBackend()
    else:
        raise ValueError(f"Unknown diarization backend: '{backend_name}'. Available: pyannote")
