"""Language fidelity — catch LLM post-processors that translate the output.

This is the metric that would have caught the Gemma bug where Swedish
dictation got rewritten into English. We detect the language of the
hypothesis and compare to the expected language from the manifest.

Uses langdetect (pure Python, no binary deps). For short strings or
uncertain detections, returns None rather than a false signal.
"""

import logging

logger = logging.getLogger(__name__)


def detect_language(text: str) -> str | None:
    """Return ISO 639-1 code of detected language, or None on low confidence.

    Very short strings (<3 words) can't be reliably detected — returns None.
    """
    if not text or len(text.split()) < 3:
        return None
    try:
        from langdetect import detect, DetectorFactory
        DetectorFactory.seed = 0  # deterministic
        return detect(text)
    except ImportError:
        logger.warning("langdetect not installed — skipping language detection")
        return None
    except Exception as e:
        logger.debug("language detection failed: %s", e)
        return None


def compute_lang_fidelity(
    hypothesis: str,
    expected_lang: str,
) -> int | None:
    """Return 1 if hypothesis is in expected_lang, 0 if not, None if undetectable.

    `None` means "too short to tell" — the aggregator should skip it rather
    than count as a pass or fail.
    """
    detected = detect_language(hypothesis)
    if detected is None:
        return None
    return 1 if detected == expected_lang else 0
