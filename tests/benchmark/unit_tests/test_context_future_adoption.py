# -*- coding: utf-8 -*-
"""#80: ResultThread adopts background context detection via a Future.

Covers _resolve_context_future: the bounded, never-raise resolver that runs
AFTER recording ends. A hung Outlook COM read must degrade to contextless
dictation, never stall the paste or raise into ResultThread.run().
"""
import os
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from result_thread import _resolve_context_future  # noqa: E402


class _FakeContext:
    def __init__(self):
        self.proper_nouns = ["Zia-Li Merin"]
        self.vocabulary_boost = "Zia-Li Merin"
        self.mode = "email"


def test_none_future_returns_none():
    assert _resolve_context_future(None) is None


def test_completed_future_returns_context():
    fut = Future()
    ctx = _FakeContext()
    fut.set_result((ctx, None))  # detect_context_async returns (result, vocab_future)
    got = _resolve_context_future(fut)
    assert got is ctx, f"expected the ContextResult back, got {got!r}"


def test_hung_future_times_out_to_none_quickly():
    """A never-completing future (Outlook COM blocked) must return None
    within roughly the timeout, not hang the transcription pipeline."""
    fut = Future()  # never resolved
    t0 = time.perf_counter()
    got = _resolve_context_future(fut, timeout=0.2)
    elapsed = time.perf_counter() - t0
    assert got is None
    assert elapsed < 1.5, f"timeout not honored — took {elapsed:.2f}s"


def test_raising_future_returns_none():
    """An exception inside context detection must not propagate into run()."""
    import result_thread as rt
    rt._CTX_LAST_TIMED_OUT = False
    with ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(lambda: (_ for _ in ()).throw(RuntimeError("COM died")))
        time.sleep(0.05)
        assert _resolve_context_future(fut, timeout=0.5) is None


def test_unhealthy_state_skips_wait_for_pending_future():
    """After one timeout, a pending future is skipped
    instantly instead of waiting the full timeout on every paste."""
    import result_thread as rt
    rt._CTX_LAST_TIMED_OUT = True
    fut = Future()  # never resolved
    t0 = time.perf_counter()
    got = _resolve_context_future(fut, timeout=2.0)
    elapsed = time.perf_counter() - t0
    rt._CTX_LAST_TIMED_OUT = False
    assert got is None
    assert elapsed < 0.3, f"unhealthy skip not instant — took {elapsed:.2f}s"


def test_completed_future_clears_unhealthy_state():
    """A successful adoption resets the sticky timeout flag."""
    import result_thread as rt
    rt._CTX_LAST_TIMED_OUT = True
    fut = Future()
    fut.set_result((_FakeContext(), None))
    got = _resolve_context_future(fut)
    assert got is not None
    assert rt._CTX_LAST_TIMED_OUT is False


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
