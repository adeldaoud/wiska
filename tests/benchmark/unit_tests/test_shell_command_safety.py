# -*- coding: utf-8 -*-
"""#93: dictated text must never be parsed by a shell.

build_shell_argv tokenizes the shell_command template once and substitutes
{text}/{mode} per token, so spoken metacharacters land inside a single argv
element instead of being executed.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from utils import build_shell_argv  # noqa: E402


def test_metacharacters_stay_inside_one_argument():
    """A spoken '&' must not become a command
    separator."""
    argv = build_shell_argv("notify.exe {text}", "hello & del important", "dictation")
    assert argv == ["notify.exe", "hello & del important"], f"got {argv}"


def test_redirection_and_pipes_are_inert_content():
    argv = build_shell_argv("log.exe {text}", "x > c:\\evil.bat | whoami", "notes")
    assert len(argv) == 2
    assert argv[1] == "x > c:\\evil.bat | whoami"


def test_quoted_windows_path_is_one_element():
    argv = build_shell_argv('"C:\\Program Files\\My App\\tool.exe" {text}', "hi", "code")
    assert argv[0] == "C:\\Program Files\\My App\\tool.exe", f"got {argv[0]!r}"
    assert argv[1] == "hi"


def test_mode_placeholder_substitution():
    argv = build_shell_argv("router.exe --mode {mode} --body {text}", "text here", "email")
    assert argv == ["router.exe", "--mode", "email", "--body", "text here"]


def test_multiple_placeholder_tokens():
    argv = build_shell_argv("a.exe {text} {text}", "t", "m")
    assert argv == ["a.exe", "t", "t"]


def _run_all():
    import inspect
    this_module = sys.modules[__name__]
    tests = [(name, fn) for name, fn in inspect.getmembers(this_module)
             if name.startswith("test_") and callable(fn)]
    passed = failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({passed + failed} total)")
    return failed == 0


if __name__ == "__main__":
    sys.exit(0 if _run_all() else 1)
