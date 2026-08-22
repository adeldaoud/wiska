# -*- coding: utf-8 -*-
"""Unit tests for the result-thread side of the #117 Phase B recipient tier.

`name_harness` owns the POLICY (which candidates exist); this module owns the
WIRING (that the press-time To:/Cc: roles actually reach it, unmixed, and that
recipient names join the VERIFY protection set). Both halves are needed: a
synthetic 'Mark' miss is a policy gap, while the 'Zevrin' bystander case is a
wiring gap — the wrong names reached a correct policy.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from name_harness import OFFER  # noqa: E402
from result_thread import _clean_name_list, _harness_preclean  # noqa: E402


def test_clean_name_list_deduplicates_and_trims():
    assert _clean_name_list(["  Ova Hall ", "Ova Hall", "", None, "Mia"]) == [
        "Ova Hall", "Mia"
    ]


def test_harness_preclean_forwards_the_to_role_as_the_recipient_tier():
    """A capitalized common-word source reaches the recipient tier.

    Ambient entities alone leave this at ratio 75 against a 93 bar for a
    capitalized source, which keeps
    'Mark'. The To: line is the whole difference.
    """
    raw = "Thank you so much Mark and for the updates."
    ambient = ["Taylor", "Quinn", "Jalen", "Bayor", "Marius",
               "Patter", "Eland", "Miro", "Marq", "Quill"]

    text, aligned, applied, offers = _harness_preclean(
        raw, ambient, participant_entities_to=["Marq Quill"],
        deterministic_enabled=True)

    assert [(c.source, c.target, c.via, c.kind) for c in aligned] == [
        ("Mark", "Marq", "recipient_vocative", OFFER)
    ], aligned
    # OFFER only: the deterministic layer must not touch the text itself.
    assert text == raw
    assert applied == []
    assert offers == aligned


def test_harness_preclean_without_the_to_role_keeps_the_strict_result():
    raw = "Thank you so much Mark and for the updates."
    ambient = ["Taylor", "Quinn", "Jalen", "Bayor", "Marius",
               "Patter", "Eland", "Miro", "Marq", "Quill"]
    text, aligned, applied, offers = _harness_preclean(
        raw, ambient, deterministic_enabled=True)
    assert aligned == [] and text == raw and applied == [] and offers == []


def test_harness_preclean_keeps_cc_out_of_the_relaxed_target_tier():
    """Cc: is copied, not addressed — source protection only.

    The identical evidence on the Cc: line must NOT unlock the relaxed
    admission that the To: line unlocks; without that asymmetry the tier would
    simply be "anyone on the header", which is ambient evidence again.
    """
    raw = "Thank you so much Mark and for the updates."
    ambient = ["Marq", "Quill"]
    _text, aligned, _applied, _offers = _harness_preclean(
        raw, ambient, participant_entities_cc=["Marq Quill"],
        deterministic_enabled=True)
    assert aligned == [], aligned


def test_formatting_options_preserve_explicit_false_values():
    """Disabled formatting features must reach the processor as False."""
    import result_thread as result_thread_module
    from utils import ConfigManager

    captured = {}

    class FakeFormattingProcessor:
        def __init__(self, **options):
            captured.update(options)

        def process(self, text):
            return text

    values = {
        ("formatting_options", "enabled"): True,
        ("formatting_options", "voice_commands"): False,
        ("formatting_options", "remove_fillers"): False,
        ("formatting_options", "auto_capitalize"): False,
    }
    saved_get_value = ConfigManager.__dict__["get_config_value"]
    saved_get_section = ConfigManager.__dict__["get_config_section"]
    saved_formatter = result_thread_module.FormattingProcessor
    try:
        ConfigManager.get_config_value = classmethod(
            lambda cls, *keys: values.get(tuple(keys)))
        ConfigManager.get_config_section = classmethod(lambda cls, *keys: {})
        result_thread_module.FormattingProcessor = FakeFormattingProcessor
        thread = result_thread_module.ResultThread()
        assert thread._format("  unchanged  ") == "unchanged"
        assert captured == {
            "voice_commands": False,
            "remove_fillers": False,
            "auto_capitalize": False,
        }
    finally:
        ConfigManager.get_config_value = saved_get_value
        ConfigManager.get_config_section = saved_get_section
        result_thread_module.FormattingProcessor = saved_formatter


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
