"""Word Error Rate via jiwer.

Normalization is deliberately light — lowercase + strip punctuation + collapse
whitespace. We do NOT apply language-specific normalizers because we want
WER comparable across English/Swedish/Arabic without per-language code paths.
"""

import re
import string


_PUNCT_RE = re.compile(f"[{re.escape(string.punctuation)}–—…«»„“”‘’]")
_WS_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Case-fold, strip punctuation, collapse whitespace.

    Preserves accented characters (å, ä, ö, é, etc.) — critical for Swedish
    and other non-English languages.
    """
    text = text.casefold()
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text


def compute_wer(reference: str, hypothesis: str) -> float:
    """Return WER as a fraction (0.0 = perfect, 1.0 = totally wrong).

    Both inputs are normalized before comparison. Empty-reference edge case
    returns 1.0 if hypothesis is non-empty, 0.0 otherwise.
    """
    import jiwer

    ref = normalize_text(reference)
    hyp = normalize_text(hypothesis)

    if not ref:
        return 0.0 if not hyp else 1.0

    return jiwer.wer(ref, hyp)
