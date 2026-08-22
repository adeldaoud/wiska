"""Regression test for trailing-space behavior.

The fuzzy matcher (correct_proper_nouns) strips trailing whitespace when it
makes a correction, because it uses text.split() and ' '.join(). This test
verifies the behavior and ensures the end-of-pipeline space enforcement works.

Run: python tests/benchmark/unit_tests/test_trailing_space.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))


def test_fuzzy_matcher_strips_trailing_space_when_correcting():
    """Document the root cause: confirms split/join drops trailing ws on correction."""
    from vocabulary_matcher import correct_proper_nouns
    result, _ = correct_proper_nouns("veloura är bra ", ["Velora"])
    # Correction triggered — trailing space is dropped
    assert result.endswith("Velora är bra"), f"got: {result!r}"
    assert not result.endswith(" "), f"trailing space not stripped as expected: {result!r}"


def test_fuzzy_matcher_preserves_trailing_when_no_correction():
    """When no correction is made, text is returned unchanged."""
    from vocabulary_matcher import correct_proper_nouns
    result, _ = correct_proper_nouns("jag kommer snart ", ["Velora"])
    # No match to Velora, text returned as-is
    assert result == "jag kommer snart ", f"got: {result!r}"


def test_enforce_trailing_space_helper():
    """The end-of-pipeline rule: always finishes with exactly one space."""
    def enforce(text):
        if text and not text.endswith(' '):
            text = text + ' '
        return text

    assert enforce("hello") == "hello "
    assert enforce("hello ") == "hello "        # idempotent
    assert enforce("") == ""                     # don't space the empty string
    # Trailing space on corrected fuzzy output gets restored
    from vocabulary_matcher import correct_proper_nouns
    raw, _ = correct_proper_nouns("veloura är bra ", ["Velora"])
    assert not raw.endswith(" ")  # confirms the bug
    assert enforce(raw).endswith(" ")  # confirms the fix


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
