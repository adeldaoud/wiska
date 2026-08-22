"""Unit tests for Outlook reply-draft body parser.

These tests don't require Outlook to be running — they exercise the pure
parsing function directly against representative quoted-email bodies.

Run: python tests/benchmark/unit_tests/test_outlook_parse.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

from context_agent import parse_original_sender_from_body


def test_parses_standard_outlook_reply():
    body = """My reply here.

-----Original Message-----
From: Nilo Arden <nilo.arden@example.edu>
Sent: Monday, April 14, 2026 10:30 AM
To: Taylor Quinn <taylor.quinn@example.edu>
Subject: Nils Project Meeting

Hi Taylor, can we meet next week?
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Nilo Arden", f"got name={name!r}"
    assert addr == "nilo.arden@example.edu", f"got addr={addr!r}"


def test_parses_mailto_brackets():
    body = """Reply text.

From: Sanna Belfor [mailto:sanna.belfor@example.edu]
Sent: Saturday
To: me
Subject: RE: something
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Sanna Belfor", f"got name={name!r}"
    assert addr == "sanna.belfor@example.edu", f"got addr={addr!r}"


def test_parses_swedish_header():
    body = """Svar

Från: Stellan Vale <stellan.vale@example.edu>
Skickat: måndag
Till: Taylor
Ämne: Financial calculation
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Stellan Vale", f"got name={name!r}"
    assert addr == "stellan.vale@example.edu", f"got addr={addr!r}"


def test_parses_quoted_name_with_comma():
    body = """\n\nFrom: "Quill, Toby" <toby.quill@example.edu>\nSubject: test"""
    name, addr = parse_original_sender_from_body(body)
    assert "Quill" in name, f"got name={name!r}"
    assert addr == "toby.quill@example.edu", f"got addr={addr!r}"


def test_handles_name_only_no_email():
    # Some plain-text quoting doesn't include the angle-bracket email
    body = """Reply.

From: Sanna Belfor
Some body...
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Sanna Belfor", f"got name={name!r}"
    assert addr == ""


def test_no_from_line_returns_empty():
    body = "Just a draft with no quoted history at all."
    name, addr = parse_original_sender_from_body(body)
    assert name == ""
    assert addr == ""


def test_empty_body_returns_empty():
    name, addr = parse_original_sender_from_body("")
    assert name == ""
    assert addr == ""
    name, addr = parse_original_sender_from_body(None)
    assert name == ""
    assert addr == ""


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
