from abc import ABC, abstractmethod
from dataclasses import dataclass

@dataclass
class SpeakerSegment:
    start: float
    end: float
    speaker: str

class DiarizationBackend(ABC):
    @abstractmethod
    def load_model(self, config: dict) -> None: ...
    @abstractmethod
    def diarize(self, audio_path: str, min_speakers: int | None = None, max_speakers: int | None = None) -> list[SpeakerSegment]: ...
