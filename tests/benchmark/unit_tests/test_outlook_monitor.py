"""Unit tests for the Outlook send-monitor liveness + auto-reattach (issue #39).

These tests don't require Outlook to be running — they exercise the pure
logic helpers directly with mocks.

Run: python tests/benchmark/unit_tests/test_outlook_monitor.py
"""

import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))


def test_is_alive_handles_none():
    """A None reference must report not alive without raising."""
    from outlook_send_monitor import _is_alive
    assert _is_alive(None) is False


def test_is_alive_handles_dead_com_object():
    """An object whose .Version raises must report not alive."""
    from outlook_send_monitor import _is_alive

    class DeadCOM:
        @property
        def Version(self):
            raise RuntimeError("COM object disconnected")

    assert _is_alive(DeadCOM()) is False


def test_is_alive_accepts_living_object():
    """An object whose .Version returns successfully must report alive."""
    from outlook_send_monitor import _is_alive

    class LivingCOM:
        Version = "16.0.99999.99999"

    assert _is_alive(LivingCOM()) is True


def test_is_attached_initial_state_is_false():
    """Before any attach attempt, monitor reports not attached."""
    from outlook_send_monitor import is_attached, _attached_state
    # Reset state for test isolation
    _attached_state.clear()
    _attached_state.update({"attached": False, "last_check_ts": 0.0, "last_attached_ts": 0.0})
    assert is_attached() is False


def test_attached_state_returns_snapshot_dict():
    """attached_state() must return a dict copy that callers can read freely."""
    from outlook_send_monitor import attached_state, _attached_state
    _attached_state.clear()
    _attached_state.update({"attached": True, "last_check_ts": 1234.0, "last_attached_ts": 5678.0})
    snap = attached_state()
    assert snap["attached"] is True
    assert snap["last_check_ts"] == 1234.0
    assert snap["last_attached_ts"] == 5678.0
    # Mutating the snapshot must not affect internal state
    snap["attached"] = False
    assert _attached_state["attached"] is True


def test_ensure_attached_handles_no_corpus_root():
    """ensure_attached_for_dictation handles the 'not yet initialized' case gracefully."""
    from outlook_send_monitor import ensure_attached_for_dictation, _attached_state
    _attached_state.clear()
    _attached_state.update({"attached": False, "outlook_ref": None, "corpus_root": None})
    ok, reason = ensure_attached_for_dictation()
    assert ok is False
    assert reason == "no_corpus_root"


def test_force_reattach_falls_back_gracefully_when_no_outlook():
    """force_reattach in clean state returns False (no Outlook to attach to, in test env)."""
    from outlook_send_monitor import force_reattach, _attached_state
    _attached_state.clear()
    _attached_state.update({"attached": False, "outlook_ref": None, "corpus_root": None})
    # No outlook + no corpus_root → attach will fail cleanly
    result = force_reattach()
    assert result is False


def test_classify_outcome_kept_verbatim():
    """Paste appearing verbatim in final body → kept_verbatim."""
    from outlook_send_monitor import _classify_outcome
    pasted = "Hi Casey, thanks for the meeting notes."
    final = "Hi Casey, thanks for the meeting notes. See you Friday."
    result = _classify_outcome(pasted, final)
    assert result["outcome"] == "kept_verbatim", result
    assert result["match_confidence"] >= 95


def test_classify_outcome_kept_with_edits():
    """Paste with light edits → kept_with_edits."""
    from outlook_send_monitor import _classify_outcome
    pasted = "I think we should reschedule the meeting to next Tuesday afternoon."
    # Light edit: swap "reschedule"→"move" and "afternoon"→"morning"
    final = "I think we should move the meeting to next Tuesday morning."
    result = _classify_outcome(pasted, final)
    assert result["outcome"] == "kept_with_edits", result
    assert 60 <= result["match_confidence"] < 100


def test_classify_one_letter_name_fix_is_not_verbatim():
    """A one-letter synthetic name fix can score above 98%; similarity must
    not erase the fact that the user corrected it before sending."""
    from outlook_send_monitor import _classify_outcome
    pasted = ("Thanks Ona for sending the schedule. I moved two sessions and "
              "added a room note. ")
    final = ("Thanks Ova for sending the schedule. I moved two sessions and "
             "added a room note.")
    result = _classify_outcome(pasted, final)
    assert result["match_confidence"] >= 95, result
    assert result["outcome"] == "kept_with_edits", result


def test_classify_trailing_whitespace_only_is_verbatim():
    from outlook_send_monitor import _classify_outcome
    result = _classify_outcome("Exact text. ", "Exact text.")
    assert result["outcome"] == "kept_verbatim", result


def test_classify_outcome_discarded():
    """Paste totally rewritten → discarded (or at worst kept_partial)."""
    from outlook_send_monitor import _classify_outcome
    # Pick texts that share as few character n-grams as possible.
    pasted = "zzz qqq xxx yyy vvv bbb"
    final = "Hello Casey, happy birthday!"
    result = _classify_outcome(pasted, final)
    assert result["outcome"] == "discarded", result
    assert result["match_confidence"] < 40


def test_classify_outcome_empty_inputs():
    """Empty paste → empty_paste; empty final → discarded."""
    from outlook_send_monitor import _classify_outcome
    assert _classify_outcome("", "Whatever")["outcome"] == "empty_paste"
    assert _classify_outcome("Something I dictated", "")["outcome"] == "discarded"


def test_count_outcomes_rollup():
    """_count_outcomes aggregates a list of classified pastes."""
    from outlook_send_monitor import _count_outcomes
    cds = [
        {"outcome": "kept_verbatim"},
        {"outcome": "kept_verbatim"},
        {"outcome": "kept_with_edits"},
        {"outcome": "discarded"},
    ]
    counts = _count_outcomes(cds)
    assert counts["kept_verbatim"] == 2
    assert counts["kept_with_edits"] == 1
    assert counts["discarded"] == 1
    assert counts["kept_partial"] == 0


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
