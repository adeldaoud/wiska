"""NVIDIA Canary 1B v2 adapter — same onnx-asr runtime as Parakeet but
with the larger Canary model. The audit (#24) called Canary "the quality
ceiling for open Swedish" — this adapter exposes it for empirical comparison
against Parakeet 0.6B v3 on the same audio.

Like Parakeet, Canary doesn't have a clean initial_prompt mechanism in the
onnx-asr wrapper, so context biasing here is post-hoc fuzzy matching just
like ParakeetAdapter — keeps the comparison apples-to-apples on the
context-injection axis (only the acoustic model changes).
"""

import logging
import os
import sys
import time
import wave

import numpy as np

from .base import Adapter, Hypothesis

_REPO_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))
if _REPO_SRC not in sys.path:
    sys.path.insert(0, _REPO_SRC)

logger = logging.getLogger("localwisper.testbed")

MODEL_NAME = "istupakov/canary-1b-v2-onnx"


class CanaryAdapter(Adapter):
    """NVIDIA Canary 1B v2 via onnx-asr.

    Bigger sibling of Parakeet (1B params vs 0.6B). The 2509.14128 paper
    benchmarked Canary-1B-v2 at average 8.1% WER on FLEURS+MLS+CoVoST
    across 25 languages, beating Whisper-large-v3's 9.9% — but at higher
    compute cost. Worth knowing whether the gain shows up on YOUR Swedish
    dictation corpus, or whether it's noise.
    """

    def __init__(self, use_fuzzy: bool = True):
        self.use_fuzzy = use_fuzzy
        suffix = "+fuzzy" if use_fuzzy else "-raw"
        self.name = f"canary-1b-v2{suffix}"
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        import onnx_asr
        print(f"[{self.name}] loading Canary 1B v2 (fp32)...", flush=True)
        t0 = time.perf_counter()
        self._model = onnx_asr.load_model(MODEL_NAME)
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

        audio_duration = _wav_duration_seconds(audio_path)

        t0 = time.perf_counter()
        result = self._model.recognize(audio_path)
        elapsed = time.perf_counter() - t0
        text = result.text.strip() if hasattr(result, "text") else str(result).strip()

        # Optional fuzzy correction — same logic as ParakeetAdapter
        fuzzy_corrections = []
        if self.use_fuzzy and hotwords:
            from vocabulary_matcher import correct_proper_nouns
            text, fuzzy_corrections = correct_proper_nouns(text, hotwords)

        return Hypothesis(
            text=text,
            latency_s=elapsed,
            audio_duration_s=audio_duration,
            meta={
                "model_id": MODEL_NAME,
                "use_fuzzy": self.use_fuzzy,
                "hotwords_count": len(hotwords) if hotwords else 0,
                "fuzzy_corrections": fuzzy_corrections,
            },
        )


def _wav_duration_seconds(path: str) -> float:
    try:
        with wave.open(path, "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            return frames / rate if rate > 0 else 0.0
    except Exception:
        return 0.0
