"""Metrics for ASR benchmarking.

Phase 1 provides:
  - WER (standard Word Error Rate via jiwer)
  - PNR (Proper-Noun Recall — our custom metric)
  - Language fidelity (catches LLM translation bugs)

Phase 3 will add cleanup safety (embedding-based meaning preservation).
"""

from .wer import compute_wer, normalize_text
from .pnr import compute_pnr
from .langid import compute_lang_fidelity, detect_language

__all__ = [
    "compute_wer",
    "normalize_text",
    "compute_pnr",
    "compute_lang_fidelity",
    "detect_language",
]
