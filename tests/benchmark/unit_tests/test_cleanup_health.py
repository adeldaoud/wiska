# -*- coding: utf-8 -*-
"""The Smart Cleanup health monitor must give positive proof once and
loud failure once — never spam, never stay silent while broken."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

import result_thread as rt  # noqa: E402
from result_thread import _cleanup_health_event  # noqa: E402


def _reset():
    rt._CLEANUP_HEALTH.update({"success_seen": False, "fail_streak": 0, "warned": False})


def test_first_success_is_verified_once():
    _reset()
    assert _cleanup_health_event("accepted", True) == "verified"
    assert _cleanup_health_event("accepted", True) is None
    assert _cleanup_health_event("accepted_keep_shortcut", True) is None


def test_two_silent_failures_warn_once():
    _reset()
    assert _cleanup_health_event("rejected_silent_failure_suspected", False) is None
    assert _cleanup_health_event("rejected_silent_failure_suspected", False) == "failing"
    assert _cleanup_health_event("rejected_silent_failure_suspected", False) is None


def test_success_resets_fail_streak():
    _reset()
    assert _cleanup_health_event("rejected_silent_failure_suspected", False) is None
    assert _cleanup_health_event("accepted", True) == "verified"
    assert _cleanup_health_event("rejected_silent_failure_suspected", False) is None


def test_other_rejections_do_not_warn():
    """Language flips, content drift etc. are quality rejections, not provider
    death — the failing balloon is only for silent failures."""
    _reset()
    for _ in range(4):
        assert _cleanup_health_event("rejected_language_flip", False) is None
        assert _cleanup_health_event("rejected_content_drift", False) is None


def _run_all():
    import inspect
    this_module = sys.modules[__name__]
    tests = [(n, f) for n, f in inspect.getmembers(this_module)
             if n.startswith("test_") and callable(f)]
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
