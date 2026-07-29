"""Parakeet TDT 0.6B v3 adapter — mirrors production LocalWisper.

Uses onnx-asr (full-precision by default to match production). Optionally
applies the same fuzzy-matching pass that runs in LocalWisper so we can
measure the end-to-end pipeline, not just raw ASR.
"""

import os
import sys
import time
import wave

import numpy as np

from .base import Adapter, Hypothesis

# Allow importing from src/ so we can reuse vocabulary_matcher
_REPO_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))
if _REPO_SRC not in sys.path:
    sys.path.insert(0, _REPO_SRC)


class ParakeetAdapter(Adapter):
    """Parakeet TDT 0.6B v3 via onnx-asr.

    Args:
        use_fuzzy: if True, applies vocabulary_matcher.correct_proper_nouns
                   on the output using `hotwords` as the vocabulary list.
                   This mirrors production LocalWisper behavior.
        quantization: None (full precision, default), "int8", or "int4"
    """

    def __init__(self, use_fuzzy: bool = True, quantization: str | None = None):
        self.use_fuzzy = use_fuzzy
        self.quantization = quantization
        self.name = f"parakeet+fuzzy" if use_fuzzy else "parakeet-raw"
        if quantization:
            self.name += f"-{quantization}"
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        import onnx_asr
        print(f"[{self.name}] loading Parakeet TDT v3 ({self.quantization or 'fp32'})...", flush=True)
        t0 = time.perf_counter()
        self._model = onnx_asr.load_model(
            "nemo-parakeet-tdt-0.6b-v3",
            quantization=self.quantization,
        )
        print(f"[{self.name}] loaded in {time.perf_counter() - t0:.1f}s", flush=True)

    def transcribe(
        self,
        audio_path: str,
        language_hint: str | None = None,
        context: str | None = None,
        hotwords: list[str] | None = None,
    ) -> Hypothesis:
        if self._model is None:
            raise RuntimeError("call load() first")

        # Audio duration for RTF — read wav header
        audio_duration = _wav_duration_seconds(audio_path)

        # onnx-asr supports file paths directly
        t0 = time.perf_counter()
        result = self._model.recognize(audio_path)
        elapsed = time.perf_counter() - t0

        text = result.text.strip() if hasattr(result, "text") else str(result).strip()

        # Optional fuzzy correction — same logic as production
        fuzzy_corrections: list = []
        if self.use_fuzzy and hotwords:
            from vocabulary_matcher import correct_proper_nouns
            text, fuzzy_corrections = correct_proper_nouns(text, hotwords)

        return Hypothesis(
            text=text,
            latency_s=elapsed,
            audio_duration_s=audio_duration,
            meta={"quantization": self.quantization or "fp32",
                  "use_fuzzy": self.use_fuzzy,
                  "hotwords_count": len(hotwords) if hotwords else 0,
                  "fuzzy_corrections": fuzzy_corrections},
        )


def _wav_duration_seconds(path: str) -> float:
    """Read WAV header to get duration without loading full audio."""
    try:
        with wave.open(path, "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            return frames / rate if rate > 0 else 0.0
    except Exception:
        return 0.0
