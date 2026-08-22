from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterator
import numpy as np


@dataclass
class TranscriptionSegment:
    start: float
    end: float
    text: str
    language: str


@dataclass
class TranscriptionResult:
    text: str
    language: str
    language_confidence: float
    segments: list


class TranscriptionBackend(ABC):
    @abstractmethod
    def load_model(self, config: dict) -> None: ...

    @abstractmethod
    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        beam_size: int = 5,
        initial_prompt: str | None = None,
    ) -> TranscriptionResult: ...

    @abstractmethod
    def transcribe_file(self, file_path: str, language: str | None = None) -> list[TranscriptionSegment]: ...

    @abstractmethod
    def detect_language(self, audio: np.ndarray) -> tuple[str, float]: ...

    def transcribe_stream(
        self,
        audio: np.ndarray,
        language: str | None = None,
        beam_size: int = 1,
        initial_prompt: str | None = None,
    ) -> Iterator[TranscriptionSegment]:
        """Yield TranscriptionSegments one at a time as they become available."""
        result = self.transcribe(audio, language=language, beam_size=beam_size, initial_prompt=initial_prompt)
        for seg in result.segments:
            yield seg
