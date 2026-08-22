# -*- coding: utf-8 -*-
"""#4/#77: contraction style control.

Users can choose whether formal English preserves or expands contractions.

Three settings (`auto` / `as_spoken` / `expand`) and two layers. The model
gets a STYLE line on the payload — it has to ride the payload because both
persistent-session providers bake their system prompt once at session spawn
— and this module's closed table runs deterministically for the no-AI path
and as the post-model sweep.

What is pinned here, in order of what could hurt a user:

  * the wire format, byte for byte, including the guarantee that the DEFAULT
    payload is unchanged from v1.2.0 (no STYLE line unless expansion applies);
  * the table's closure: unambiguous forms only, never 's / 'd / "let's";
  * the three hard overrides — code mode, non-English, quoted spans;
  * VERIFY non-interference: an expansion is not a name change, so the
    #117 veto must pass it through untouched.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from contraction_style import (  # noqa: E402
    AMBIGUOUS_CONTRACTIONS, AS_SPOKEN, AUTO, CONTRACTIONS, EXPAND,
    contains_contraction, expand_contractions, resolve_policy)
from name_harness import verify_output  # noqa: E402
from postprocessing.ai_processor import (  # noqa: E402
    CLEANUP_SYSTEM_PROMPT, CONTRACTION_STYLE_LINE, NO_CANDIDATES_HEADER,
    build_cleanup_payload, contraction_style_line)


# ===========================================================================
# The setting: three values x the two things that override them
# ===========================================================================
def test_policy_expand_and_as_spoken_are_absolute():
    assert resolve_policy(EXPAND) == EXPAND
    assert resolve_policy(EXPAND, detected_style="casual") == EXPAND
    assert resolve_policy(AS_SPOKEN, detected_style="formal") == AS_SPOKEN


def test_policy_auto_follows_the_detected_style():
    """`auto` reads the verdict the context agent already computes — the
    'style=formal' in 'mode=email, lang=en, style=formal'."""
    assert resolve_policy(AUTO, detected_style="formal") == EXPAND
    assert resolve_policy(AUTO, mode="email", detected_style="formal") == EXPAND
    for style in ("casual", "neutral", "", None):
        assert resolve_policy(AUTO, detected_style=style) == AS_SPOKEN, style


def test_policy_defaults_are_conservative():
    """The setting can ADD words to the user's text, so every unknown road
    leads to 'leave it alone': missing config, a typo, a stale value."""
    for setting in (None, "", "Expand ", "EXPAND", "nonsense", 7, [],
                    "as-spoken"):
        expected = EXPAND if str(setting).strip().lower() == "expand" \
            else AS_SPOKEN
        assert resolve_policy(setting, detected_style="casual") == expected, setting
    # ...and an unknown value falls back to auto, not to expand.
    assert resolve_policy("nonsense", detected_style="formal") == EXPAND
    assert resolve_policy("nonsense", detected_style="casual") == AS_SPOKEN


def test_policy_code_mode_always_wins():
    """A contraction inside code or a technical string is content."""
    for setting in (AUTO, AS_SPOKEN, EXPAND):
        assert resolve_policy(setting, mode="code",
                              detected_style="formal") == AS_SPOKEN, setting


def test_policy_never_touches_non_english():
    """The table is English-only; a Swedish apostrophe is a genitive."""
    for setting in (AUTO, EXPAND):
        assert resolve_policy(setting, detected_style="formal",
                              is_english=False) == AS_SPOKEN, setting


# ===========================================================================
# The table: what it expands, and what it deliberately does not
# ===========================================================================
def test_expansion_table_covers_the_unambiguous_forms():
    text = ("I don't think it doesn't matter, and they didn't say we can't, "
            "so I'll ask, I'm sure you're right, we've seen they've won and "
            "it won't be long — isn't that so?")
    out, applied = expand_contractions(text)
    for gone in ("don't", "doesn't", "didn't", "can't", "I'll", "I'm",
                 "you're", "we've", "they've", "won't", "isn't"):
        assert gone not in out, (gone, out)
    for present in ("do not", "does not", "did not", "cannot", "I will",
                    "I am", "you are", "we have", "they have", "will not",
                    "is not"):
        assert present in out, (present, out)
    assert len(applied) == 11, applied
    assert applied[0] == ["don't", "do not"], applied[0]


def test_expansion_is_case_preserving():
    out, _ = expand_contractions("Don't. DON'T. don't. I'm here, I'M here.")
    assert out == "Do not. DO NOT. do not. I am here, I AM here.", out
    # Curly apostrophes are the same contraction.
    assert expand_contractions("I don’t know")[0] == "I do not know"


def test_ambiguous_forms_are_left_alone():
    """'it's' is *it is* or *it has*; 'I'd' is *I would* or *I had*; "let's"
    is a different register, not a formal spelling of the same words.
    Guessing wrong is worse than not expanding — the model, which has the
    sentence, is the layer allowed to judge these."""
    text = ("It's late, he's gone, that's fine, I'd rather wait, they'd "
            "agree, let's start, and there's more.")
    out, applied = expand_contractions(text)
    assert out == text and applied == [], (out, applied)
    assert not contains_contraction(text)
    for form in AMBIGUOUS_CONTRACTIONS:
        assert form not in CONTRACTIONS, form
    for key in CONTRACTIONS:
        assert not key.endswith("'s") and not key.endswith("'d"), key


def test_expansion_never_matches_inside_a_word():
    for text in ("the dont file", "abcdon'tdef", "recantt"):
        assert expand_contractions(text)[0] == text, text


def test_expansion_skips_quoted_and_code_spans():
    """What someone else said, verbatim, is not ours to rewrite — and a
    string literal even less so."""
    text = ('She wrote "I don\'t agree" and I don\'t either; run `if you\'re` '
            "to check.")
    out, applied = expand_contractions(text)
    assert '"I don\'t agree"' in out, out
    assert "`if you're`" in out, out
    assert "and I do not either" in out, out
    assert [a[0] for a in applied] == ["don't"], applied


def test_expansion_is_idempotent_and_safe_on_edges():
    text = "I don't know."
    once, _ = expand_contractions(text)
    assert expand_contractions(once) == (once, []), once
    for edge in ("", None, "   ", "no contractions at all"):
        assert expand_contractions(edge)[1] == [], edge


def test_swedish_text_is_untouched_end_to_end():
    """Belt and braces on the language gate: even if the policy resolver
    were bypassed, the table matches nothing in Swedish."""
    swedish = ("Hej Veyra, jag tror inte att vi kan fortsätta med Zevrin just "
               "nu. Det är Taylors dator och Sannas rum.")
    assert expand_contractions(swedish) == (swedish, []), swedish
    assert resolve_policy(EXPAND, detected_style="formal",
                          is_english=False) == AS_SPOKEN


# ===========================================================================
# The wire: exact payload format, and the v1.2.0 default
# ===========================================================================
def test_payload_default_is_byte_identical_to_v1_2_0():
    """No setting and no policy produce no STYLE line."""
    expected = ("APPROVED NAME SUBSTITUTIONS: none. Do not change any name "
                "or proper noun.\n---\nThank you, Zevrin.")
    assert build_cleanup_payload("Thank you, Zevrin.") == expected
    assert build_cleanup_payload("Thank you, Zevrin.", None, None) == expected
    assert build_cleanup_payload("Thank you, Zevrin.", [],
                                 contraction_style=AS_SPOKEN) == expected
    assert contraction_style_line(None) == ""
    assert contraction_style_line("as_spoken") == ""
    assert contraction_style_line("nonsense") == ""


def test_payload_style_line_wire_format():
    payload = build_cleanup_payload("I don't think so.", [],
                                    contraction_style=EXPAND)
    assert payload == (
        "APPROVED NAME SUBSTITUTIONS: none. Do not change any name or "
        "proper noun.\n"
        "STYLE: formal — expand all contractions (don't → do not, it's → "
        "it is when 'it is', never invent new ones).\n"
        "---\nI don't think so."
    ), payload
    # Exactly one separator, and the STYLE line is one line of its own.
    assert payload.count("\n---\n") == 1
    header = payload.split("\n---\n")[0]
    assert header.count("\n") == 1
    assert header.splitlines()[0] == NO_CANDIDATES_HEADER
    assert header.splitlines()[1] == CONTRACTION_STYLE_LINE


def test_payload_style_line_composes_with_candidates():
    payload = build_cleanup_payload("we use zevrinn and don't stop",
                                    [("zevrinn", "Zevrin")],
                                    contraction_style=EXPAND)
    header, body = payload.split("\n---\n")
    lines = header.splitlines()
    assert len(lines) == 2, lines
    assert lines[0].startswith("APPROVED NAME SUBSTITUTIONS (computed")
    assert "'zevrinn' -> 'Zevrin'" in lines[0]
    assert lines[1] == CONTRACTION_STYLE_LINE
    assert body == "we use zevrinn and don't stop"


def test_system_prompt_documents_the_style_line():
    """The contract the payload relies on lives in the spawn-time system
    prompt — if the prompt does not describe the STYLE line, the model has
    no reason to obey it and every reason to echo it."""
    assert "STYLE:" in CLEANUP_SYSTEM_PROMPT
    assert "NEVER copy the header, the STYLE line" in CLEANUP_SYSTEM_PROMPT
    assert "no STYLE line" in CLEANUP_SYSTEM_PROMPT


def test_processor_passes_the_style_through_to_the_wire():
    """End-to-end through AIProcessor.process with a stubbed session, so the
    plumbing (not just build_cleanup_payload) is pinned."""
    from postprocessing import ai_processor as ap

    sent: list = []

    class _FakeSession:
        model = "haiku"

        def send(self, payload, timeout=0):
            sent.append(payload)
            return "KEEP"

    saved = ap._ClaudeCliSession.get
    try:
        ap._ClaudeCliSession.get = classmethod(lambda cls, model="haiku": _FakeSession())
        proc = ap.AIProcessor({"enabled": True, "provider": "claude_cli",
                               "system_prompt": "p"})
        proc.process("I don't think so.", system_prompt="p",
                     contraction_style=EXPAND)
        proc.process("I don't think so.", system_prompt="p",
                     contraction_style=AS_SPOKEN)
    finally:
        ap._ClaudeCliSession.get = saved
    assert len(sent) == 2, sent
    assert CONTRACTION_STYLE_LINE in sent[0], sent[0]
    assert "STYLE:" not in sent[1], sent[1]


# ===========================================================================
# Interplay with the #117 harness
# ===========================================================================
def test_verify_veto_never_reverts_an_expansion():
    """An expansion touches lowercase non-name tokens, so the veto should
    pass it through — including a fabricated name-regression shape. Pinned:
    the model expanding contractions, with the name harness fully armed."""
    raw = ("Thank you, Veyra. I don't think we can't proceed, and I'm sure "
           "you're right about Zevrin.")
    cleaned = ("Thank you, Veyra. I do not think we cannot proceed, and I am "
               "sure you are right about Zevrin.")
    final, report = verify_output(raw, cleaned, candidates=[],
                                  known_tokens={"veyra", "zevrin", "vera"})
    assert final == cleaned, final
    assert report["reverted"] == [], report
    # The deterministic sweep on the same text is then a no-op (idempotent),
    # which is what makes running it after VERIFY safe.
    assert expand_contractions(final) == (final, [])


def test_veto_still_protects_a_possessive_name():
    """The exemption above is a CLOSED set of contractions, not an
    apostrophe rule — because "Zevrin's" -> "Zevri's" is a possessive, and
    that is the exact corruption the veto exists to stop. A pattern like
    "apostrophe + short clitic" would have exempted it."""
    raw = "I read Zevrin's draft and I'm impressed."
    cleaned = "I read Zevri's draft and I am impressed."
    final, report = verify_output(raw, cleaned, [], {"zevri"})
    assert "Zevrin's draft" in final, final
    assert report["reverted"] == [["Zevri's", "Zevrin's"]], report
    assert "I am impressed" in final, final     # the expansion still stands


def test_deterministic_sweep_completes_what_the_model_missed():
    """If cleanup expands only some contractions, code completes the sweep."""
    raw = "I don't think we can't proceed, and I'm sure."
    model_output = "I do not think we can't proceed, and I'm sure."
    final, report = verify_output(raw, model_output, [], {"zevrin"})
    assert final == model_output and report["reverted"] == [], report
    swept, applied = expand_contractions(final)
    assert swept == "I do not think we cannot proceed, and I am sure.", swept
    assert [a[0] for a in applied] == ["can't", "I'm"], applied


def test_expansion_does_not_disturb_a_name_substitution():
    raw = "we use zevrinn storage and I don't like it"
    cleaned = "We use Zevrin storage and I do not like it."
    final, report = verify_output(raw, cleaned, [], {"zevrin"})
    assert final == cleaned, final
    assert report["reverted"] == [], report


# ===========================================================================
# The settings window is schema-driven — the dropdown must actually appear
# ===========================================================================
def test_setting_is_in_the_schema_as_a_dropdown():
    """src/ui/settings_window.py renders `type: str` + `options:` as a
    QComboBox, so the schema entry IS the UI. Pinned so a later edit that
    drops `options` (silently turning it into a free-text box the user can
    typo) fails here."""
    import yaml
    schema_path = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                               "src", "config_schema.yaml")
    with open(schema_path, "r", encoding="utf-8") as fh:
        schema = yaml.safe_load(fh)
    entry = schema["ai_processing"]["contraction_style"]
    assert entry["value"] == AUTO
    assert entry["type"] == "str"
    assert entry["options"] == [AUTO, AS_SPOKEN, EXPAND], entry["options"]
    assert len(entry["description"]) > 200, "the help button needs real text"
    for word in ("auto", "as_spoken", "expand", "contraction"):
        assert word in entry["description"].lower(), word

    ui_path = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                           "src", "ui", "settings_window.py")
    with open(ui_path, "r", encoding="utf-8") as fh:
        ui = fh.read()
    assert "'options' in meta" in ui and "create_combobox" in ui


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
