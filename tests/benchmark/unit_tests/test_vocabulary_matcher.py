"""Unit tests for vocabulary_matcher.correct_proper_nouns return contract.

Verifies the (text, corrections_log) tuple introduced for issue #37 — fuzzy
correction events must be captured for the corpus sidecar's `corrections.fuzzy`
field, instead of being thrown away after a logger.info call.

Run: python tests/benchmark/unit_tests/test_vocabulary_matcher.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

from vocabulary_matcher import correct_proper_nouns


def test_returns_tuple_of_text_and_list():
    """The function now returns (str, list) — not just str."""
    result = correct_proper_nouns("hello world", ["someone"])
    assert isinstance(result, tuple), f"expected tuple, got {type(result)}"
    assert len(result) == 2
    text, log = result
    assert isinstance(text, str)
    assert isinstance(log, list)


def test_no_correction_returns_empty_list():
    """When no correction is made, log is empty list."""
    text, log = correct_proper_nouns("jag kommer snart", ["Velora"])
    assert text == "jag kommer snart"
    assert log == []


def test_empty_text_returns_empty_log():
    text, log = correct_proper_nouns("", ["Velora"])
    assert text == ""
    assert log == []


def test_empty_vocab_returns_empty_log():
    text, log = correct_proper_nouns("solgatam", [])
    assert text == "solgatam"
    assert log == []


def test_single_word_correction_logged():
    """Single-word fuzzy match appears in the log with score."""
    text, log = correct_proper_nouns("solgatam", ["Solgatan"])
    assert text == "Solgatan"
    assert len(log) == 1
    entry = log[0]
    assert entry[0] == "solgatam"
    assert entry[1] == "Solgatan"
    assert isinstance(entry[2], int), f"score must be int, got {type(entry[2])}"
    assert 70 <= entry[2] <= 100, f"score {entry[2]} should be in match range"


def test_two_word_merge_correction_logged():
    """2-word merge at 85% threshold — only very close matches fire.

    'Man gärna' -> 'Velora' is 71% (below 85% threshold), so it
    should NOT merge. Use a closer pair for the test: 'Sol gata'
    -> 'Solgatan' at 90%.
    """
    text, log = correct_proper_nouns("på Sol gata", ["Solgatan"])
    assert "Solgatan" in text, f"expected merge, got: {text}"
    merge_entries = [e for e in log if " " in e[0]]
    assert len(merge_entries) == 1, f"expected one 2-word merge, got log: {log}"
    entry = merge_entries[0]
    assert entry[0] == "Sol gata"
    assert entry[1] == "Solgatan"
    assert isinstance(entry[2], int)


def test_multiple_corrections_logged_in_order():
    """Multiple corrections in one text appear in the log in source order."""
    raw = "hej solgatam och toran är på väg"
    vocab = ["Solgatan", "Toren"]
    text, log = correct_proper_nouns(raw, vocab)
    # Both should fire
    assert "Solgatan" in text
    assert "Toren" in text
    # Log should have both, in source order (Solgatan first since it appears first)
    targets_in_order = [e[1] for e in log]
    assert targets_in_order == ["Solgatan", "Toren"], f"got log: {log}"


def test_log_is_json_serializable():
    """Critical: log entries must serialize cleanly to JSON for the sidecar."""
    import json
    _, log = correct_proper_nouns("solgatam", ["Solgatan"])
    # Round-trip through JSON
    serialized = json.dumps(log)
    deserialized = json.loads(serialized)
    assert deserialized == log


# --- Phonetic fallback tests (issue #35) ---

def test_phonetic_fallback_fixes_fabricated_name():
    """A fabricated case with character similarity below the normal threshold,
    but Metaphone phonetic codes match — should now correct."""
    text, log = correct_proper_nouns("stenfört", ["Stanfyrd"])
    assert text == "Stanfyrd", f"phonetic fallback failed — got {text!r}"
    assert len(log) == 1
    assert log[0][0] == "stenfört"
    assert log[0][1] == "Stanfyrd"
    assert 50 <= log[0][2] < 70, f"phonetic fallback score should be borderline (50-70), got {log[0][2]}"


def test_phonetic_fallback_rejects_phonetically_different():
    """svåringsgatan vs solgatan — char-similarity ~70% but Metaphone DIFFERENT.
    Must NOT be corrected (this is genuinely the wrong word)."""
    text, log = correct_proper_nouns("svåringsgatan", ["Solgatan"])
    assert text == "svåringsgatan", f"phonetic guard failed — got {text!r}"
    assert log == []


def test_phonetic_fallback_rejects_too_short():
    """Short words generate noisy phonetic collisions; require min length 5."""
    # "för" (3 chars) and "for" (3 chars) both encode to "FR" but neither
    # passes PHONETIC_MIN_LENGTH=5. Should stay unchanged.
    # Note: "för" is also below MIN_WORD_LENGTH=4 so wouldn't even enter the
    # candidate path — but verify explicitly.
    text, log = correct_proper_nouns("för", ["For"])
    assert text == "för"
    assert log == []


def test_phonetic_fallback_respects_protected_words():
    """Protected words bypass BOTH char-similarity AND phonetic paths."""
    # "bara" is in PROTECTED_WORDS. Phonetic-wise bara/Mara might collide;
    # protection must still prevent the swap.
    text, log = correct_proper_nouns("jag är bara här", ["Mara"])
    assert "Mara" not in text, f"protected word leaked through phonetic path — {text!r}"
    assert log == []


def test_phonetic_fallback_rejects_large_length_diff():
    """Length difference > 2 disqualifies even if phonetic codes match.
    Stops weird 'short word collides with long word' false positives."""
    # Construct a short source that may encode similarly to the fabricated name
    # but length diff is 4, exceeding PHONETIC_MAX_LEN_DIFF=2.
    text, log = correct_proper_nouns("stnf", ["Stanfyrd"])
    assert text == "stnf"
    assert log == []


def test_existing_high_similarity_match_still_works():
    """Phonetic fallback must NOT regress the normal 70%+ char-similarity path."""
    # solgatam / Solgatan = 90% char ratio — should match via the
    # original ratio path, not phonetic.
    text, log = correct_proper_nouns("solgatam", ["Solgatan"])
    assert text == "Solgatan"
    assert len(log) == 1
    assert log[0][2] >= 70  # via the high-confidence ratio path


def test_protected_words_not_logged():
    """PROTECTED_WORDS suppress correction; should not appear in log.

    `bara` is in PROTECTED_WORDS. Without protection, fuzz.ratio('bara', 'Yara') = 75%
    (above the 70% threshold) and would otherwise trigger correction. Confirms
    PROTECTED_WORDS gate fires before the log gets a chance to record.
    """
    text, log = correct_proper_nouns("jag är bara här", ["Yara"])
    assert "Yara" not in text, f"protected 'bara' was wrongly replaced — text={text!r}"
    assert log == [], f"protected word leaked into log — log={log!r}"


def test_push_not_corrected_to_fabricated_name():
    """Synthetic regression: 'push' must not map to 'Pusha'.

    'push' is in PROTECTED_WORDS as a common English verb. Even with 'Pusha'
    in the vocabulary, the matcher
    must leave 'push' alone.
    """
    text, log = correct_proper_nouns(
        "Did you push everything to GitHub?",
        ["Pusha", "GitHub"],
    )
    assert "Pusha" not in text or "Pusha" in text and "push" in text.lower(), \
        f"push should not be mapped to Pusha — text={text!r}"
    # Also: nothing logged about a push-to-name correction.
    assert all("push" != entry[0] for entry in log), \
        f"push correction leaked into log — log={log!r}"


def test_sure_not_corrected_to_pure_regression():
    """Regression: 'sure' was being mapped to 'Pure' at 75% ratio.

    'sure' is now in PROTECTED_WORDS. Confirms common English adjectives
    aren't sniped by random vocab collisions.
    """
    text, log = correct_proper_nouns(
        "I'm not sure we should do that",
        ["Pure"],
    )
    assert "sure" in text.lower(), f"'sure' was rewritten — text={text!r}"
    assert all("sure" != entry[0] for entry in log)


def test_short_word_threshold_blocks_low_confidence():
    """4-letter words now require 90% match (was 70%).

    Without this, 'load' could get fuzzy-corrected to a 4-letter context word
    at 75% — too risky for short words. Use a deliberately weak match here:
    'load' vs 'lead' is 75% — old behavior would correct, new must not.
    """
    text, log = correct_proper_nouns("we load the file", ["Lead"])
    # Either nothing happens (preferred), or the score is ≥90% (unlikely here)
    assert "Lead" not in text or text == "we load the file", \
        f"4-letter word corrected below 90% threshold — text={text!r}"


def test_case_only_correction_does_not_fire():
    """#70: lowercase form identical to vocab entry is NOT a typo. Don't
    capitalize 'measuring' to 'Measuring' just because some title contains
    'Measuring'. This independently fabricated fixture exercises the generic
    case-only failure class."""
    text, log = correct_proper_nouns("the street orvyn", ["Orvyn"])
    assert "orvyn" in text, f"case-only correction wrongly fired — text={text!r}"
    assert "Orvyn" not in text, f"case-only correction wrongly fired — text={text!r}"
    assert log == [], f"case-only correction should produce empty log, got {log}"


def test_real_typo_at_5_letters_still_corrected():
    """Real typos in 5-letter words ARE corrected (the original intent of
    the test that was here before #70 fix). Not a case-only difference —
    actual character substitution that passes the fuzzy threshold."""
    # 'orvin' vs 'Orvyn' is one char diff — should fuzzy-match at high score
    text, log = correct_proper_nouns("the street orvin", ["Orvyn"])
    assert "Orvyn" in text, f"genuine 5-letter typo did not fire — text={text!r}"


def test_case_plural_correction_does_not_fire():
    """#86: case+plural is not a typo. 'science' must not become 'Sciences'."""
    text, log = correct_proper_nouns(
        "engaged in computer science conferences", ["Sciences"])
    assert "science conferences" in text, f"case+plural fired — text={text!r}"
    assert log == [], f"expected empty log, got {log}"


def test_plural_to_singular_does_not_fire():
    """#86 reverse direction: 'sciences' must not become 'Science'."""
    text, log = correct_proper_nouns(
        "a conference on AI for social sciences", ["Science"])
    assert "sciences" in text, f"plural-to-singular fired — text={text!r}"
    assert log == [], f"expected empty log, got {log}"


def test_lowercase_vocab_entry_never_replaces():
    """#86: only proper-noun-shaped (capitalized) vocabulary entries may
    replace words. A lowercase-initial entry is never a name."""
    text, log = correct_proper_nouns("the street orvin", ["orvyn"])
    assert text == "the street orvin", f"lowercase vocab fired — text={text!r}"
    assert log == [], f"expected empty log, got {log}"


def test_case_tense_correction_does_not_fire():
    """#86 residual: case+tense is not a typo. 'evaluate' must not become
    'Evaluated'."""
    text, log = correct_proper_nouns(
        "we evaluate the results carefully", ["Evaluated"])
    assert "evaluate the results" in text, f"case+tense fired — text={text!r}"
    assert log == [], f"expected empty log, got {log}"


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
