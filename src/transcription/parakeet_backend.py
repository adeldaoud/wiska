"""NVIDIA Parakeet TDT 0.6B v3 transcription backend via onnx-asr.

~36x realtime on CPU with INT8 quantization. 10x faster than Whisper
Large V3 Turbo with equal or better accuracy. Supports 25 European
languages including English and Swedish (but not Arabic — falls back
to Whisper for Arabic).
"""

import logging
import time
import numpy as np

from .base import TranscriptionBackend, TranscriptionResult, TranscriptionSegment

logger = logging.getLogger("wiska")

MODEL_NAME = "nemo-parakeet-tdt-0.6b-v3"


class ParakeetBackend(TranscriptionBackend):
    def __init__(self):
        self.model = None
        self._model_with_timestamps = None

    def load_model(self, config: dict) -> None:
        import onnx_asr

        quantization = config.get('compute_type', None)
        if quantization in ('auto', 'default', 'int8'):
            quantization = None  # full precision — better Swedish recognition

        logger.info("Loading Parakeet TDT 0.6B v3 (ONNX, %s)", quantization)
        t0 = time.perf_counter()

        self.model = onnx_asr.load_model(MODEL_NAME, quantization=quantization)
        self._model_with_timestamps = self.model.with_timestamps()

        elapsed = time.perf_counter() - t0
        logger.info("Parakeet loaded in %.1fs", elapsed)

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        beam_size: int = 5,
        initial_prompt: str | None = None,
    ) -> TranscriptionResult:
        if self.model is None:
            raise RuntimeError("Model not loaded — call load_model() first")

        audio_f32 = self._to_float32(audio)

        t0 = time.perf_counter()
        result = self._model_with_timestamps.recognize(audio_f32, sample_rate=16000)
        elapsed = time.perf_counter() - t0

        text = result.text.strip() if hasattr(result, 'text') else str(result).strip()

        segments = []
        if hasattr(result, 'timestamps') and result.timestamps:
            for ts in result.timestamps:
                segments.append(TranscriptionSegment(
                    start=getattr(ts, 'start', 0.0),
                    end=getattr(ts, 'end', 0.0),
                    text=getattr(ts, 'text', ''),
                    language=language or 'en',
                ))

        audio_seconds = len(audio) / 16000
        logger.debug(
            "Parakeet: %.1fs audio in %.2fs (%.1fx realtime)",
            audio_seconds, elapsed, audio_seconds / elapsed if elapsed > 0 else 0,
        )

        return TranscriptionResult(
            text=text,
            language=language or 'en',
            language_confidence=1.0,
            segments=segments,
        )

    def transcribe_file(
        self, file_path: str, language: str | None = None,
    ) -> list[TranscriptionSegment]:
        if self.model is None:
            raise RuntimeError("Model not loaded — call load_model() first")

        result = self._model_with_timestamps.recognize(file_path)
        text = result.text.strip() if hasattr(result, 'text') else str(result).strip()

        segments = []
        if hasattr(result, 'timestamps') and result.timestamps:
            for ts in result.timestamps:
                segments.append(TranscriptionSegment(
                    start=getattr(ts, 'start', 0.0),
                    end=getattr(ts, 'end', 0.0),
                    text=getattr(ts, 'text', ''),
                    language=language or 'en',
                ))
        else:
            segments.append(TranscriptionSegment(
                start=0.0, end=0.0, text=text, language=language or 'en',
            ))
        return segments

    def detect_language(self, audio: np.ndarray) -> tuple[str, float]:
        return ('en', 1.0)

    @staticmethod
    def _to_float32(audio: np.ndarray) -> np.ndarray:
        if audio.dtype == np.int16:
            return audio.astype(np.float32) / 32768.0
        if audio.dtype != np.float32:
            return audio.astype(np.float32)
        return audio
