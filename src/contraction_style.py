# -*- coding: utf-8 -*-
"""Contraction style control (#4/#77).

Users can choose whether formal dictation preserves or expands contractions.

`ai_processing.contraction_style` has three values:

  * ``auto`` (default) — expand when the context agent judged the surface
    formal (the ``style=formal`` it already derives for email), otherwise
    leave the dictation exactly as spoken.
  * ``as_spoken`` — never touch a contraction.
  * ``expand`` — always write them out.

Two layers implement it, deliberately:

  (a) **The model.** When expansion applies, `build_cleanup_payload` adds one
      ``STYLE:`` line to the payload.  It has to ride the payload rather than
      the system prompt because the persistent Claude CLI provider bakes its
      instructions once at session spawn (`_ClaudeCliSession.SYSTEM_PROMPT`)
      — a per-dictation style cannot live there. The model can handle the
      ambiguous forms ("it's" is *it is* or *it has*) with context.
  (b) **This module.** A closed table of contractions with exactly one
      expansion, applied deterministically.  It is what runs when Smart
      Cleanup is off (the schema default), when the provider times out, and
      as the post-model sweep for anything the model left behind.

The table is restricted to forms with a single reading.  ``'s`` (it's = it
is / it has) and ``'d`` (I'd = I would / I had) are left alone, and so is
``let's`` — "let us" is a different register, not a formal spelling of the
same words.  Guessing wrong is worse than not expanding.

Never applies to: non-English dictation (Swedish has no such contractions and
an apostrophe there is a genitive), code mode (a contraction inside a string
literal or an identifier is content), and quoted spans — what someone else
said, verbatim, is not ours to rewrite.
"""

from __future__ import annotations

import re

AUTO = "auto"
AS_SPOKEN = "as_spoken"
EXPAND = "expand"
VALID_STYLES = (AUTO, AS_SPOKEN, EXPAND)
DEFAULT_STYLE = AUTO

# One reading each.  Grouped by suffix so the closure rule is inspectable:
# every 'n't, 'll, 'm, 're and 've form whose expansion is not a judgement
# call — and nothing with 's or 'd, which always are.
CONTRACTIONS = {
    # -n't
    "don't": "do not",
    "doesn't": "does not",
    "didn't": "did not",
    "can't": "cannot",
    "won't": "will not",
    "shan't": "shall not",
    "isn't": "is not",
    "aren't": "are not",
    "wasn't": "was not",
    "weren't": "were not",
    "hasn't": "has not",
    "haven't": "have not",
    "hadn't": "had not",
    "shouldn't": "should not",
    "couldn't": "could not",
    "wouldn't": "would not",
    "mustn't": "must not",
    "needn't": "need not",
    # -'ll
    "i'll": "I will",
    "we'll": "we will",
    "you'll": "you will",
    "he'll": "he will",
    "she'll": "she will",
    "it'll": "it will",
    "they'll": "they will",
    "that'll": "that will",
    "there'll": "there will",
    # -'m
    "i'm": "I am",
    # -'re
    "we're": "we are",
    "you're": "you are",
    "they're": "they are",
    # -'ve
    "i've": "I have",
    "we've": "we have",
    "you've": "you have",
    "they've": "they have",
}

# Deliberately NOT expanded — recorded so the omissions read as decisions.
AMBIGUOUS_CONTRACTIONS = frozenset({
    "it's", "he's", "she's", "that's", "there's", "who's", "what's",
    "i'd", "we'd", "you'd", "he'd", "she'd", "they'd", "that'd",
    "let's",
})

_APOSTROPHES = "'’"

# Straight and curly apostrophes are the same contraction.
_CONTRACTION_RE = re.compile(
    r"(?<![\w" + _APOSTROPHES + r"])("
    + "|".join(re.escape(key).replace("'", "[" + _APOSTROPHES + "]")
               for key in sorted(CONTRACTIONS, key=len, reverse=True))
    + r")(?![\w" + _APOSTROPHES + r"])",
    re.IGNORECASE | re.UNICODE)

# Spans whose contents are quoted or code, and therefore verbatim. Single
# quotes are NOT a delimiter here: an apostrophe is one, and treating them as
# quotes would make every contraction its own "quoted span".
_VERBATIM_RE = re.compile(r'"[^"\n]*"|“[^”\n]*”|`[^`\n]*`')


def resolve_policy(setting, mode=None, detected_style=None,
                   is_english: bool = True) -> str:
    """The effective policy for ONE dictation: EXPAND or AS_SPOKEN.

    Pure.  The overrides win over the setting, in this order:

      1. ``mode == 'code'`` — always AS_SPOKEN.  A contraction inside code or
         a technical string is content; expanding it would corrupt it.
      2. non-English — always AS_SPOKEN.  The table is English-only.
      3. the user's setting; ``auto`` consults the context agent's style.

    An unknown or missing setting falls back to ``auto`` rather than to
    "expand", so a typo in config.yaml can never start rewriting text.
    """
    choice = str(setting or DEFAULT_STYLE).strip().lower()
    if choice not in VALID_STYLES:
        choice = DEFAULT_STYLE
    if str(mode or "").strip().lower() == "code":
        return AS_SPOKEN
    if not is_english:
        return AS_SPOKEN
    if choice == EXPAND:
        return EXPAND
    if choice == AS_SPOKEN:
        return AS_SPOKEN
    return EXPAND if str(detected_style or "").strip().lower() == "formal" \
        else AS_SPOKEN


def _verbatim_spans(text: str) -> list:
    return [(m.start(), m.end()) for m in _VERBATIM_RE.finditer(text or "")]


def _match_case(matched: str, replacement: str) -> str:
    """'Don't' -> 'Do not', "DON'T" -> 'DO NOT', "don't" -> 'do not'.

    'I' forms keep their capital either way, because the replacement string
    already carries it ("i'm" -> "I am").
    """
    letters = [c for c in matched if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return replacement.upper()
    if matched[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def expand_contractions(text: str) -> tuple:
    """Expand every unambiguous contraction outside quoted/code spans.

    Returns ``(text, applied)`` with ``applied`` a list of
    ``[matched, replacement]`` pairs in output order — names-free by
    construction (contractions only), so it is safe to log.
    """
    if not text:
        return text, []
    spans = _verbatim_spans(text)
    applied: list = []
    out: list = []
    cursor = 0
    for match in _CONTRACTION_RE.finditer(text):
        start, end = match.span()
        if any(s <= start and end <= e for s, e in spans):
            continue                      # inside a quote or a code span
        matched = match.group(0)
        key = matched.lower().replace("’", "'")
        replacement = CONTRACTIONS.get(key)
        if replacement is None:
            continue
        replacement = _match_case(matched, replacement)
        out.append(text[cursor:start])
        out.append(replacement)
        cursor = end
        applied.append([matched, replacement])
    if not applied:
        return text, []
    out.append(text[cursor:])
    return "".join(out), applied


def contains_contraction(text: str) -> bool:
    """True when `expand_contractions` would change something."""
    return bool(expand_contractions(text)[1])
