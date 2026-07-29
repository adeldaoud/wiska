"""Base adapter interface — every backend implements this."""

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Hypothesis:
    text: str
    latency_s: float       # wall-clock time for this clip only
    audio_duration_s: float  # for RTF computation
    meta: dict             # backend-specific extras (beam size, etc.)

    @property
    def rtf(self) -> float:
        """Real-time factor. <1 means faster than realtime."""
        return self.latency_s / self.audio_duration_s if self.audio_duration_s > 0 else 0.0


class Adapter(ABC):
    """Abstract base for ASR backends.

    Lifecycle:
      1. construct (cheap — no model loading)
      2. load() — heavy, once per run
      3. transcribe() — per-clip
      4. unload() — optional cleanup
    """

    name: str = "abstract"

    @abstractmethod
    def load(self) -> None:
        """Load model weights. Idempotent."""
        ...

    @abstractmethod
    def transcribe(
        self,
        audio_path: str,
        language_hint: str | None = None,
        context: str | None = None,
        hotwords: list[str] | None = None,
    ) -> Hypothesis:
        """Transcribe one audio file.

        Args:
            audio_path: absolute path to a WAV file at any sample rate.
            language_hint: ISO 639-1 code, or None to auto-detect.
            context: free-form text context (emails, documents).
                     Adapters that support `initial_prompt` use this.
            hotwords: list of proper nouns to bias toward.
                      Adapters that support hotword boosting use this.

        Returns:
            Hypothesis with transcribed text + timing metadata.
        """
        ...

    def unload(self) -> None:
        """Optional — release model memory."""
        pass

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} name={self.name!r}>"
