"""Unit tests for metrics — run without any audio files.

Usage:
    python -m pytest tests/benchmark/unit_tests/
    # or
    python tests/benchmark/unit_tests/test_metrics.py
"""

import sys
from pathlib import Path

# Make the package importable when running this file directly
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent))

from tests.benchmark.metrics import compute_wer, normalize_text, compute_pnr, compute_lang_fidelity


def test_normalize_preserves_accents():
    assert normalize_text("På Solgatan!") == "på solgatan"
    assert normalize_text("Brodén, Åström.") == "brodén åström"


def test_wer_perfect():
    assert compute_wer("hello world", "hello world") == 0.0


def test_wer_total_mismatch():
    assert compute_wer("hello world", "goodbye universe") == 1.0


def test_wer_partial():
    # 1 substitution out of 3 words = 1/3
    wer = compute_wer("I went home today", "I went home yesterday")
    assert 0.2 < wer < 0.3, f"expected ~0.25, got {wer}"


def test_wer_swedish_case_and_punct():
    # Normalizer should handle these
    wer = compute_wer(
        "Velora på Solgatan klockan fem",
        "velora på solgatan klockan fem.",
    )
    assert wer == 0.0


def test_pnr_all_found():
    recall, missed = compute_pnr(
        reference="Velora på Solgatan",
        hypothesis="Velora på Solgatan klockan fem",
        proper_nouns=["Velora", "Solgatan"],
    )
    assert recall == 1.0
    assert missed == []


def test_pnr_none_found():
    recall, missed = compute_pnr(
        reference="Velora på Solgatan",
        hypothesis="svåringsgatan är underligt",
        proper_nouns=["Velora", "Solgatan"],
    )
    assert recall == 0.0
    assert set(missed) == {"Velora", "Solgatan"}


def test_pnr_partial():
    recall, missed = compute_pnr(
        reference="Velora på Solgatan",
        hypothesis="Velora på något gata",
        proper_nouns=["Velora", "Solgatan"],
    )
    assert recall == 0.5
    assert missed == ["Solgatan"]


def test_pnr_case_insensitive():
    recall, _ = compute_pnr(
        reference="Darin kommer",
        hypothesis="darin kommer",
        proper_nouns=["Darin"],
    )
    assert recall == 1.0


def test_pnr_inflected_suffix():
    # Swedish inflection: Solgatan -> Solgatans — substring match allows this
    recall, missed = compute_pnr(
        reference="Solgatans bästa",
        hypothesis="Solgatans bästa",
        proper_nouns=["Solgatan"],
    )
    assert recall == 1.0


def test_pnr_empty_list():
    recall, missed = compute_pnr("hello", "world", [])
    assert recall is None
    assert missed == []


def test_lang_fidelity_swedish_stays_swedish():
    # The Gemma bug we had — this is the regression test
    result = compute_lang_fidelity(
        hypothesis="Jag tänkte att vi ska träffas imorgon på Solgatan",
        expected_lang="sv",
    )
    assert result == 1


def test_lang_fidelity_swedish_translated_to_english():
    # What the Gemma bug looked like — must catch this
    result = compute_lang_fidelity(
        hypothesis="I was thinking we could meet tomorrow on Odin's Street",
        expected_lang="sv",
    )
    assert result == 0


def test_lang_fidelity_too_short_returns_none():
    # Don't make false calls on 1-2 word hypotheses
    result = compute_lang_fidelity(hypothesis="hi", expected_lang="en")
    assert result is None


def _run_all():
    """Simple test runner without pytest dep."""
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
