"""Unit tests for audio-quality classification (issue #36).

Verifies the classify_audio_quality function that maps RMS dBFS into
coarse labels for the corpus sidecar and the tray-warning trigger.

Thresholds (loosened 2026-04-15 after false-positive on a laptop mic
that produced perfect Parakeet transcriptions at -47 dBFS):
  - Normal user dictation:  > -48 dBFS
  - Threshold 'quiet':      < -48 dBFS  (raise mic gain — ASR still works)
  - Threshold 'very_quiet': < -55 dBFS  (ASR reliability genuinely drops)
  - Built-in laptop mic at -47 dBFS:    'normal' (was wrongly 'quiet')

Run: python tests/benchmark/unit_tests/test_audio_quality.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

from corpus_logger import classify_audio_quality, RMS_QUIET_DBFS, RMS_VERY_QUIET_DBFS


def test_normal_loudness_is_normal():
    assert classify_audio_quality(-25.0) == "normal"
    assert classify_audio_quality(-30.0) == "normal"
    assert classify_audio_quality(-35.0) == "normal"
    # Regression: real laptop mic at -47 dBFS transcribed perfectly via
    # Parakeet. Must not be flagged 'quiet'.
    assert classify_audio_quality(-47.0) == "normal"
    assert classify_audio_quality(-47.9) == "normal"


def test_quiet_threshold():
    # -48 is the boundary; -49 (just below) should be 'quiet'
    assert classify_audio_quality(-49.0) == "quiet"
    assert classify_audio_quality(-52.0) == "quiet"
    assert classify_audio_quality(-54.9) == "quiet"


def test_very_quiet_threshold():
    # -55 is the very_quiet boundary
    assert classify_audio_quality(-55.1) == "very_quiet"
    assert classify_audio_quality(-60.0) == "very_quiet"
    assert classify_audio_quality(-100.0) == "very_quiet"


def test_just_above_quiet_threshold():
    """-48 should be 'normal' (strict less-than threshold)."""
    assert classify_audio_quality(-48.0) == "normal"


def test_just_above_very_quiet_threshold():
    """-55 should be 'quiet' not 'very_quiet'."""
    assert classify_audio_quality(-55.0) == "quiet"


def test_none_returns_unknown():
    assert classify_audio_quality(None) == "unknown"


def test_nan_returns_unknown():
    assert classify_audio_quality(float('nan')) == "unknown"


def test_thresholds_are_documented_values():
    """Ensure the documented thresholds match the classifier."""
    assert RMS_QUIET_DBFS == -48.0
    assert RMS_VERY_QUIET_DBFS == -55.0


def _run_all():
    import inspect
    this_module = sys.modules[__name__]
    tests = [(name, fn) for name, fn in inspect.getmembers(this_module)
             if name.startswith("test_") and callable(fn)]
    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({len(tests)} total)")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
