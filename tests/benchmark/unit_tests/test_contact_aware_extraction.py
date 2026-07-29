"""Unit tests for contact-aware proper-noun extraction + 2-word merge gates.

Issue #79 — context-text extraction over-fires: words like 'Registration',
'Install', 'Users', 'Code', 'Microsoft' get extracted as proper nouns from
window titles and Obsidian note names, then the fuzzy matcher 'corrects'
lowercase user dictation against them (e.g., 'for registration' becomes
'Registration', dropping 'for' entirely).

Three layers exercised here:
  A. extract_proper_nouns(): filter by persisted Outlook contact tokens
  B. correct_proper_nouns(): tighten the 2-word merge gate
  C. (the tests themselves)

Run: python tests/benchmark/unit_tests/test_contact_aware_extraction.py
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

from vocabulary_matcher import (
    extract_proper_nouns,
    correct_proper_nouns,
    tokenize_contact_names,
)


# --- Layer A: contact-aware extractor ---------------------------------------

CONTACTS = {
    # Fictional names shaped like entries from an Outlook vocabulary scan
    "mikael", "strand", "mei", "lin", "zhang", "jonas", "berg",
    "annika", "bergfors", "taylor", "quinn", "stellan", "ek",
    "filip", "johansson", "toby", "lund", "emil", "navarro", "nils", "anden",
}


def test_window_title_common_words_are_filtered():
    """The exact failure mode from 2026-05-27 logs: Windows shell title
    'C:\\Users\\Taylor\\Install\\Microsoft' should not yield 'Users', 'Install',
    'Microsoft' as proper nouns — none of them match a contact token. Only
    'Taylor' (a contact-token match) should survive."""
    text = "C:\\Users\\Taylor\\Install\\Microsoft Corporation Adobe Acrobat"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    assert "Taylor" in nouns, "contact must still pass"
    for noise in ("Users", "Install", "Microsoft", "Corporation", "Adobe", "Acrobat"):
        assert noise not in nouns, (
            f"common capitalized window-chrome word leaked: {noise!r} in {nouns}"
        )


def test_registration_is_not_extracted_from_workshop_subject():
    """The 'Registration' word that triggered the 2026-05-27 bug must not
    pass when contacts are known and 'Registration' isn't one."""
    text = "RE: Workshop Registration deadline reminder"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    assert "Registration" not in nouns


def test_contact_first_name_alone_passes():
    """A single capitalized word that matches a contact's first or last name
    (case-insensitive) must pass — 'Mikael' alone is meaningful because
    'Mikael Strand' is in the contact list."""
    text = "Tell Mikael the deadline is Friday"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    assert "Mikael" in nouns


def test_multi_word_name_run_with_contact_passes():
    """A run of adjacent capitalized words that includes at least one contact
    token must pass entirely — 'Mikael Strand' is a name, both halves
    should be extractable."""
    text = "Email from Mikael Strand about the paper"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    assert "Mikael" in nouns
    assert "Strand" in nouns


def test_diacritical_word_passes_even_without_contact_match():
    """Words with non-ASCII characters (Swedish accents) are almost certainly
    names — keep them as a safety net for new contacts not yet in the list."""
    text = "Möt Åsa Sjövik imorgon"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    # Åsa is not in CONTACTS as a token, but has a diacritic, so it must pass.
    assert "Åsa" in nouns


def test_plain_capitalized_word_without_contact_match_is_filtered():
    """A single capitalized word that doesn't match a contact and has no
    diacritics is filtered out. 'Vera' is a plausible name but isn't a
    known contact — accept the false-negative per user request
    ('primarily contacts')."""
    text = "I told Vera about the meeting"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    assert "Vera" not in nouns


def test_obsidian_title_plural_capitalized_words_filtered():
    """Obsidian note titles like 'Democratising Implementation Humanities
    Social Sciences' produced 16+ false positives per snapshot in the logs.
    None of these words are contacts; all must be filtered."""
    text = "Democratising Implementation Humanities Social Sciences Natural Language"
    nouns = extract_proper_nouns(text, contact_tokens=CONTACTS)
    assert nouns == [], f"plural English title words leaked: {nouns}"


def test_empty_contact_set_falls_back_to_legacy_filter():
    """On a fresh install before Outlook onboarding has run, _CONTACT_TOKENS
    is empty. Don't break the app — fall back to the COMMON_CAPS-only path
    so context proper nouns still extract reasonably."""
    text = "Email from Mikael Strand"
    nouns = extract_proper_nouns(text, contact_tokens=set())
    # Legacy path: both capitalized words pass since neither is in COMMON_CAPS.
    assert "Mikael" in nouns
    assert "Strand" in nouns


def test_no_contact_param_uses_module_level_default():
    """Calling without the contact_tokens parameter uses the module-level
    cache (populated by load_contact_tokens). Preserves the existing
    API contract — context_agent.py calls extract_proper_nouns(text)
    without a second arg."""
    # No second arg, module-level default is empty by default → legacy behavior.
    text = "Mikael and Strand"
    nouns = extract_proper_nouns(text)
    # Empty default contact set → legacy COMMON_CAPS-only filtering
    assert "Mikael" in nouns


# --- tokenize_contact_names: helper that converts the Outlook full-name list
#     into the per-token contact set used by the extractor ---------------------

def test_tokenize_splits_first_and_last_names():
    """'Mikael Strand' → {'mikael', 'strand'} (lowercased)."""
    tokens = tokenize_contact_names(["Mikael Strand", "Jonas Berg"])
    assert "mikael" in tokens
    assert "strand" in tokens
    assert "jonas" in tokens
    assert "berg" in tokens


def test_tokenize_handles_hyphenated_names():
    """'Mei-Lin Zhang' tokenizes on hyphens too — Mei, Lin, Zhang are all
    distinct name parts."""
    tokens = tokenize_contact_names(["Mei-Lin Zhang"])
    assert "mei" in tokens
    assert "zhang" in tokens
    # Note: 'lin' is retained, while 2-character parts are filtered as too
    # short to be useful match tokens (they would collide with random words).
    # That's fine — the full
    # compound 'Mei-Lin Zhang' is still in the matcher vocabulary list.


def test_tokenize_strips_outlook_punctuation():
    """Outlook contact names sometimes come wrapped in quotes/commas:
    \"'Johansson, Filip'\" — strip them before tokenizing."""
    tokens = tokenize_contact_names(["'Johansson, Filip'"])
    assert "johansson" in tokens
    assert "filip" in tokens


def test_tokenize_drops_short_tokens():
    """Tokens shorter than 3 chars cause too many random collisions — drop
    them. Names like 'Ek' or 'Bo' won't help the filter; the full compound
    name is still in the matcher vocabulary list for fuzzy correction."""
    tokens = tokenize_contact_names(["Ek Bo"])
    assert "ek" not in tokens
    assert "bo" not in tokens


def test_tokenize_preserves_diacritics():
    """'Åsa Sjövik' tokenizes with accents preserved — needed for matching
    Swedish names extracted from dictation context."""
    tokens = tokenize_contact_names(["Åsa Sjövik"])
    assert "åsa" in tokens
    assert "sjövik" in tokens


# --- Layer B: 2-word merge gate -------------------------------------------

def test_for_registration_is_NOT_merged_into_Registration():
    """The 2026-05-27 smoking gun: 'for registration' was merged into
    'Registration' (88%), dropping 'for' entirely. With the new gate
    ('for' added to merge-skip + 'second word matches target alone' check),
    the merge must NOT fire."""
    text, log = correct_proper_nouns("deadline for registration", ["Registration"])
    assert text == "deadline for registration", (
        f"2-word merge should have been blocked, got: {text!r}"
    )
    # The single-word path also must not fire (case-only correction
    # registration → Registration was already blocked by #70).
    assert log == []


def test_merge_skipped_when_first_word_is_common_english_preposition():
    """The merge-skip set must include English prepositions and conjunctions
    that frequently appear before nouns in dictation: for, from, with, etc.
    Without this, any 'X noun' phrase merges to 'Noun' if 'Noun' is in vocab."""
    for prep in ("for", "from", "with", "into", "about"):
        raw = f"prepare {prep} registration"
        text, _ = correct_proper_nouns(raw, ["Registration"])
        assert text == raw, (
            f"preposition {prep!r} should have blocked the merge, got: {text!r}"
        )


def test_merge_skipped_when_second_word_already_matches_target():
    """Even if the first word isn't a known stop-word, the merge must
    not fire when the second word alone is already a near-perfect match
    against the target. 'workshop Registration' shouldn't collapse to
    'Registration' — 'workshop' carries content the user said and must
    not be silently dropped."""
    text, _ = correct_proper_nouns("workshop registration", ["Registration"])
    assert text == "workshop registration", (
        f"second word already matches target — merge must be blocked, got: {text!r}"
    )


def test_merge_still_fires_for_legitimate_split_name():
    """The 2-word merge's actual use case: speech split 'Sundsgatan' into
    'Sund gatan'. Both words contribute to the target (neither alone matches
    closely). This case must STILL fire — the gate only blocks
    common-word-prefix merges, not real split-name recoveries."""
    text, log = correct_proper_nouns("på Sund gatan", ["Sundsgatan"])
    assert "Sundsgatan" in text, (
        f"legitimate split-name recovery must still fire, got: {text!r}"
    )
    assert any(e[1] == "Sundsgatan" for e in log)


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
