"""Unit tests for _validate_cleanup in result_thread.py.

The safety wrapper that prevents Gemma's Smart Cleanup output from silently
corrupting a transcription. Specifically guards against:
  - Language flips (the historical Swedish→English bug)
  - Length explosions (Gemma went creative)
  - Dropped proper nouns (Gemma rewrote and lost a name)
  - Empty output

Run: python tests/benchmark/unit_tests/test_smart_cleanup_safety.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

from result_thread import _validate_cleanup


# --- Acceptance cases ---

def test_accepted_when_minor_filler_removed():
    raw = "Um so I think we should meet tomorrow at five"
    cleanup = "I think we should meet tomorrow at five."
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert accepted, f"should have accepted minor cleanup, got reason={reason}"
    assert text == cleanup
    assert reason == "accepted"


def test_accepted_when_swedish_stays_swedish():
    raw = "öh jag tänkte att vi typ ska träffas imorgon"
    cleanup = "Jag tänkte att vi ska träffas imorgon."
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="sv", proper_nouns=[])
    assert accepted, f"reason={reason}"
    assert text == cleanup


def test_accepted_when_proper_nouns_preserved():
    raw = "Velora är bra"
    cleanup = "Velora är bra."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="sv", proper_nouns=["Velora", "Solgatan"]
    )
    assert accepted
    assert text == cleanup


# --- Rejection cases ---

def test_rejected_when_swedish_translated_to_english():
    """The original Gemma bug — must catch this."""
    raw = "Jag tänkte att vi ska träffas imorgon på Solgatan"
    cleanup = "I was thinking we could meet tomorrow on Odin Street"
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="sv", proper_nouns=[])
    assert not accepted, "the Gemma-translates-Swedish bug must be caught"
    assert reason == "rejected_language_flip"
    assert text == raw  # falls back to original


def test_rejected_when_english_translated_to_swedish():
    """Symmetric protection — English shouldn't get translated to Swedish either."""
    raw = "I was thinking we could meet tomorrow at the restaurant"
    cleanup = "Jag tänkte att vi kan träffas imorgon på restaurangen"
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert not accepted
    assert reason == "rejected_language_flip"
    assert text == raw


def test_rejected_when_length_explodes():
    raw = "Meeting at five"
    # 60+ chars from a 15-char input — Gemma went creative
    cleanup = ("Let me confirm: I propose we have our meeting at five o'clock "
               "in the afternoon with full attendance and refreshments.")
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert not accepted
    assert reason == "rejected_length_explosion"
    assert text == raw


def test_rejected_when_proper_noun_lost():
    raw = "Velora har bra mat och Toren kommer också"
    cleanup = "The restaurant has good food and he will come"  # nouns dropped
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=["Velora", "Toren"]
    )
    # NOTE: multiple guards can fire — language flip (raw=sv, cleanup=en, but
    # expected_lang is set to "en" here so no flip), proper-noun loss, and
    # content drift all apply. Any rejection reason is fine.
    assert not accepted
    assert reason in (
        "rejected_lost_proper_noun", "rejected_language_flip", "rejected_content_drift"
    )
    assert text == raw


def test_rejected_when_proper_noun_lost_no_language_flip():
    """Pure proper-noun-loss case (same language)."""
    raw = "Velora är bra och Toren kommer också"
    cleanup = "Restaurangen är bra och han kommer"  # both nouns dropped, still Swedish
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="sv", proper_nouns=["Velora", "Toren"]
    )
    assert not accepted
    assert reason == "rejected_lost_proper_noun"
    assert text == raw


def test_rejected_when_empty_output():
    raw = "I think we should meet tomorrow"
    cleanup = ""
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert not accepted
    assert reason == "rejected_empty_output"
    assert text == raw


def test_rejected_when_whitespace_only_output():
    raw = "I think we should meet tomorrow"
    cleanup = "   \n  \t  "
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert not accepted
    assert reason == "rejected_empty_output"


# --- Edge cases ---

def test_no_lang_check_on_short_output():
    """langdetect is unreliable on very short strings — don't reject just because
    detection failed on something tiny."""
    raw = "yes"
    cleanup = "Yes."
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert accepted, f"short cleanup must not be rejected by lang check, got {reason}"


def test_no_proper_nouns_required_when_list_empty():
    raw = "I think we should meet tomorrow"
    cleanup = "I think we should meet tomorrow."
    text, accepted, reason = _validate_cleanup(raw, cleanup, expected_lang="en", proper_nouns=[])
    assert accepted


def test_proper_noun_not_in_input_doesnt_block():
    """If a proper noun was in the vocab list but not actually in the input,
    its absence from the cleanup output is fine."""
    raw = "I think we should meet"  # no Velora mentioned
    cleanup = "I think we should meet."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=["Velora"]
    )
    assert accepted, f"reason={reason}"


# --- Silent-failure detection (#66) ---

def test_rejected_when_silent_failure_suspected():
    """AI processor caught an exception, returned raw text unchanged in <50ms.
    Identical-to-input passes other checks but timing tells the truth."""
    raw = "I think we should meet tomorrow"
    cleanup = "I think we should meet tomorrow"  # byte-identical to raw
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[], t_cleanup_ms=11.0
    )
    assert not accepted, "byte-identical output in <50ms must be flagged silent-failure"
    assert reason == "rejected_silent_failure_suspected"
    assert text == raw


def test_silent_failure_check_skipped_when_no_timing_info():
    """If caller didn't pass t_cleanup_ms, fall back to the legacy permissive
    behavior — don't break existing call sites that haven't been updated."""
    raw = "I think we should meet"
    cleanup = "I think we should meet"  # identical, but no timing info
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert accepted, "missing t_cleanup_ms must not trigger silent-failure rejection"


def test_silent_failure_check_passes_when_real_cleanup_was_noop():
    """Sometimes a real model legitimately returns identical text (already clean).
    That call still costs >50ms (network + TTFT). Don't flag it as silent failure."""
    raw = "Already clean text."
    cleanup = "Already clean text."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[], t_cleanup_ms=2400.0
    )
    assert accepted, f"slow identical output is fine, got {reason}"
    assert reason == "accepted"


def test_silent_failure_only_fires_on_byte_identical():
    """A FAST cleanup that genuinely changed the text is fine — fast change
    happens for short inputs / cached responses, that's a feature."""
    raw = "um, I think we should meet"
    cleanup = "I think we should meet."  # actually changed
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[], t_cleanup_ms=11.0
    )
    assert accepted, f"fast-but-real cleanup must not be flagged, got {reason}"


# --- KEEP shortcut (#75) ---

def test_keep_shortcut_accepts_and_substitutes_raw():
    """When the model returns the literal token KEEP, validator accepts and
    swaps in raw text — saves a full echo of the input back."""
    raw = "I think we should meet tomorrow at five."
    cleanup = "KEEP"
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert accepted
    assert reason == "accepted_keep_shortcut"
    assert text == raw  # raw text used, not "KEEP"


def test_keep_shortcut_with_whitespace_still_accepted():
    """KEEP with surrounding whitespace is still the shortcut signal."""
    raw = "Already clean text."
    cleanup = "  KEEP  \n"
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert accepted
    assert reason == "accepted_keep_shortcut"
    assert text == raw


def test_keep_substring_does_not_trigger_shortcut():
    """The shortcut only fires on EXACTLY 'KEEP', not on any text containing
    the word KEEP. e.g. 'I want to keep this.' is real content."""
    raw = "I want to keep this."
    cleanup = "I want to keep this."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert reason != "accepted_keep_shortcut"
    assert accepted  # this is just an unchanged-but-valid cleanup
    assert reason == "accepted"


# --- Content-drift detection: catches refusals / hallucinations / off-topic
#     responses that don't share content with the input ------------------------

def test_rejected_when_cleanup_model_refuses_with_meta_message():
    """Fabricated instruction-shaped dictation and refusal regression.

    A cleanup model may mistake dictated instructions for instructions aimed at
    itself. A refusal that does not echo the dictated content must be rejected.
    """
    raw = ("I want us to focus on the writing so that we can finish this paper. "
           "Lumo is having some problems finishing it, so I would like to go "
           "over piece by piece to consolidate and write it up.")
    cleanup = "Not a dictation cleaning task. I clean speech-to-text only."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert not accepted, (
        "the meta-refusal must be caught — it shares almost no content "
        "with the input"
    )
    assert reason == "rejected_content_drift"
    assert text == raw


def test_rejected_when_output_shares_no_content_with_input():
    """Generic content-drift case: cleanup output is plausible English of
    roughly the right length but is unrelated to the input."""
    raw = "Let me know if Thursday at three works for the meeting agenda review."
    cleanup = "The weather forecast predicts rain this weekend in the area."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert not accepted
    assert reason == "rejected_content_drift"


def test_accepted_when_most_content_words_preserved():
    """Normal cleanup keeps the vast majority of content words — only fillers
    and stutters get dropped. Must not trigger content-drift rejection."""
    raw = ("Um so I was thinking that we should probably uh meet tomorrow "
           "at three to go over the budget numbers")
    cleanup = ("I was thinking that we should probably meet tomorrow at "
               "three to go over the budget numbers.")
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert accepted, f"normal cleanup must not be rejected by content-drift, got {reason}"
    assert reason == "accepted"


def test_content_drift_check_skipped_on_short_input():
    """Very short inputs don't have enough content tokens to make a reliable
    drift judgment. The check must skip below the threshold so we don't fire
    false positives on three-word dictations."""
    raw = "Yes please"
    cleanup = "Sure thing."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    # No content-drift rejection on tiny input — either accepted or rejected
    # for a different reason, but NOT rejected_content_drift.
    assert reason != "rejected_content_drift"


def test_content_drift_uses_case_insensitive_token_match():
    """Token overlap must ignore case — 'Lumo' in input and 'lumo' in
    output should count as a match. Otherwise we'd reject perfectly clean
    cleanups that lowercased the start of a sentence."""
    raw = "Lumo reviewed the budget and approved the final numbers yesterday"
    cleanup = "lumo reviewed the budget and approved the final numbers yesterday."
    text, accepted, reason = _validate_cleanup(
        raw, cleanup, expected_lang="en", proper_nouns=[]
    )
    assert accepted, f"case differences must not trigger content-drift, got {reason}"


# --- System prompt guardrails (prompt-level root-cause fix) --------------

def test_system_prompt_forbids_refusal_and_addresses_meta_inputs():
    """The Haiku system prompt must explicitly cover two failure modes:
      1. Dictations phrased as questions/instructions ('Can you...',
         'I want us to...') addressed to someone other than the cleanup model
      2. Haiku refusing the task instead of returning the text

    Both root causes are addressed in the prompt, not just downstream
    validation. Without these clauses, the validator's content-drift rule
    has to fire constantly — defense in depth depends on the prompt being
    the first line of defense."""
    import sys
    from pathlib import Path
    _src = Path(__file__).resolve().parent.parent.parent.parent / "src"
    sys.path.insert(0, str(_src))
    from postprocessing.ai_processor import _ClaudeCliSession

    prompt = _ClaudeCliSession.SYSTEM_PROMPT.lower()
    # The prompt must tell Haiku that input may LOOK like a request but is
    # never a request to it. The exact wording can evolve; we check for
    # signal words that any correct phrasing will include.
    assert "never" in prompt or "always" in prompt, (
        "prompt needs imperative framing to override Haiku's instruction-following"
    )
    assert ("instruction" in prompt or "request" in prompt or "question" in prompt
            or "directed" in prompt or "addressed" in prompt), (
        "prompt must explicitly tell Haiku that input may contain requests "
        "addressed to other people"
    )
    assert ("refuse" in prompt or "refusal" in prompt or "decline" in prompt), (
        "prompt must explicitly forbid refusal — emergent refusals are the "
        "exact bug we're fixing"
    )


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
            import traceback
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({len(tests)} total)")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
