"""faster-whisper adapter — supports any Whisper model size and Whisper-derived
fine-tunes (KB-Whisper, etc).

Critical difference from ParakeetAdapter: Whisper supports `initial_prompt`,
which is the principled way to inject context (email body, hotwords, names)
at decode time rather than post-hoc via fuzzy matching. This adapter exposes
that mechanism to the testbed so we can compare:

  parakeet+fuzzy      — post-hoc lexical correction (current production)
  whisper+initial_prompt — proactive context biasing at decode time

The two mechanisms have very different failure modes; the testbed is the
empirical answer to which works better on the user's actual corpus.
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


class WhisperAdapter(Adapter):
    """faster-whisper backend — supports initial_prompt for context biasing.

    Args:
        model_size: "tiny", "base", "small", "medium", "large-v3",
                    "large-v3-turbo", or any HuggingFace model id like
                    "KBLab/kb-whisper-small".
        compute_type: "int8" (fast on CPU), "float16" (GPU), "float32".
        use_initial_prompt: if True, the per-clip `context` argument is
                            passed to faster-whisper as initial_prompt.
                            If the context is long, it gets truncated to
                            ~200 chars (Whisper's prompt window is small).
    """

    def __init__(self, model_size: str = "small",
                 compute_type: str = "int8",
                 use_initial_prompt: bool = True,
                 use_fuzzy: bool = False):
        self.model_size = model_size
        self.compute_type = compute_type
        self.use_initial_prompt = use_initial_prompt
        self.use_fuzzy = use_fuzzy
        prompt_tag = "+ip" if use_initial_prompt else ""
        fuzzy_tag = "+fuzzy" if use_fuzzy else ""
        # Sanitize model_size for adapter name
        model_tag = model_size.split("/")[-1] if "/" in model_size else model_size
        self.name = f"whisper-{model_tag}{prompt_tag}{fuzzy_tag}"
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        from faster_whisper import WhisperModel
        print(f"[{self.name}] loading {self.model_size} ({self.compute_type})...", flush=True)
        t0 = time.perf_counter()
        self._model = WhisperModel(
            self.model_size,
            device="cpu",
            compute_type=self.compute_type,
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

        audio_duration = _wav_duration_seconds(audio_path)

        # Build initial_prompt — Whisper conditions on this string
        # Strategy: if hotwords (proper nouns) are available, use those first
        # since they're concise and high-signal. Fall back to context body.
        initial_prompt = None
        if self.use_initial_prompt:
            if hotwords:
                # Comma-separated list of names is what Whisper papers recommend
                initial_prompt = ", ".join(hotwords[:30])
            elif context:
                initial_prompt = context[:200]  # Whisper prompt window is small

        t0 = time.perf_counter()
        segments, info = self._model.transcribe(
            audio_path,
            language=language_hint,
            initial_prompt=initial_prompt,
            beam_size=5,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        # Collect text from generator
        text = " ".join(seg.text.strip() for seg in segments).strip()
        elapsed_transcribe = time.perf_counter() - t0

        # Optional post-hoc fuzzy match on the Whisper output — combines
        # Whisper's prosody/numbers strengths with Parakeet's PN reliability.
        # See cross-backend-A-baseline experiment: Whisper-large gets digits
        # right but mangles names; fuzzy on top fixes the names.
        fuzzy_corrections = []
        if self.use_fuzzy and hotwords:
            from vocabulary_matcher import correct_proper_nouns
            text, fuzzy_corrections = correct_proper_nouns(text, hotwords)

        return Hypothesis(
            text=text,
            latency_s=elapsed_transcribe,
            audio_duration_s=audio_duration,
            meta={
                "model_size": self.model_size,
                "compute_type": self.compute_type,
                "language_detected": getattr(info, "language", None) if hasattr(info, "language") else None,
                "language_probability": getattr(info, "language_probability", None) if hasattr(info, "language_probability") else None,
                "initial_prompt": initial_prompt,
                "initial_prompt_chars": len(initial_prompt) if initial_prompt else 0,
                "use_fuzzy": self.use_fuzzy,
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
