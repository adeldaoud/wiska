"""Unit tests for Outlook reply-draft body parser.

These tests don't require Outlook to be running — they exercise the pure
parsing function directly against realistic quoted-email bodies.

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
From: Nils Anden <nils.anden@example.edu>
Sent: Monday, April 14, 2026 10:30 AM
To: Taylor Quinn <taylor.quinn@example.edu>
Subject: Nils Project Meeting

Hi Taylor, can we meet next week?
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Nils Anden", f"got name={name!r}"
    assert addr == "nils.anden@example.edu", f"got addr={addr!r}"


def test_parses_mailto_brackets():
    body = """Reply text.

From: Annika Bergfors [mailto:annika.bergfors@example.edu]
Sent: Saturday
To: me
Subject: RE: something
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Annika Bergfors", f"got name={name!r}"
    assert addr == "annika.bergfors@example.edu", f"got addr={addr!r}"


def test_parses_swedish_header():
    body = """Svar

Från: Stellan Ek <stellan.ek@example.edu>
Skickat: måndag
Till: Taylor
Ämne: Financial calculation
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Stellan Ek", f"got name={name!r}"
    assert addr == "stellan.ek@example.edu", f"got addr={addr!r}"


def test_parses_quoted_name_with_comma():
    body = """\n\nFrom: "Lund, Toby" <toby.lund@example.edu>\nSubject: test"""
    name, addr = parse_original_sender_from_body(body)
    assert "Lund" in name, f"got name={name!r}"
    assert addr == "toby.lund@example.edu", f"got addr={addr!r}"


def test_handles_name_only_no_email():
    # Some plain-text quoting doesn't include the angle-bracket email
    body = """Reply.

From: Annika Bergfors
Some body...
"""
    name, addr = parse_original_sender_from_body(body)
    assert name == "Annika Bergfors", f"got name={name!r}"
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
