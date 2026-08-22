import logging
import subprocess
from typing import Iterator
import numpy as np

from .base import TranscriptionBackend, TranscriptionResult, TranscriptionSegment

logger = logging.getLogger("wiska")


def _find_best_gpu() -> int:
    """Return the index of the GPU with the most free memory."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,nounits,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            free_memory = [int(x.strip()) for x in result.stdout.strip().split("\n")]
            best = free_memory.index(max(free_memory))
            logger.debug("GPU free memory (MiB): %s — selecting GPU %d", free_memory, best)
            return best
    except Exception as exc:
        logger.debug("Could not query nvidia-smi for GPU selection: %s", exc)
    return 0


def detect_hardware() -> dict:
    """Auto-detect the best available compute device.

    Returns a dict with keys: device, device_index, compute_type.
    Prefers CUDA with float16 when available, falls back to CPU int8.
    """
    try:
        import ctranslate2

        supported = ctranslate2.get_supported_compute_types("cuda")
        if "float16" in supported or "int8_float16" in supported:
            device_index = _find_best_gpu()
            logger.info("CUDA available — using GPU %d with float16", device_index)
            return {"device": "cuda", "device_index": device_index, "compute_type": "float16"}
    except Exception as exc:
        logger.debug("CUDA check failed: %s", exc)

    logger.info("Falling back to CPU with int8")
    return {"device": "cpu", "device_index": 0, "compute_type": "int8"}


def _to_float32(audio: np.ndarray) -> np.ndarray:
    """Ensure audio is float32 in [-1, 1] range."""
    if audio.dtype == np.int16:
        return audio.astype(np.float32) / 32768.0
    if audio.dtype != np.float32:
        return audio.astype(np.float32)
    return audio


class WhisperBackend(TranscriptionBackend):
    """faster-whisper based transcription backend."""

    def __init__(self) -> None:
        self.model = None
        self._model_language: str | None = None  # language hint stored during load

    # ------------------------------------------------------------------
    # TranscriptionBackend interface
    # ------------------------------------------------------------------

    def load_model(self, config: dict) -> None:
        """Load the faster-whisper model according to *config*.

        Recognised keys:
          model_size   (str)  — e.g. "tiny", "base", "small", "medium", "large-v3"
          device       (str)  — "auto" | "cuda" | "cpu"
          device_index (int)  — GPU index (only used when device == "cuda")
          compute_type (str)  — "auto" | "float16" | "int8" | ...
          language     (str)  — optional default language hint
        """
        from faster_whisper import WhisperModel

        model_size: str = config.get("model_size", "base")
        device: str = config.get("device", "auto")
        compute_type: str = config.get("compute_type", "auto")
        device_index: int = config.get("device_index", 0)
        self._model_language = config.get("language", None)

        # Resolve "auto" settings
        if device == "auto" or compute_type == "auto":
            hw = detect_hardware()
            if device == "auto":
                device = hw["device"]
                device_index = hw["device_index"]
            if compute_type == "auto":
                compute_type = hw["compute_type"]

        logger.info(
            "Loading faster-whisper model '%s' on %s (index %d) with %s",
            model_size,
            device,
            device_index,
            compute_type,
        )

        try:
            self.model = WhisperModel(
                model_size,
                device=device,
                device_index=device_index,
                compute_type=compute_type,
            )
            logger.info("Model loaded successfully")
        except Exception as exc:
            logger.warning("Failed to load model on %s (%s) — retrying on CPU: %s", device, compute_type, exc)
            # Fall back to CPU int8
            self.model = WhisperModel(model_size, device="cpu", device_index=0, compute_type="int8")
            logger.info("Model loaded on CPU fallback")

    def detect_language(self, audio: np.ndarray) -> tuple[str, float]:
        """Detect the dominant language in *audio*.

        Returns (language_code, confidence) e.g. ("en", 0.97).
        Raises RuntimeError if the model has not been loaded.
        """
        if self.model is None:
            raise RuntimeError("Model not loaded — call load_model() first")

        audio = _to_float32(audio)
        segments_gen, info = self.model.transcribe(audio, language=None, vad_filter=True)
        # Consume at least the first segment to ensure info is populated
        try:
            next(segments_gen)
        except StopIteration:
            pass

        return info.language, info.language_probability

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        beam_size: int = 5,
        initial_prompt: str | None = None,
    ) -> TranscriptionResult:
        """Transcribe *audio* (numpy array) and return a TranscriptionResult.

        Raises RuntimeError if the model has not been loaded.
        """
        if self.model is None:
            raise RuntimeError("Model not loaded — call load_model() first")

        audio = _to_float32(audio)
        effective_language = language or self._model_language

        segments_gen, info = self.model.transcribe(
            audio,
            language=effective_language,
            vad_filter=True,
            beam_size=beam_size,
            initial_prompt=initial_prompt,
        )

        segments: list[TranscriptionSegment] = []
        full_text_parts: list[str] = []

        for seg in segments_gen:
            text = seg.text.strip()
            segments.append(
                TranscriptionSegment(
                    start=seg.start,
                    end=seg.end,
                    text=text,
                    language=info.language,
                )
            )
            full_text_parts.append(text)

        full_text = " ".join(full_text_parts)

        return TranscriptionResult(
            text=full_text,
            language=info.language,
            language_confidence=info.language_probability,
            segments=segments,
        )

    def transcribe_stream(
        self,
        audio: np.ndarray,
        language: str | None = None,
        beam_size: int = 1,
        initial_prompt: str | None = None,
    ) -> Iterator[TranscriptionSegment]:
        """Yield TranscriptionSegments as soon as faster-whisper produces them."""
        if self.model is None:
            raise RuntimeError("Model not loaded — call load_model() first")

        audio = _to_float32(audio)
        effective_language = language or self._model_language

        segments_gen, info = self.model.transcribe(
            audio,
            language=effective_language,
            vad_filter=True,
            beam_size=beam_size,
            initial_prompt=initial_prompt,
        )

        for seg in segments_gen:
            yield TranscriptionSegment(
                start=seg.start,
                end=seg.end,
                text=seg.text.strip(),
                language=info.language,
            )

    def transcribe_file(
        self, file_path: str, language: str | None = None
    ) -> list[TranscriptionSegment]:
        """Transcribe an audio file at *file_path*.

        Returns a list of TranscriptionSegment objects.
        Raises RuntimeError if the model has not been loaded.
        """
        if self.model is None:
            raise RuntimeError("Model not loaded — call load_model() first")

        effective_language = language or self._model_language

        segments_gen, info = self.model.transcribe(
            file_path,
            language=effective_language,
            vad_filter=True,
        )

        segments: list[TranscriptionSegment] = []
        for seg in segments_gen:
            segments.append(
                TranscriptionSegment(
                    start=seg.start,
                    end=seg.end,
                    text=seg.text.strip(),
                    language=info.language,
                )
            )

        return segments
