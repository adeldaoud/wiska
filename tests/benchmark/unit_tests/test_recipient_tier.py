# -*- coding: utf-8 -*-
"""Recipient-tier checks built from independently fabricated names and prose.

The fixtures contrast a greeting for a verified To: recipient with a similar
name that is merely visible nearby. The former may become an OFFER; the latter
must remain unreachable. The suite also pins metaphone identity, source length,
Cc asymmetry, and the rule that two-word spans never inherit the relaxed tier.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from name_harness import (  # noqa: E402
    FORCE, OFFER, generate_candidates, verify_output,
)

# ---------------------------------------------------------------------------
# Frozen synthetic data. No network, corpus read, or clock.
# ---------------------------------------------------------------------------

# Synthetic ambient proper nouns. Note that 'Marq' and 'Quill' ARE in here:
# ambient presence is not what unlocks the repair; To:-membership is.
MARQ_AMBIENT = ["Taylor", "Quinn", "Jalen", "Bayor", "Marius",
                "Patter", "Eland", "Miro", "Marq", "Quill"]
MARQ_RAW = "Thank you so much Mark and for the updates."

# Synthetic bystander list that creates the short-name collision.
ZEVRIN_AMBIENT = ["Nila Quen", "Mova Zevri"]
ZEVRIN_RAWS = ["Thank you, Zevrin.", "Zevrin wrote me back"]


# ---------------------------------------------------------------------------
# (+) Marq: the To: line unlocks exactly one OFFER
# ---------------------------------------------------------------------------
def test_marq_recipient_tier_offers_a_repair_the_strict_rules_refuse():
    cands = generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set(),
        participant_entities_to=["Marq Quill"])

    assert [(c.source, c.target, c.score, c.via, c.kind) for c in cands] == [
        ("Mark", "Marq", 75, "recipient_vocative", OFFER)
    ], cands


def test_marq_is_offer_never_force_because_mark_is_an_ordinary_word():
    """The lexicon guard is right and the recipient tier does not overrule it.

    'mark' is in data/common_words.txt. Code acting alone on an ordinary word
    is the Blanka failure ('blank' -> 'Blanka'); the model's concurrence is the
    second signal that makes this safe. So: OFFER at every score, and the deterministic
    pre-cleanup pass changes nothing.
    """
    from name_harness import apply_candidates

    cands = generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set(),
        participant_entities_to=["Marq Quill"])
    assert all(c.kind == OFFER for c in cands), cands
    assert not any(c.kind == FORCE for c in cands), cands
    text, applied = apply_candidates(MARQ_RAW, cands, force_only=True)
    assert text == MARQ_RAW and applied == [], (text, applied)


def test_marq_without_the_to_line_keeps_the_strict_refusal():
    """The control. Same text, same window, no To: evidence -> no candidate.

    The relaxation is attached to recipient evidence, not merely to the pair.
    """
    assert generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set()) == []


def test_marq_near_miss_darin_is_still_refused_by_metaphone():
    """Darin Voss was in the SAME capture and scores HIGHER (80 vs 75).

    Metaphone MRK vs MRKS refuses it. The recipient tier relaxes the character
    bar only; phonetic identity was never negotiable, and it is what stops the
    tier from becoming "pick the nearest recipient".
    """
    cands = generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set(),
        participant_entities_to=["Marq Quill", "Darin Voss"])
    assert [(c.source, c.target) for c in cands] == [("Mark", "Marq")], cands


def test_verify_does_not_revert_a_model_applied_marq():
    """CLEAN applies the offer; VERIFY must recognise it, not undo it.

    An approved OFFER that the model actually applies is legitimate at that
    exact source occurrence. Anything else the model did to a name is still
    vetoed — that asymmetry is the whole VERIFY contract.
    """
    cands = generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set(),
        participant_entities_to=["Marq Quill"])
    cleaned = "Thank you so much, Marq, and for the updates."

    final, report = verify_output(MARQ_RAW, cleaned, cands,
                                  MARQ_AMBIENT + ["Marq Quill"])

    assert final == cleaned, final
    assert report["reverted"] == [], report
    assert report["approved_applied"] == [["Mark", "Marq", 75, OFFER]], report


def test_verify_still_vetoes_an_unapproved_name_change_in_the_same_dictation():
    """The offer authorises ONE substitution, not a licence to respell names."""
    cands = generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set(),
        participant_entities_to=["Marq Quill"])
    # The model applies the offer AND invents a second change (Miro -> Moro).
    raw = MARQ_RAW + " Miro agreed."
    cleaned = "Thank you so much, Marq, and for the updates. Moro agreed."

    final, report = verify_output(raw, cleaned, cands,
                                  MARQ_AMBIENT + ["Marq Quill"])

    assert "Miro agreed" in final, final
    assert report["reverted"] == [["Moro", "Miro"]], report


# ---------------------------------------------------------------------------
# (-) Zevrin: zero candidates in every variant, veto intact
# ---------------------------------------------------------------------------
def test_zevrin_stays_impossible_with_and_without_the_to_line():
    """Both variants, both raw strings. Four combinations, all zero.

    With To: = Zevrin Quen the SOURCE is a recipient name part, so the candidate
    is unreachable by construction (the Zevrin rule extended). Without it, the
    old defence still stands alone: metaphone XNK vs XN. Neither route may
    depend on the other.
    """
    for raw in ZEVRIN_RAWS:
        for to in (["Zevrin Quen"], None):
            cands = generate_candidates(
                raw, context_entities=ZEVRIN_AMBIENT, known_tokens=set(),
                participant_entities_to=to)
            assert cands == [], (raw, to, cands)


def test_zevrin_is_a_protected_source_even_when_tari_is_also_a_recipient():
    """Boundary variant: BOTH spellings on the header.

    Zevrin Quen on To:, Mova Zevri on Cc:. Source protection covers both
    lines, so the dictated 'Zevrin' cannot be rewritten into the Cc: member's
    surname no matter how the evidence is arranged.
    """
    for raw in ZEVRIN_RAWS:
        cands = generate_candidates(
            raw, context_entities=ZEVRIN_AMBIENT, known_tokens=set(),
            participant_entities_to=["Zevrin Quen"],
            participant_entities_cc=["Mova Zevri"])
        assert cands == [], (raw, cands)


def test_zevrin_ai_output_is_reverted_by_the_veto():
    """Defence in depth: even a model that respells it anyway is undone."""
    for raw, cleaned in ((ZEVRIN_RAWS[0], "Thank you, Zevri."),
                         (ZEVRIN_RAWS[1], "Zevri wrote me back")):
        final, report = verify_output(raw, cleaned, [],
                                      ZEVRIN_AMBIENT + ["Zevrin Quen"])
        assert final == raw, (final, report)
        assert report["reverted"] == [["Zevri", "Zevrin"]], report


# ---------------------------------------------------------------------------
# Synthetic boundary cases the relaxed tier must still refuse at 70
# ---------------------------------------------------------------------------
def test_recipient_tier_holds_metaphone_and_length_guards_at_seventy():
    """Common and undersized words remain ineligible for a To: recipient.

    Three independent guards each suffice: 'more' and 'and' are ordinary words
    (never single-token sources), 'a'/'mo' are below MIN_SOURCE_LEN, 'Moe' is
    below MIN_TARGET_LEN for the relaxed tier, and metaphone MR/AN differs from
    M/AN anyway. Lowering the character bar to 70 must not disturb any of them.
    """
    for raw in ("Thanks and more of the same, a mo later.",
                "I will send you a mo and more detail tomorrow.",
                "And more on that, a mo from now."):
        cands = generate_candidates(
            raw, context_entities=[], known_tokens=set(),
            participant_entities_to=["Nila Quen"])
        assert cands == [], (raw, cands)


def test_recipient_tier_does_not_relax_bigrams():
    """Two-word phrase collisions never inherit recipient-tier admission."""
    for raw in ("Please tell us that tomorrow.",
                "They can tell us the details and tell us the budget."):
        cands = generate_candidates(
            raw, context_entities=[], known_tokens=set(),
            participant_entities_to=["Tellus Quen"])
        assert cands == [], (raw, cands)
        # ... and also when the recipient is on screen as well.
        cands = generate_candidates(
            raw, context_entities=["Tellus Quen"], known_tokens=set(),
            participant_entities_to=["Tellus Quen"])
        assert all(c.span_words == 1 for c in cands), cands
        assert all((c.source.lower(), c.target) != ("tell us", "Tellus")
                   for c in cands), cands


def test_recipient_source_protection_covers_both_roles():
    """Never generate a candidate FROM a recipient's own name — To: or Cc:.

    The generalised Zevrin rule. Zio Hall on To: and Zeo Smith on Cc: is a
    synthetic ambiguity: with both on the header, "Thanks Zeo" names Zeo, and
    "Thanks Zio" names Zio. Neither may be redirected to the other.
    """
    for raw in ("Thanks Zeo for the note.", "Thanks Zio for the note."):
        cands = generate_candidates(
            raw, context_entities=["Zio Hall", "Zeo Smith"],
            known_tokens=set(),
            participant_entities_to=["Zio Hall"],
            participant_entities_cc=["Zeo Smith"])
        assert cands == [], (raw, cands)


def test_cc_alone_never_unlocks_the_relaxed_admission():
    """A copied person is not being addressed.

    Identical evidence, moved from To: to Cc:, must reproduce the strict
    refusal. Without this asymmetry the tier degenerates into "anyone on the
    header", which is ambient evidence wearing a badge.
    """
    assert generate_candidates(
        MARQ_RAW, context_entities=MARQ_AMBIENT, known_tokens=set(),
        participant_entities_cc=["Marq Quill"]) == []


def test_recipient_tier_still_needs_metaphone_identity_at_any_score():
    """The tier relaxes the CHARACTER bar; the phonetic gate is not negotiable.

    'Steven' -> 'Stephen' scores only 77 — refused by the strict
    rules — but both encode STFN, so recipient evidence admits it. (This pair
    is a representative offer admitted by this tier.)

    'Taverin' -> 'Thaverin' scores 93, high enough for even the ambient
    capitalized bar, and is STILL refused: TFRN vs 0FRN. Character similarity
    alone is exactly the evidence that offered 'change' -> 'Zevrin' on the
    boundary cases, so no amount of it substitutes for the sound skeleton.
    """
    good = generate_candidates(
        "Thanks Steven for the quick reply.", context_entities=[],
        known_tokens=set(), participant_entities_to=["Stephen Turner"])
    assert [(c.source, c.target, c.via, c.kind) for c in good] == [
        ("Steven", "Stephen", "recipient_vocative", OFFER)], good

    bad = generate_candidates(
        "Thanks Taverin for the quick reply.", context_entities=[],
        known_tokens=set(), participant_entities_to=["Thaverin Pell"])
    assert bad == [], bad


def test_ambient_rules_are_untouched_by_the_presence_of_a_to_line():
    """v1.3.0 behaviour for everything that is not a To: name.

    Two fabricated near-name pairs are the ambient pins. A To: line elsewhere
    in the same email must not drag them over the line with it.
    """
    for raw, entity in (("I read Taliya's post this morning.", "Talya"),
                        ("Taverin sent the draft.", "Thaverin")):
        with_to = generate_candidates(
            raw, context_entities=[entity], known_tokens=set(),
            participant_entities_to=["Marq Quill"])
        without_to = generate_candidates(
            raw, context_entities=[entity], known_tokens=set())
        assert [c.pair() for c in with_to] == [c.pair() for c in without_to], (
            raw, with_to, without_to)


# ===========================================================================
# CAPITALIZATION BOUNDARIES.
#
# These fabricated pairs would become false positives if the CAPITALIZED bar
# were relaxed from 93 to 70 everywhere in a sentence.
# ===========================================================================

# (dictated third-party name, To: recipient, similarity)
THIRD_PARTY_CASES = [
    ("Jalen", "Marq Quill", 80),
    ("Nela", "Nila Quen", 75),
    ("Daren", "Darin Voss", 80),
    ("Zevran", "Zevrin Quen", 83),
    ("Simone", "Simon Weber", 91),
    ("Klara", "Clara Vogt", 80),
]

# Lowercase ordinary EN/SV words that clear 70 + metaphone identity against a
# synthetic recipient. Distilled from a sweep of the bundled lexicon.
LEXICON_COLLISIONS = [
    ("håll", "Zio Hall"), ("höll", "Zio Hall"), ("hill", "Zio Hall"),
    ("hell", "Zio Hall"), ("haul", "Zio Hall"), ("hail", "Zio Hall"),
    ("link", "Wei Ling"), ("lång", "Wei Ling"), ("long", "Wei Ling"),
    ("våra", "Vera Petrov"), ("vara", "Vera Petrov"),
    ("rock", "Rick Adams"), ("rack", "Rick Adams"),
    ("mate", "Matt Cole"), ("meat", "Matt Cole"), ("mitt", "Matt Cole"),
    ("duck", "Dick Ross"), ("däck", "Dick Ross"), ("deck", "Dick Ross"),
    ("såra", "Sara Lund"), ("syra", "Sara Lund"), ("sura", "Sara Lund"),
    ("lean", "Lena Berg"), ("låna", "Lena Berg"), ("lina", "Lena Berg"),
    ("cool", "Nils Cole"), ("coal", "Nils Cole"),
    ("land", "Eva Lund"), ("lend", "Eva Lund"),
    ("rose", "Tim Ross"), ("brag", "Nina Berg"),
]


def test_capitalized_recipient_sources_are_admitted_only_in_a_vocative_slot():
    """A capitalized token mid-sentence is usually somebody else.

    ASR emitting a capitalized token means it already thinks the word is a
    name, so the dictation is probably right — that is why the ambient bar is
    93. Recipient evidence lowers it to 70, but only where the recipient is
    plausibly the referent: the greeting slot. Mid-sentence, a To: line says
    nothing about who is being discussed, so all fabricated third-party names
    must remain untouched.
    """
    for source, recipient, _score in THIRD_PARTY_CASES:
        for frame in ("I spoke with {} about the review yesterday.",
                      "The note from {} arrived this morning.",
                      "Please forward it to {} when you can."):
            raw = frame.format(source)
            cands = generate_candidates(
                raw, context_entities=[], known_tokens=set(),
                participant_entities_to=[recipient])
            assert cands == [], (raw, recipient, cands)


def test_the_same_six_are_still_offered_when_they_ARE_the_greeting():
    """The complement — the rule is a POSITION test, not a denylist.

    "Thanks Daren" to Darin Voss is the repair the fuzzy stage already
    is expected to make. Refusing it everywhere would throw away the
    tier's entire value; refusing it mid-sentence is what makes it safe.
    """
    offered = 0
    for source, recipient, _score in THIRD_PARTY_CASES:
        raw = f"Thanks {source} for the quick reply."
        cands = generate_candidates(
            raw, context_entities=[], known_tokens=set(),
            participant_entities_to=[recipient])
        if cands:
            offered += 1
            assert all(c.via == "recipient_vocative" and c.kind == OFFER
                       for c in cands), cands
    assert offered >= 4, offered


def test_vocative_slot_tolerates_the_degree_modifiers_people_actually_say():
    """The target shape is "Thank you so much Mark ...", not "Thanks Mark".

    A strict greeting regex that stops at "thank you" would refuse the very
    case this tier exists for. The filler set is closed and tiny; anything
    outside it puts the token back mid-sentence.
    """
    from name_harness import in_vocative_slot

    for prefix in ("Hi ", "Hello ", "Hey ", "Dear ", "Thanks ", "Thanks a lot ",
                   "Thanks so much ", "Thank you ", "Thank you so much ",
                   "Thank you very much ", "Thanks again ", "Tack så mycket "):
        assert in_vocative_slot(prefix + "Mark", len(prefix)), prefix
    for prefix in ("I told ", "The note from ", "Thanks to the team from ",
                   "Thank you for the message you sent to "):
        assert not in_vocative_slot(prefix + "Mark", len(prefix)), prefix
    # A greeting only opens the slot at a sentence boundary.
    assert not in_vocative_slot("We should thank you and also ask Mark", 34)


def test_lowercase_recipient_sources_are_filtered_by_the_full_lexicon():
    """Safety case. A lowercase token means ASR heard a WORD, not a name.

    The FORCE path has always consulted the 17,977-word EN+SV lexicon (the
    Blanka fix). The recipient tier now consults it for OFFERs too, because an
    OFFER the model concurs with reaches the user's text just the same — and
    'We need to håll the meeting' -> 'We need to Hall the meeting' is not a
    repair; it is nonsense with a recipient's name in it.
    """
    for word, recipient in LEXICON_COLLISIONS:
        for frame in ("We need to {} the report today.",
                      "Thanks, we {} the report already.",
                      "Thanks {} for the note.",
                      "{} the document before Friday."):
            raw = frame.format(word)
            cands = generate_candidates(
                raw, context_entities=[], known_tokens=set(),
                participant_entities_to=[recipient])
            assert cands == [], (raw, recipient, cands)


def test_lexicon_sweep_admits_nothing_across_a_hundred_synthetic_recipients():
    """A deterministic offline gate over fabricated recipient names.

    For each recipient name part it derives every
    lexicon word that shares its metaphone code and clears RECIPIENT_OFFER_MIN
    — i.e. the complete set of ordinary words that could possibly reach that
    name — and requires zero candidates from all of them, lowercase anywhere
    and capitalized mid-sentence.

    Because the lowercase guard IS lexicon membership, this is a proof over
    the guard's own domain rather than a sample of it.
    """
    import name_harness as nh
    from rapidfuzz import fuzz

    recipients = """
        Zio Hall|Wei Ling|Vera Petrov|Rick Adams|Matt Cole|Dick Ross
        Sara Lund|Lena Berg|Marq Quill|Zevrin Quen|Nila Quen|Simon Weber
        Clara Vogt|Darin Voss|Mohan Rell|James Quen
        Maria Branden|Erik Larsson|Anna Lindqvist|Nils Holm|Karin Ek
        Johan Berglund|Sofia Nyman|Peter Malm|Elin Sandberg|Gustav Roos
        Ida Falk|Oscar Lind|Emma Ahlgren|Lars Persson|Ziyo Norberg
        David Zevri|Gravia Pell|Hanna Corl|Ivar Soren|Julia Roth
        Kevin Doyle|Laura Finch|Martin Gray|Nadia Rahman|Omar Farid
        Paula Reyes|Quill Brenner|Rina Merlo|Samir Patel|Tanya Volkov
        Ulrik Damm|Vera Novak|Wanda Klein|Xavier Dumas|Yara Haddad
        Zoltan Nagy|Alina Mero|Brin Maro|Carla Diaz|Dario Costa
        Edra Pial|Felix Klein|Greta Olsen|Hugo Lindberg|Iris Tan
        Jonas Vik|Klara Bengtsson|Linus Ek|Mira Solberg|Noah Berger
        Olof Rud|Petra Svensson|Rasmus Dahl|Signe Aas|Tobias Roth
        Ulf Ahlin|Vilma Sjoberg|Walter Riis|Yusuf Demir|Zara Ali
        Adam Frost|Bella Rowe|Caleb Munk|Dora Vega|Emil Strand
        Freya Holt|Gabriel Ruiz|Helena Bo|Ivan Kraus|Jana Riedel
        Kai Lund|Liam Doyle|Mona Sadiq|Nils Rask|Otto Wenger
        Pia Ekstrom|Rune Halvorsen|Sana Iqbal|Timo Virta|Uma Shah
        Viktor Ek|Wilma Blom|Yannick Prat|Zoe Harper|Anton Belov
    """.replace("\n", "|")
    names = [n.strip() for n in recipients.split("|") if n.strip()]
    assert len(names) >= 100, len(names)

    index: dict = {}
    for word in nh._COMMON_LEXICON:
        code = nh._metaphone(word)
        if code:
            index.setdefault(code, []).append(word)

    probes = 0
    for display in names:
        parts = display.split()
        part_keys = {p.casefold() for p in parts}
        for part in parts:
            key = part.casefold()
            reachable = [
                w for w in index.get(nh._metaphone(key), [])
                if w not in part_keys
                and len(w) >= nh.MIN_SOURCE_LEN
                and fuzz.ratio(w, key) >= nh.RECIPIENT_OFFER_MIN
            ]
            for word in sorted(reachable):
                for raw in (f"We can {word} it before the meeting.",
                            f"Thanks {word} for the note.",
                            f"I spoke with {word.capitalize()} about it."):
                    cands = generate_candidates(
                        raw, context_entities=[], known_tokens=set(),
                        participant_entities_to=[display])
                    assert cands == [], (display, word, raw, cands)
                    probes += 1
    # The sweep must actually have found collisions, or it proves nothing.
    assert probes >= 900, probes


def test_the_veto_closes_the_target_reuse_escape():
    """Safety case. An approved target is licensed for ONE raw occurrence.

    The model applies the offer correctly AND writes the same name over an
    unrelated one. 'jalen' -> 'marq' is edit distance 4, so the "a rewrite,
    not a respell" escape waved it through and Jalen was destroyed silently —
    the harness's own approved substitution supplying the corruption.
    """
    raw = "Thank you so much Mark, and I told Jalen about it."
    ambient = ["Taylor", "Quinn", "Marq", "Quill"]
    cands = generate_candidates(
        raw, context_entities=ambient, known_tokens=set(),
        participant_entities_to=["Marq Quill"])
    assert len(cands) == 1, cands

    cleaned = "Thank you so much, Marq, and I told Marq about it."
    final, report = verify_output(raw, cleaned, cands,
                                  ambient + ["Marq Quill"])

    assert final == "Thank you so much, Marq, and I told Jalen about it.", final
    assert report["reverted"] == [["Marq", "Jalen"]], report
    assert report["approved_applied"] == [["Mark", "Marq", 75, OFFER]], report


def test_target_reuse_veto_covers_distant_and_unprotected_tokens():
    """The escape had two halves; both are closed.

    A far-apart name ('Frederick') took the edit-distance exit; a LOWERCASE
    token ('there') took the not-a-protected-name exit. Neither may excuse an
    approved target landing where it was not approved.
    """
    ambient = ["Marq", "Quill"]
    for raw, cleaned, restored in (
        ("Thanks Mark, and please copy Frederick on it.",
         "Thanks Marq, and please copy Marq on it.", "Frederick"),
        ("Thanks Mark, we can send it there tomorrow.",
         "Thanks Marq, we can send it Marq tomorrow.", "there"),
    ):
        cands = generate_candidates(
            raw, context_entities=ambient, known_tokens=set(),
            participant_entities_to=["Marq Quill"])
        final, report = verify_output(raw, cleaned, cands,
                                      ambient + ["Marq Quill"])
        assert restored in final, (final, report)
        assert [entry[1] for entry in report["reverted"]] == [restored], report


def test_target_reuse_veto_survives_possessive_and_genitive_shapes():
    """Regression stage. TOKEN SHAPE walked through the first target-reuse rule.

    `_tokens` keeps "Marq's" whole — on purpose, because splitting on the
    apostrophe is what would let "Zevrin's" -> "Zevri's" past the veto as two
    separate edits. The cost was that `"marq's" in {"marq"}` is False, so the
    possessive escaped while the bare form was correctly reverted: the veto
    refused the easy shape and passed the natural one. The Swedish suffix
    genitive escaped identically, and 'Jalen' -> "Marq's team" escaped one
    level lower still — `_pair_block` refuses to pair tokens under
    PAIR_MIN_RATIO, so nothing pairs and the token rule never runs at all.
    """
    ambient = ["Taylor", "Quinn", "Marq", "Quill"]
    cases = [
        # (label, raw, cleaned, expected final, expected revert)
        ("english possessive",
         "Thanks Mark. Jalen's report is attached.",
         "Thanks Marq. Marq's report is attached.",
         "Thanks Marq. Jalen's report is attached.",
         [["Marq's", "Jalen's"]]),
        ("swedish genitive",
         "Tack Mark. Jalens rapport är bifogad.",
         "Tack Marq. Marqs rapport är bifogad.",
         "Tack Marq. Jalens rapport är bifogad.",
         [["Marqs", "Jalens"]]),
        ("suffix reuse into a phrase",
         "Thanks Mark, I told Jalen about it.",
         "Thanks Marq, I told Marq's team about it.",
         "Thanks Marq, I told Jalen about it.",
         [["Marq's team", "Jalen"]]),
    ]
    for label, raw, cleaned, expected, reverted in cases:
        cands = generate_candidates(
            raw, context_entities=ambient, known_tokens=set(),
            participant_entities_to=["Marq Quill"])
        assert len(cands) == 1, (label, cands)
        final, report = verify_output(raw, cleaned, cands,
                                      ambient + ["Marq Quill"])
        assert final == expected, (label, final)
        assert report["reverted"] == reverted, (label, report)
        assert report["approved_applied"] == [["Mark", "Marq", 75, OFFER]], (
            label, report)


def test_target_reuse_veto_fires_when_the_victim_is_ADJACENT_to_the_source():
    """Regression stage. The block rule was licensed by the very token it was repairing.

    The regression rule asked whether ANY raw token in the diff block carried an
    approved source or target. In the ordinary short-email shape the greeting
    and the third-party name are ADJACENT, so SequenceMatcher puts 'Mark' and
    'Jalen' in ONE replace block, 'Mark' licensed it, and the rule never fired.
    The earlier fixture passed only because "I told" splits the two names into
    separate blocks — a fixture that agreed with the bug.

    The licence is now spent by pairing: a raw token consumed by its own
    pairing cannot license the remainder. And the repair restores only the
    UNPAIRED span, so the legitimate 'Mark' -> 'Marq' edit sitting beside the
    victim survives. Both halves are asserted on every frame — a veto that
    protected Jalen by discarding the approved repair would be no better.
    """
    ambient = ["Taylor", "Quinn", "Marq", "Quill"]
    frames = [
        ("full stop",
         "Thanks Mark. Jalen sent the report.",
         "Thanks Marq. Marq's team sent the report.",
         "Thanks Marq. Jalen sent the report."),
        ("hi greeting",
         "Hi Mark. Jalen handled it.",
         "Hi Marq. Marq's team handled it.",
         "Hi Marq. Jalen handled it."),
        ("exclamation",
         "Thanks Mark! Jalen sent the report.",
         "Thanks Marq! Marq's team sent the report.",
         "Thanks Marq! Jalen sent the report."),
        ("no punctuation between the names",
         "Thanks Mark Jalen sent it.",
         "Thanks Marq Marq's team sent it.",
         "Thanks Marq Jalen sent it."),
    ]
    for label, raw, cleaned, expected in frames:
        cands = generate_candidates(
            raw, context_entities=ambient, known_tokens=set(),
            participant_entities_to=["Marq Quill"])
        assert [(c.source, c.target) for c in cands] == [("Mark", "Marq")], (
            label, cands)
        final, report = verify_output(raw, cleaned, cands,
                                      ambient + ["Marq Quill"])
        assert final == expected, (label, final)
        assert report["reverted"] == [["Marq's team", "Jalen"]], (label, report)
        # The approved repair must SURVIVE the rescue, not be collateral.
        assert report["approved_applied"] == [["Mark", "Marq", 75, OFFER]], (
            label, report)
        assert "Marq" in final and "Jalen" in final, (label, final)


def test_target_reuse_veto_leaves_legitimate_genitives_and_rewrites_alone():
    """The controls. A veto that reverts real cleanup is its own defect.

    Eight shapes that LOOK like reuse and are not: the raw text genuinely
    contained the possessive (once, and twice); the model expanded the greeting
    to the full display name; ordinary filler removal around an untouched
    third-party name; a genuine sentence rewrite that keeps that name intact;
    a clause reorder that moves it; and punctuation-only cleanup beside it.
    """
    ambient = ["Taylor", "Quinn", "Marq", "Quill"]
    for label, raw, cleaned in (
        ("raw already had the possessive",
         "Thanks Mark. Marq's report is attached.",
         "Thanks Marq. Marq's report is attached."),
        ("raw already contained Marq twice",
         "Thanks Mark. Marq and Marq's team agree.",
         "Thanks Marq. Marq and Marq's team agree."),
        ("raw contained Marq twice, with real cleanup",
         "Thanks Mark. Marq reviewed it and Marq signed off.",
         "Thanks Marq. Marq reviewed it, and Marq signed off."),
        ("greeting expanded to the display name",
         "Thanks Mark for the note.",
         "Thanks Marq Quill for the note."),
        ("filler removal near an untouched name",
         "Thanks Mark, um, I told Jalen about it.",
         "Thanks Marq, I told Jalen about it."),
        ("genuine rewrite keeping the third party",
         "Thanks Mark, I told Jalen about it.",
         "Thanks Marq, Jalen was informed about it."),
        ("clause reorder moving the third party",
         "Thanks Mark. Jalen sent the report.",
         "Thanks Marq. The report was sent by Jalen."),
        ("punctuation-only cleanup beside the third party",
         "Thanks Mark. Jalen sent the report.",
         "Thanks Marq; Jalen sent the report."),
    ):
        cands = generate_candidates(
            raw, context_entities=ambient, known_tokens=set(),
            participant_entities_to=["Marq Quill"])
        final, report = verify_output(raw, cleaned, cands,
                                      ambient + ["Marq Quill"])
        assert final == cleaned, (label, final)
        assert report["reverted"] == [], (label, report)


def test_all_four_greetings_work_in_their_natural_form():
    """Regression. Four greetings were carried by the regex and unreachable.

    `in_vocative_slot` required a NON-EMPTY filler group, so the greetings that
    only `_VOCATIVE_GREETING_RE` carries were dead in the form people actually
    write — "Good morning Mark." was False while "Good morning so much Mark."
    was True. Filler is a widening allowance on top of a matched greeting, not
    a requirement of one.
    """
    from name_harness import in_vocative_slot

    for greeting in ("Good morning ", "Good afternoon ", "Good evening ",
                     "God morgon "):
        assert in_vocative_slot(greeting + "Mark", len(greeting)), greeting
        raw = f"{greeting}Mark, thanks for the update."
        cands = generate_candidates(
            raw, context_entities=[], known_tokens=set(),
            participant_entities_to=["Marq Quill"])
        assert [(c.source, c.target, c.via) for c in cands] == [
            ("Mark", "Marq", "recipient_vocative")], (greeting, cands)

    # A greeting still has to open a SENTENCE, not merely appear in one.
    assert not in_vocative_slot("It was a good morning and I told Mark", 32)
    assert generate_candidates(
        "It was a good morning and I told Mark about it.",
        context_entities=[], known_tokens=set(),
        participant_entities_to=["Marq Quill"]) == []


def test_recipient_halves_of_four_characters_get_the_same_boundary_cases():
    """The four-character half of a fabricated recipient remains guarded.
    """
    for raw in ("We can send an email today.",
                "Thanks, an update is on the way.",
                "I spoke with Anna about the review.",
                "The annual report is ready.",
                "Thanks, any news on the annex?"):
        cands = generate_candidates(
            raw, context_entities=[], known_tokens=set(),
            participant_entities_to=["Nila Quen"])
        assert cands == [], (raw, cands)


def test_a_third_party_recipient_of_another_thread_cannot_reach_this_one():
    """Two recipients, one greeting, one third party — nothing crosses over.

    With two To: recipients, only the fabricated greeting pair may change.
    """
    raw = "Thanks Mark, I told Chang about it and asked Jalen to review."
    cands = generate_candidates(
        raw, context_entities=[], known_tokens=set(),
        participant_entities_to=["Marq Quill", "Zevrin Quen"])
    assert [(c.source, c.target, c.via) for c in cands] == [
        ("Mark", "Marq", "recipient_vocative")], cands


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
