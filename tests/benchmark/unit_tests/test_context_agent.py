"""Unit tests for context agent — language + style detection (#13).

Run: python tests/benchmark/unit_tests/test_context_agent.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

from context_agent import _detect_context_language, _detect_style


def test_detect_swedish_email():
    text = ("Hej Taylor,\n\nTack för att du kom på mötet igår. "
            "Jag skickar presentationen inom kort.\n\nMvh,\nCasey")
    lang = _detect_context_language(text, allowed_languages={'en', 'sv'})
    assert lang == 'sv', f"expected 'sv', got {lang!r}"


def test_detect_english_email():
    text = ("Dear Professor Quinn,\n\nThank you for the meeting yesterday. "
            "I will send the presentation shortly.\n\nBest regards,\nCasey")
    lang = _detect_context_language(text, allowed_languages={'en', 'sv'})
    assert lang == 'en', f"expected 'en', got {lang!r}"


def test_detect_language_too_short():
    """Short text → no suggestion (unreliable detection)."""
    lang = _detect_context_language("Hi there")
    assert lang == '', f"expected empty, got {lang!r}"


def test_detect_language_empty():
    lang = _detect_context_language("")
    assert lang == '', f"expected empty, got {lang!r}"


def test_style_formal_from_email():
    text = "Dear Professor Quinn,\n\nI would like to kindly request...\n\nBest regards,\nCasey"
    style = _detect_style("OUTLOOK.EXE", text)
    assert style == 'formal', f"expected 'formal', got {style!r}"


def test_style_casual_from_email():
    text = "Hej!\n\nTack för igår, det var awesome!\n\nKram,\nCasey"
    style = _detect_style("OUTLOOK.EXE", text)
    assert style == 'casual', f"expected 'casual', got {style!r}"


def test_style_casual_from_slack():
    """Slack is always casual regardless of text."""
    style = _detect_style("slack.exe", "Dear Professor Smith, I hereby request...")
    assert style == 'casual', f"expected 'casual', got {style!r}"


def test_style_neutral_from_terminal():
    """Terminal/code apps are always neutral."""
    style = _detect_style("WindowsTerminal.exe", "Dear Professor Smith...")
    assert style == 'neutral', f"expected 'neutral', got {style!r}"


def test_style_neutral_when_no_signals():
    """Generic text with no formal/casual indicators → neutral."""
    text = "Here is the agenda for the meeting on Friday. We will discuss the project timeline."
    style = _detect_style("OUTLOOK.EXE", text)
    assert style == 'neutral', f"expected 'neutral', got {style!r}"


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
