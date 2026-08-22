# -*- coding: utf-8 -*-
"""Checks for the hand-editable custom dictionary and its trust rule.

Two features are pinned here, and they are the same feature seen from two
sides — who gets to decide how a word is spelled.

D1 (the reach half). Fabricated terms "Zevrin" and "Althys" can be visible and
still lost when the contact-gated extractor drops them. No list contained
them, and a model can still hypercorrect a novel spelling. A curated file
fixes that class permanently and before any model
runs — `<corpus>/vocabulary/custom-<user_id>.json`, read at startup and on
the tray refresh, NEVER written by the app.

The safety half requires a curated target before deterministic FORCE. Ambient
screen text remains OFFER-class, and the source must be absent from the
bundled English and Swedish frequency lexicon. This prevents a similar name
visible in another window from authorizing an ordinary-word rewrite.

The two halves compose: curation is what buys deterministic behaviour, and
it is the only thing that does.

Nothing here reads or writes a user corpus. Dictionaries are installed
in memory (`set_terms`) or in a temporary directory.
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

import custom_dictionary as cd  # noqa: E402
import vocabulary_matcher as vm  # noqa: E402
from name_harness import (  # noqa: E402
    FORCE, OFFER, apply_candidates, forced, generate_candidates,
    is_common_word, verify_output)

# Synthetic terms used throughout the regression suite.
TEST_DICT = ["Althys", "Zevrin", "Arvenyx", "QUORIX"]
TEST_DICT_WITH_ALIASES = [
    "Althys",
    {"term": "Zevrin", "aliases": ["Zevran", "zevrinn", "Zevrinne"]},
    {"term": "Arvenyx", "aliases": ["arveniks", "arvenix"]},
    "QUORIX",
]

# Synthetic ordinary-word collision with a capitalized ambient token.
BLANKA_RAW = "This is the blank placeholder used by the test."


def _with_dict(terms, fn):
    """Run `fn` with `terms` installed as the live custom dictionary."""
    saved = cd.terms()
    try:
        cd.set_terms(terms)
        return fn()
    finally:
        cd.set_terms(saved)


# ===========================================================================
# The file: schema, tolerance, and the promise never to write it
# ===========================================================================
def test_dictionary_file_round_trip_and_both_entry_forms():
    tmp = tempfile.mkdtemp(prefix="wiska-customdict-")
    try:
        os.makedirs(os.path.join(tmp, "vocabulary"))
        path = cd.dictionary_path(tmp, "user1")
        assert path.endswith(os.path.join("vocabulary", "custom-user1.json"))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": "1.0.0",
                       "terms": ["Althys",
                                 {"term": "Zevrin", "note": "custom spelling",
                                  "aliases": ["Zevran", "zevrinn", "Zevrinne"]},
                                 {"term": "Arvenyx"},
                                 "  QUORIX  ",
                                 "althys",          # duplicate, case-folded
                                 "",               # junk entries are skipped
                                 None, 42, {"note": "no term key"},
                                 "x" * 200]}, fh)
        assert cd.load_custom_dictionary(tmp, "user1") == 4
        assert cd.terms() == ["Althys", "Zevrin", "Arvenyx", "QUORIX"]
        assert "zevrin" in cd.keys() and "althys" in cd.keys()
        assert cd.aliases() == {
            "zevran": "Zevrin", "zevrinn": "Zevrin", "zevrinne": "Zevrin"
        }
        # Reload is a full replace, so deleting a term really deletes it.
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": "1.0.0", "terms": ["Althys"]}, fh)
        assert cd.load_custom_dictionary(tmp, "user1") == 1
        assert cd.terms() == ["Althys"]
        assert cd.aliases() == {}
    finally:
        cd.clear()
        shutil.rmtree(tmp, ignore_errors=True)


def test_missing_or_broken_file_is_silent_and_harmless():
    """A typo in a hand-edited file may never break dictation."""
    tmp = tempfile.mkdtemp(prefix="wiska-customdict-")
    try:
        assert cd.load_custom_dictionary(tmp, "nobody") == 0
        assert cd.terms() == [] and cd.keys() == frozenset()
        os.makedirs(os.path.join(tmp, "vocabulary"))
        with open(cd.dictionary_path(tmp, "user1"), "w", encoding="utf-8") as fh:
            fh.write('{"terms": ["Althys",,,}')          # invalid JSON
        assert cd.load_custom_dictionary(tmp, "user1") == 0
        # A bare list is accepted too — a user who writes just the array.
        with open(cd.dictionary_path(tmp, "user1"), "w", encoding="utf-8") as fh:
            json.dump(["Althys", "Zevrin"], fh)
        assert cd.load_custom_dictionary(tmp, "user1") == 2
    finally:
        cd.clear()
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_module_can_never_write_the_users_file():
    """The whole point of the file is that no recompute path owns it.
    learned/ is rewritten at every startup and vocabulary/outlook-*.json by
    onboarding; this one is read-only by construction, so the guarantee is
    an absence — asserted here so a future 'save_custom_dictionary' has to
    delete a test to exist."""
    exported = {name for name in dir(cd) if not name.startswith("_")}
    for forbidden in ("save", "save_custom_dictionary", "write",
                      "consolidate", "recompute", "update_custom_dictionary"):
        assert forbidden not in exported, forbidden
    source_path = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                               "src", "custom_dictionary.py")
    with open(source_path, "r", encoding="utf-8") as fh:
        source = fh.read()
    assert 'open(' in source                    # it does read
    assert '"w"' not in source and "'w'" not in source, "writes its own file"
    # ...and no other module in src/ so much as names the file, so none can
    # open it for writing behind this module's back.
    import re
    filename_literal = re.compile(r"""['"]custom-""")
    src_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "src")
    for root, _dirs, files in os.walk(src_dir):
        for name in files:
            if not name.endswith(".py") or name == "custom_dictionary.py":
                continue
            with open(os.path.join(root, name), "r", encoding="utf-8",
                      errors="replace") as fh:
                body = fh.read()
            assert not filename_literal.search(body), name


def test_user_id_cannot_escape_the_vocabulary_folder():
    path = cd.dictionary_path("/corpus", "../../etc/passwd")
    assert "vocabulary" in path and ".." not in os.path.basename(path)
    assert os.path.basename(cd.dictionary_path("/corpus", "")) == \
        "custom-unknown.json"


# ===========================================================================
# Consumer 1 — the fuzzy corrector (deterministic, pre-AI)
# ===========================================================================
def test_declared_aliases_fix_a_fabricated_term_family_deterministically():
    """Observed ASR spellings land before any model runs, but only because
    the user explicitly mapped each alias to its canonical term."""
    def check():
        for raw, expected, spoken in (
                ("So Althys and Zevran should not be dropped.", "Zevrin", "Zevran"),
                ("we should continue using the zevrinn storage", "Zevrin", "zevrinn"),
                ("Zevrinne.", "Zevrin", "Zevrinne"),
                ("the arveniks cluster is fine", "Arvenyx", "arveniks"),
                ("the arvenix cluster is fine", "Arvenyx", "arvenix")):
            text, log = vm.correct_proper_nouns(raw, [])
            assert expected in text, (raw, text)
            assert [e[1] for e in log] == [expected], (raw, log)
            assert log[0][0] == spoken, log
    _with_dict(TEST_DICT_WITH_ALIASES, check)
    # Without the dictionary, every one of them survives uncorrected.
    cd.clear()
    text, log = vm.correct_proper_nouns(
        "we should continue using the zevrinn storage", [])
    assert "Zevrin" not in text and log == [], (text, log)


def test_plain_custom_terms_do_not_bypass_the_86_guards():
    """A canonical term without an alias never weakens generic safeguards."""
    def check():
        # Case+plural: a custom "Studies" must not rewrite "study"/"studies".
        text, log = vm.correct_proper_nouns("we discussed the studies today", [])
        assert text == "we discussed the studies today", (text, log)
        # Short-word collisions remain blocked too.
        for raw in ("there were many options", "please push the button",
                    "it was a blank night for a person calling"):
            assert vm.correct_proper_nouns(raw, [])[0] == raw, raw
    _with_dict(TEST_DICT + ["Studies", "Manny"], check)


def test_fuzzy_corrector_refuses_to_rewrite_ordinary_words():
    """Why inferred custom fuzzy matches are unsafe.

    A flat similarity bar can propose ordinary words as fabricated names.
    A curated term is present
    for every request, unlike a context entity. The synthetic strings below
    are deliberately not aliases.
    """
    junk = [
        ("I lost my memory yesterday", "memory"),        # 38x, MMR == MMR
        ("various members of the summer group", "various"),
        ("please advise about the noise", "noise"),      # NS == NS
        ("a lavish imagery of italics", "lavish"),
        ("it raises applies and alphas", "alphas"),      # ALFS == ALFS, 54%
        ("the midterm was nice", "nice"),
        ("elvis was here", "elvis"),
    ]

    def check():
        for raw, word in junk:
            text, log = vm.correct_proper_nouns(raw, [])
            assert text == raw and log == [], (word, text, log)
    _with_dict(TEST_DICT, check)


def test_custom_terms_never_infer_undeclared_fuzzy_aliases():
    """Only explicit aliases may authorize a global custom-term rewrite."""
    raw = "The arvenik and arvenix labels were unchanged."

    def check():
        text, log = vm.correct_proper_nouns(raw, [])
        assert text == raw and log == [], (text, log)

    _with_dict(TEST_DICT, check)


def test_explicit_alias_authorizes_only_its_named_target():
    def check():
        text, log = vm.correct_proper_nouns("the over-leef project", [])
        assert text == "the Overleaf project", (text, log)
        assert [entry[:2] for entry in log] == [["over-leef", "Overleaf"]], log

    _with_dict([{"term": "Overleaf", "aliases": ["over-leef"]}], check)


def test_explicit_alias_supports_a_three_letter_name():
    def check():
        text, log = vm.correct_proper_nouns("Thanks Zeo for leading this.", [])
        assert text == "Thanks Zio for leading this.", (text, log)

    _with_dict([{"term": "Zio", "aliases": ["Zeo"]}], check)


def test_fuzzy_corrector_protects_a_correctly_dictated_custom_term():
    def check():
        for raw in ("we ran it on Althys today", "the QUORIX allocation",
                    "Zevrin storage is fine"):
            assert vm.correct_proper_nouns(raw, ["Althen", "Quorix", "Zevor"])[0] \
                == raw, raw
    _with_dict(TEST_DICT, check)


# ===========================================================================
# Consumer 2 — ALIGN: always-available targets, and the trust rule
# ===========================================================================
def test_align_custom_terms_are_targets_without_appearing_on_screen():
    """Curation IS the evidence — a curated term needs no captured window."""
    cands = generate_candidates("we use zevrinn storage daily",
                                context_entities=[], known_tokens=set(),
                                custom_terms=TEST_DICT)
    assert [c.pair() for c in cands] == [("zevrinn", "Zevrin")], cands
    assert cands[0].kind == FORCE, cands[0]
    assert generate_candidates("we use zevrinn storage daily",
                               context_entities=[], known_tokens=set()) == []


def test_align_force_requires_a_curated_target():
    """THE regression rule. Identical pair, identical score, identical
    phonetics — only the provenance of the spelling differs."""
    ambient = generate_candidates("we use zevrinn storage", ["Zevrin"], set())
    curated = generate_candidates("we use zevrinn storage", ["Zevrin"], set(),
                                  custom_terms=["Zevrin"])
    assert [c.pair() for c in ambient] == [c.pair() for c in curated]
    assert [c.score for c in ambient] == [c.score for c in curated]
    assert ambient[0].kind == OFFER and curated[0].kind == FORCE
    # ...and the consequence, end to end on the no-AI path.
    assert apply_candidates("we use zevrinn storage", ambient,
                            min_score=90, force_only=True)[1] == []
    assert apply_candidates("we use zevrinn storage", curated,
                            min_score=90, force_only=True)[0] == \
        "we use Zevrin storage"


def test_align_blanka_collision_is_impossible():
    """A synthetic collision: 'blank' -> 'Blanka' scores 91 with identical
    metaphone codes and passes every rule v1.2.0 had. Two independent guards
    stop it now: 'Blanka' is ambient, and 'blank' is an ordinary word."""
    ambient = generate_candidates(BLANKA_RAW, ["Blanka"], set())
    assert [c.pair() for c in ambient] == [("blank", "Blanka")], ambient
    assert ambient[0].score == 91, ambient[0]        # the score really is 91
    assert ambient[0].kind == OFFER, ambient[0]      # guard 1: ambient target
    assert forced(ambient) == []

    # Guard 2, independent: even if the user CURATES "Blanka", the source is
    # an ordinary English word and code may still not act on it alone.
    curated = generate_candidates(BLANKA_RAW, ["Blanka"], set(),
                                  custom_terms=["Blanka"])
    assert [c.pair() for c in curated] == [("blank", "Blanka")], curated
    assert curated[0].kind == OFFER, curated[0]
    assert forced(curated) == []

    # The no-AI path leaves the dictation alone, and VERIFY never backfills.
    for cands in (ambient, curated):
        assert apply_candidates(BLANKA_RAW, cands, min_score=90,
                                force_only=True) == (BLANKA_RAW, [])
        final, report = verify_output(BLANKA_RAW, BLANKA_RAW, cands, set())
        assert final == BLANKA_RAW and report["backfilled"] == [], report


def test_lexicon_guard_covers_the_words_the_hand_list_missed():
    """The frequency lexicon covers ordinary words outside the hand list."""
    from name_harness import _COMMON_LEXICON, _COMMON_SOURCE_WORDS
    assert len(_COMMON_LEXICON) > 15000, len(_COMMON_LEXICON)
    assert "carpet" not in _COMMON_SOURCE_WORDS
    for word in ("carpet", "update", "project", "review", "agenda",
                 "normal", "meeting", "coffee", "file", "just"):
        assert is_common_word(word), word
    # Fabricated names and misspellings are absent so the feature remains usable.
    for word in ("zanika", "zevrinn", "zevrinne", "arvenix",
                 "exampletom", "solgatann"):
        assert not is_common_word(word), word


def test_align_custom_term_source_is_never_respelled():
    """Zevrin-rule extension: a dictated token that IS a custom term is
    correct by definition, whatever the window shows."""
    assert generate_candidates("we ran it on Althys today",
                               context_entities=["Althen", "Althyss"],
                               known_tokens=set(),
                               custom_terms=TEST_DICT) == []
    # Each word of a multi-word term is protected too.
    assert generate_candidates("the Zor Shipping conference",
                               context_entities=["Zorrköping"],
                               known_tokens=set(),
                               custom_terms=["Zor Shipping"]) == []


def test_align_restores_all_this_to_fabricated_name_as_offer():
    """The documented capability loss of regression stage, recovered — and ONLY the
    way it can be recovered safely.

    'all this' -> 'Althys' is phonetically worse than the junk, so no property
    of the pair could ever separate them. The property of the target can:
    Althys is in the user's dictionary. It comes back as an OFFER — the model
    decides — never as a FORCE.
    """
    cands = generate_candidates("we continue using all this and more",
                                context_entities=[], known_tokens=set(),
                                custom_terms=TEST_DICT)
    assert [c.pair() for c in cands] == [("all this", "Althys")], cands
    assert cands[0].kind == OFFER and cands[0].span_words == 2, cands[0]
    assert cands[0].via == "bigram_custom", cands[0]
    assert forced(cands) == []
    # The model declined -> the candidate dies. It is never backfilled.
    raw = "we continue using all this and more"
    final, report = verify_output(raw, raw, cands, set())
    assert final == raw and report["backfilled"] == [], report
    # The model concurred -> its judgement stands, unreverted.
    applied = "We continue using Althys and more."
    final2, report2 = verify_output(raw, applied, cands, set())
    assert final2 == applied and report2["reverted"] == [], report2


def test_align_a_junk_target_in_the_dictionary_is_bounded_to_offer():
    """The honest cost of reopening the bigram class: a user who curates
    "Zendera" can reintroduce 'send her' -> 'Zendera'. Bounded on purpose — OFFER
    only, never FORCE, never backfilled, and the veto still protects every
    known token from it."""
    raw = "we should send her continue now"
    cands = generate_candidates(raw, [], set(), custom_terms=["Zendera"])
    assert [c.pair() for c in cands] == [("send her", "Zendera")], cands
    assert cands[0].kind == OFFER, cands[0]
    assert forced(cands) == []
    assert apply_candidates(raw, cands, min_score=90, force_only=True) == (raw, [])
    final, report = verify_output(raw, raw, cands, set())
    assert final == raw and report["backfilled"] == [], report
    # ...and the veto is unaffected: a known name still cannot be respelled,
    # dictionary or no dictionary.
    zevrin = "Thank you, Zevrin, for the note"
    final2, report2 = verify_output(zevrin, zevrin.replace("Zevrin", "Zevri"),
                                    cands, {"zevri"})
    assert "Zevrin" in final2 and report2["reverted"] == [["Zevri", "Zevrin"]]


def test_align_round_two_junk_list_still_scores_zero_with_a_dictionary():
    """Adding a dictionary must not reopen pairs it does not name."""
    from test_name_harness import JUNK_BIGRAMS, JUNK_UNIGRAMS
    for source, target in JUNK_BIGRAMS:
        cands = generate_candidates(f"we should {source} continue now",
                                    context_entities=[target],
                                    known_tokens=set(),
                                    custom_terms=TEST_DICT)
        assert cands == [], (source, target, cands)
    for source, target in JUNK_UNIGRAMS:
        cands = generate_candidates(f"I saw the {source} there today",
                                    context_entities=[target],
                                    known_tokens=set(),
                                    custom_terms=TEST_DICT)
        assert cands == [], (source, target, cands)


def test_align_zevrin_trap_unchanged_by_the_dictionary():
    from test_name_harness import (ZEVRIN_RAW, CONTACT_TOKENS, POISON_ENTITIES,
                                   TERMINAL_RAW)
    for raw in (ZEVRIN_RAW, TERMINAL_RAW):
        assert generate_candidates(raw, POISON_ENTITIES, CONTACT_TOKENS,
                                   custom_terms=TEST_DICT) == [], raw
    # Even with "Zevri" curated, "Zevrin" is metaphone XNK vs XN — no candidate.
    assert generate_candidates(ZEVRIN_RAW, POISON_ENTITIES, CONTACT_TOKENS,
                               custom_terms=["Zevri", "Mova Zevri"]) == []


def test_align_stays_fast_with_a_dictionary_loaded():
    """The dictionary admits common-word bigrams as spans, which multiplies
    the candidate matrix. The hot path may still never stall a paste."""
    entities = [f"Entity{i}" for i in range(25)]
    generate_candidates(BLANKA_RAW, entities, set(), custom_terms=TEST_DICT)
    t0 = time.perf_counter()
    for _ in range(10):
        generate_candidates(BLANKA_RAW, entities, set(), custom_terms=TEST_DICT)
    per_call = (time.perf_counter() - t0) / 10
    assert per_call < 0.010, f"ALIGN {per_call * 1000:.1f} ms per dictation"


# ===========================================================================
# Consumer 3 — result_thread wiring, with no config or corpus access
# ===========================================================================
def test_result_thread_feeds_all_three_consumers():
    import result_thread as rt

    def check():
        known = rt._harness_known_tokens()
        assert {"althys", "zevrin", "arvenyx", "quorix"} <= known, sorted(known)[:8]
        assert rt._custom_dictionary_terms() == TEST_DICT
        corrected, log = rt._correct_context_names(
            "we use zevrinn storage", context_entities=[])
        assert corrected == "we use zevrinn storage" and log == []
        cands = rt._harness_candidates("we use zevrinn storage", [])
        assert [c.pair() for c in cands] == [("zevrinn", "Zevrin")], cands
        assert cands[0].kind == FORCE, cands[0]
        # And the protection half: a curated term is never a source.
        assert rt._harness_candidates("we ran it on Althys today",
                                      ["Althen"]) == []
    _with_dict(TEST_DICT, check)


def test_result_thread_runs_explicit_aliases_without_window_context():
    import result_thread as rt

    def check():
        corrected, log = rt._correct_context_names(
            "we use zevrinn storage", context_entities=[])
        assert corrected == "we use Zevrin storage", (corrected, log)
        assert [entry[:2] for entry in log] == [["zevrinn", "Zevrin"]]
        # Explicit aliases are deterministic exact-occurrence decisions.
        # No model may delete Zevrin or relocate it while preserving a global
        # count, so the runtime cleanup gate must be closed.
        assert not rt._will_call_cleanup(
            {"enabled": True}, corrected, skip=False,
            deterministic_name_fixes=log)

        corrected2, log2 = rt._correct_context_names(
            "we use zevrinn storage and Zevrin is documented", [])
        assert corrected2.count("Zevrin") == 2 and log2, corrected2
        assert not rt._will_call_cleanup(
            {"enabled": True}, corrected2, skip=False,
            deterministic_name_fixes=log2)

    _with_dict(TEST_DICT_WITH_ALIASES, check)


def test_result_thread_survives_no_dictionary():
    import result_thread as rt
    cd.clear()
    assert rt._custom_dictionary_terms() == []
    assert forced(rt._harness_candidates("we use zevrinn storage", ["Zevrin"])) == []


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
        finally:
            cd.clear()
    print(f"\n{passed} passed, {failed} failed ({passed + failed} total)")
    return failed == 0


if __name__ == "__main__":
    sys.exit(0 if _run_all() else 1)
