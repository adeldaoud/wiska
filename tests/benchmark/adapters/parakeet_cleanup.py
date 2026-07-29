"""Parakeet + fuzzy + Smart Cleanup adapter — full pipeline including Gemma.

This is the testbed's empirical answer to the question "does Smart Cleanup
help?" Rather than only testing Parakeet+fuzzy (which the production benchmark
runs today), this adapter runs the FULL post-processing chain that the live
app would run when ai_processing.enabled = true:

    audio
       │
       v
    Parakeet TDT v3
       │  parakeet_raw
       v
    vocabulary_matcher.correct_proper_nouns(text, hotwords)
       │  fuzzy_corrected
       v
    AIProcessor.process(text, prompt) via local Gemma 4
       │  cleanup_attempt
       v
    result_thread._validate_cleanup(...)
       │  accepted -> use cleanup
       │  rejected -> use fuzzy_corrected
       v
    pipeline_final

This adapter does NOT modify the running LocalWisper or its config. It's a
pure sandbox — loads its own AIProcessor instance (sharing Gemma weights via
the existing _shared_llm mechanism), runs the chain, returns the result.

Run head-to-head against the baseline to measure cleanup's actual value:

    python -m tests.benchmark run --manifest swedish.jsonl \\
        --adapter parakeet+fuzzy \\
        --adapter parakeet+fuzzy+cleanup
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


# Default cleanup prompt — mirrors the production prompt from src/config.yaml
# (kept inline here rather than reading config so the adapter is self-contained
# and the benchmark is reproducible regardless of the user's local config tweaks)
DEFAULT_CLEANUP_PROMPT = """You are a STRICT dictation cleanup tool. Your only job is to remove filler words and fix obvious punctuation/capitalization in the user's transcribed speech.

ABSOLUTE RULES:
1. Output MUST be in the SAME language as the input. NEVER translate. If input is Swedish, output is Swedish. If English, English.
2. Preserve every proper noun, name, place, and technical term EXACTLY as written.
3. Do NOT paraphrase, summarize, rewrite, or change meaning.
4. Do NOT add any new information or words that were not in the input.
5. Only remove obvious fillers (English: um, uh, eh, like, you know; Swedish: öh, eh, alltså, typ, liksom, ba, asså).
6. Lightly fix punctuation, capitalization, and obvious grammar slips.
7. If the text is already clean, output it unchanged.
8. Output ONLY the cleaned text. No quotes, no explanations, no commentary.

Now clean this text. Output ONLY the cleaned text in the SAME language as the input:"""


class ParakeetWithCleanupAdapter(Adapter):
    """Parakeet + fuzzy + Gemma cleanup with safety wrapper.

    Mirrors the full live-app post-processing chain. Use to benchmark
    'cleanup ON' empirically vs the default 'cleanup OFF' baseline.

    prompt_variant:
      "default" — the production prompt (no explicit name preservation).
      "explicit_names" — additionally injects "DO NOT REMOVE OR ALTER THESE
                         NAMES: <list>" when proper nouns are present in
                         the per-clip hotwords. Tests whether explicit
                         negative instructions reduce Gemma's noun-dropping
                         rate observed in the prompt-A baseline.
    """

    def __init__(self, quantization: str | None = None,
                 prompt_variant: str = "default"):
        self.quantization = quantization
        self.prompt_variant = prompt_variant
        suffix = "" if prompt_variant == "default" else f"-{prompt_variant}"
        self.name = f"parakeet+fuzzy+cleanup{suffix}"
        self._model = None
        self._ai_processor = None

    def load(self) -> None:
        if self._model is None:
            import onnx_asr
            print(f"[{self.name}] loading Parakeet TDT v3 ({self.quantization or 'fp32'})...", flush=True)
            t0 = time.perf_counter()
            self._model = onnx_asr.load_model(
                "nemo-parakeet-tdt-0.6b-v3",
                quantization=self.quantization,
            )
            print(f"[{self.name}] Parakeet loaded in {time.perf_counter() - t0:.1f}s", flush=True)

        if self._ai_processor is None:
            print(f"[{self.name}] loading Gemma 4 (shared)...", flush=True)
            t0 = time.perf_counter()
            from postprocessing.ai_processor import AIProcessor
            AIProcessor.preload()
            # Use a config that forces ai_processing enabled regardless of user config
            self._ai_processor = AIProcessor({
                "enabled": True,
                "provider": "local",
                "system_prompt": DEFAULT_CLEANUP_PROMPT,
            })
            print(f"[{self.name}] Gemma loaded/attached in {time.perf_counter() - t0:.1f}s", flush=True)

    def transcribe(
        self,
        audio_path: str,
        language_hint: str | None = None,
        context: str | None = None,
        hotwords: list[str] | None = None,
    ) -> Hypothesis:
        if self._model is None or self._ai_processor is None:
            raise RuntimeError("call load() first")

        audio_duration = _wav_duration_seconds(audio_path)

        t0 = time.perf_counter()
        result = self._model.recognize(audio_path)
        t_transcribe = time.perf_counter() - t0
        parakeet_raw = result.text.strip() if hasattr(result, "text") else str(result).strip()

        # Stage 2: fuzzy match
        t0 = time.perf_counter()
        fuzzy_corrections = []
        fuzzy_text = parakeet_raw
        if hotwords:
            from vocabulary_matcher import correct_proper_nouns
            fuzzy_text, fuzzy_corrections = correct_proper_nouns(parakeet_raw, hotwords)
        t_fuzzy = time.perf_counter() - t0

        # Stage 3: Gemma cleanup with safety wrapper
        t0 = time.perf_counter()
        lang_label = "Swedish" if language_hint == "sv" else "English" if language_hint == "en" else "unknown"
        cleanup_prompt = DEFAULT_CLEANUP_PROMPT
        if language_hint:
            cleanup_prompt += f"\n\nIMPORTANT: This text is in {lang_label}. Your output MUST be in {lang_label}."

        # Variant B — explicit name preservation. Tests whether listing the
        # exact names that must NOT be touched reduces Gemma's noun-dropping
        # rate (observed at 60% on prompt-A in the 2026-04-15 baseline).
        if self.prompt_variant == "explicit_names" and hotwords:
            names_str = ", ".join(hotwords[:30])  # cap to avoid prompt explosion
            cleanup_prompt += (
                f"\n\nCRITICAL: The following names appear in this text and MUST be "
                f"preserved CHARACTER-FOR-CHARACTER in the output. Do NOT shorten, "
                f"abbreviate, translate, or alter them in any way. Output them exactly "
                f"as written below:\n"
                f"{names_str}\n"
                f"If you cannot output every one of these names exactly as listed, "
                f"return the input text unchanged."
            )

        cleanup_attempt = ""
        cleanup_outcome = "skipped"
        try:
            cleanup_attempt = self._ai_processor.process(fuzzy_text, system_prompt=cleanup_prompt)
            from result_thread import _validate_cleanup
            final_text, accepted, reason = _validate_cleanup(
                raw_text=fuzzy_text,
                cleanup_text=cleanup_attempt,
                expected_lang=language_hint,
                proper_nouns=hotwords,
            )
            cleanup_outcome = reason
        except Exception as e:
            logger.warning("cleanup stage failed (%s) — falling back to fuzzy_text", e)
            final_text = fuzzy_text
            cleanup_outcome = "rejected_exception"
        t_cleanup = time.perf_counter() - t0

        total_elapsed = t_transcribe + t_fuzzy + t_cleanup

        return Hypothesis(
            text=final_text,
            latency_s=total_elapsed,
            audio_duration_s=audio_duration,
            meta={
                "quantization": self.quantization or "fp32",
                "use_fuzzy": True,
                "hotwords_count": len(hotwords) if hotwords else 0,
                "fuzzy_corrections": fuzzy_corrections,
                "parakeet_raw": parakeet_raw,
                "fuzzy_text": fuzzy_text,
                "cleanup_attempt": cleanup_attempt,
                "cleanup_outcome": cleanup_outcome,
                "t_transcribe_ms": t_transcribe * 1000,
                "t_fuzzy_ms": t_fuzzy * 1000,
                "t_cleanup_ms": t_cleanup * 1000,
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
