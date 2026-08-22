"""Deterministic name harness — ALIGN, FORCE, CLEAN, VERIFY.

The harness is the scaffolding around ONE cleanup model call:

    SENSE  -> capture the active window / draft (context_agent, Phase B)
    ALIGN  -> generate_candidates(): deterministic (dictated -> context)
              substitution proposals.  Microseconds, pure, testable.
    FORCE  -> apply high-confidence candidates at their exact raw spans,
              before cleanup can change offsets or collapse duplicates.
              If one applies, paste that deterministic result without CLEAN.
    CLEAN  -> otherwise, one model call carrying OFFER candidates only
              (postprocessing.ai_processor.build_cleanup_payload).
    VERIFY -> verify_output(): revert every name change the harness did
              NOT approve (the veto). It never relocates or backfills a
              FORCE edit after cleanup.

Why a harness and not only a prompt: model outputs are nondeterministic, so
prompt guidance alone cannot bound name changes. ALIGN decides what may
change and VERIFY guarantees nothing else did. Applying FORCE before CLEAN
preserves occurrence identity: authority attached to one raw span cannot
migrate to an identical span elsewhere in the dictation.

A short correct name can resemble an unrelated nearby name closely enough
for an unconstrained cleanup model to respell it. Three independent rules
prevent that class of change:

  1. a candidate is never generated when the SOURCE span is already a
     known token (contact / vocabulary / user exclusion);
  2. a source of five characters or fewer needs phonetic agreement in
     addition to character similarity;
  3. even if a model changes it anyway, VERIFY reverts any unapproved
     change to a proper-noun-shaped token.

The recipient tier uses the To:/Cc: lines of the exact Outlook item the user
was writing when the hotkey went down. The verified To: line can authorize a
model offer for an addressee; unrelated names merely visible in the window
remain ambient evidence.

The custom dictionary is a fourth input. Terms the
user hand-curated in `vocabulary/custom-<user>.json` are ALWAYS-available
substitution targets — they need not appear in the captured window, because
the curation is itself the evidence — and they are the only targets the
FORCE class accepts.  See `_classify` for why.

Everything here is pure: no config reads, no logging side effects, no
network.  Two exceptions, both isolated: `harness_settings()` at the bottom
of the file, and the read-only `data/common_words.txt` lexicon loaded once
at import.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

from rapidfuzz import fuzz
from rapidfuzz import process as _rf_process

try:  # optional, exactly like vocabulary_matcher
    import jellyfish as _jellyfish
    _HAS_PHONETIC = True
except ImportError:  # pragma: no cover - environment without jellyfish
    _jellyfish = None
    _HAS_PHONETIC = False


# --------------------------------------------------------------------------
# Tunables.  The three that are user-configurable live in
# ai_processing.harness (config_schema.yaml); the rest are invariants of the
# safety argument above and are deliberately NOT configurable.
# --------------------------------------------------------------------------
DEFAULT_MAX_CANDIDATES = 6
DEFAULT_SIMILARITY_THRESHOLD = 78
DEFAULT_DETERMINISTIC_THRESHOLD = 90

# ---------------------------------------------------------------------------
# FORCE vs OFFER.
#
# VERIFY must never backfill an OFFER that the model declined. FORCE is the
# only class deterministic code may apply without model concurrence.
#
#   FORCE — evidence strong enough for code to act alone. Applied at its
#           exact source span BEFORE cleanup, on both AI and no-AI paths.
#           Single lowercase
#           token, >= 90, phonetically equal, not a common word, and — since
#           the common-word guard below — a custom-dictionary target.
#   OFFER — evidence worth showing the model, not worth acting on. Appears
#           in the payload contract; if the model applies it, that
#           concurrence stands; if the model declines, the candidate dies.
#           VERIFY never backfills it and the no-AI path never applies it.
#
# Model concurrence is the required second signal for everything below the
# deterministic FORCE bar.
#
# ---------------------------------------------------------------------------
# THE TRUST RULE: ambient screen text is never deterministic authority.
#
# A common lowercase word must never become an ambient proper noun merely
# because a similar capitalized token happens to be visible nearby. A
# hand-maintained denylist cannot establish whether arbitrary source text is
# an ordinary word, so the structural fix is to stop trusting target sources:
#
#   curated (custom dictionary)   -> the user typed it; code may act on it
#   ambient (text on the screen)  -> OFFER at most, at ANY score, forever
#
# Ambient window text is whatever happened to be visible — a notebook cell,
# a file listing, someone else's email. It is evidence worth showing the
# model, never a mandate for code. Belt and braces on top: a FORCE source
# must also be absent from a 17,977-word English+Swedish frequency lexicon
# (data/common_words.txt), so even a curated target cannot claim an ordinary
# word as its misheard source.
#
# ---------------------------------------------------------------------------
# THE RECIPIENT TIER: request-scoped evidence from the active message.
#
# In the synthetic greeting "Thank you so much Mark...", the active message
# recipient is Marq Quill. ALIGN otherwise refuses the pair under the rules above:
# ratio('mark','marq') = 75, below the 78 admission bar and far below the 93
# a CAPITALIZED source needs. Metaphone was identical (MRK == MRK).
#
# The fabricated pairs 'Mark' -> 'Marq' and 'Zevrin' -> 'Zevri' are
# structurally the same signal: two valid spellings, edit distance 1, the
# alternative visible in the captured window. No property of the PAIR
# separates them, so lowering a global threshold is not the fix.
#
# What separates them is WHO the alternative is. Marq Quill was on the To:
# line of the message being written; Mova Zevri was an unrelated name in an
# inbox. A person on the To: line is being addressed BY CONSTRUCTION, so
# their spelling is request-scoped evidence rather than ambient screen text.
# Hence a third provenance class between curated and ambient:
#
#   curated  (custom dictionary) -> FORCE eligible (code may act alone)
#   TO:      (this email's To: line, press-time verified)
#            -> OFFER at RECIPIENT_OFFER_MIN, metaphone identity still
#               MANDATORY, and fenced by source shape:
#                 capitalized source -> vocative slot only
#                 lowercase source   -> must not be an ordinary EN/SV word
#   ambient  (text on the screen) -> strict rules, OFFER at 93/78
#
# Three boundaries make this safe rather than a threshold cut:
#
#  1. OFFER, never FORCE — at ANY score. 'mark' IS an ordinary English word
#     (it is in data/common_words.txt), and the lexicon guard is right to
#     refuse forcing it. The model's concurrence is the second signal.
#  2. To:/Cc: name parts are PROTECTED SOURCES — the Zevrin rule extended.
#     A candidate is never generated FROM a recipient's own name, so
#     "Thank you, Zevrin." with Zevrin Quen on the To: line is not merely
#     refused, it is unreachable.
#  3. Cc: gets the source protection but NOT the relaxed target admission:
#     a Cc: member is copied, not addressed. And the relaxation is
#     single-token only. Two-word spans retain the strict bigram rules because
#     recipient evidence does not make an ordinary phrase a name.
# ---------------------------------------------------------------------------
FORCE = "force"
OFFER = "offer"

MIN_SOURCE_LEN = 4          # never respell a 1-3 character token
MIN_TARGET_LEN = 4          # ...and never respell one INTO a 1-3 char token
PARTICIPANT_MIN_LEN = 3     # direct To/Cc evidence admits short names (Zio)
CAUTION_SOURCE_LEN = 5      # <= this many chars ALSO needs phonetic equality
PHONETIC_FLOOR = 55         # min char-ratio on the phonetic-equality path
BIGRAM_MIN_LEN = 5          # joined length of a two-word source span
BIGRAM_FLOOR = 60           # min char-ratio for a bigram span
MAX_BIGRAM_CANDIDATES = 2   # two-word spans are the noisiest class — cap hard
PHONETIC_NEAR_MAX_SYMBOLS = 1   # metaphone symbols a bigram's match may differ by
CAPITALIZED_OFFER_MIN = 93  # a capitalized source is already name-shaped
RECIPIENT_OFFER_MIN = 70    # To:-recipient targets — the Phase B trust tier
MAX_RECIPIENT_TARGETS = 40  # bound on To: names added to the target pool
MAX_LEN_RATIO = 1.6         # source/target length sanity
MAX_TARGETS = 400           # hard bound on the candidate-target pool
MAX_SOURCE_TOKENS = 400     # hard bound on the scanned dictation (hot path)
VETO_MAX_EDIT_DISTANCE = 2  # a "respell" of a capitalized token (#117 A1)
PAIR_MIN_RATIO = 50         # min similarity to pair tokens inside a diff block


# Words that must never be respelled into a name.  The authority is
# vocabulary_matcher.PROTECTED_WORDS; the harness adds only what that list
# does not cover, chiefly ordinary function words and Swedish demonstratives.
# Common-word membership is a separate safety signal because high character
# and phonetic similarity alone cannot distinguish words from names.
_HARNESS_STOPWORDS = frozenset("""
    a an and as at be by do does done for has had have he his her him i if
    in is it its let me my no not of on one or our out she that the their
    them then there they this to us was we what when which who why will
    with you your yours person people thing things year years day days
    week month name names email call called
    denna dessa detta dess dem deras vilka vilken vilket varje samma andra
    ett en och att som men eller han hon vi ni jag mig min mitt din ditt
    inte alls bra idé ide sa så nog kanske redan bland utan hos
""".split())

try:
    from vocabulary_matcher import PROTECTED_WORDS as _VM_PROTECTED
except Exception:  # pragma: no cover - vocabulary_matcher always importable
    _VM_PROTECTED = frozenset()

# Capitalized words that are not names.  Used by the VERIFY veto so a
# legitimate rewrite of a sentence-initial common word is not reverted.
_NON_NAME_CAPS = frozenset(w.lower() for w in """
    I The A An It He She We They You This That My Your His Her Our Their
    Dear Hi Hello Thanks Thank Best Regards Please Yes No OK Sorry Sure
    Monday Tuesday Wednesday Thursday Friday Saturday Sunday
    January February March April May June July August September October
    November December
    Hej Tack Mvh Med Och Eller Men Jag Vi Du Ni Det Den Kan Ska Har Var Hur
""".split())

# Contractions are never names, so an expansion ("I'm" -> "I am", #4/#77)
# must not look like a respell to the veto. The set is CLOSED and imported
# rather than pattern-matched, because the obvious pattern — "apostrophe
# followed by a one-or-two-letter clitic" — also matches a POSSESSIVE, and
# "Zevrin's" -> "Zevri's" is precisely the corruption this module exists to
# stop. Only tokens that are themselves contractions are exempt.
try:
    from contraction_style import AMBIGUOUS_CONTRACTIONS as _AMBIGUOUS
    from contraction_style import CONTRACTIONS as _CONTRACTIONS
    _CONTRACTION_TOKENS = frozenset(_CONTRACTIONS) | frozenset(_AMBIGUOUS)
except Exception:  # pragma: no cover - contraction_style always importable
    _CONTRACTION_TOKENS = frozenset()


def _is_contraction(token: str) -> bool:
    return str(token or "").casefold().replace("’", "'") \
        in _CONTRACTION_TOKENS


_NUMBER_WORDS = frozenset("""
    zero one two three four five six seven eight nine ten eleven twelve
    thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty
    thirty forty fifty sixty seventy eighty ninety hundred thousand
    noll ett tva tre fyra fem sex sju atta nio tio elva tolv
""".split())

# vocabulary_matcher.COMMON_CAPS is the regression-tested list of capitalized
# words that are NOT proper nouns ("Talks", "Update", "Meeting", ...). Reused
# here — pure data, no I/O — so the veto does not fight ordinary cleanup on a
# sentence-initial common word. Import is tolerant: without it the veto simply
# falls back to the compact list above.
try:
    from vocabulary_matcher import COMMON_CAPS as _VM_COMMON_CAPS
    _COMMON_CAPS_LOWER = frozenset(w.lower() for w in _VM_COMMON_CAPS)
except Exception:  # pragma: no cover - vocabulary_matcher always importable
    _COMMON_CAPS_LOWER = frozenset()

# Letters (incl. accents) with optional internal apostrophes/hyphens.
# Digits are deliberately excluded so "ten a.m." -> "10 a.m." shows up as a
# token DELETION, never as a name substitution.
_WORD_RE = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*", re.UNICODE)
_SENTENCE_END = ".!?:;\n\r"

# The single "is this an ordinary word" authority for ALIGN. A single-token
# source that lands here is never a candidate at all; a two-word span every
# one of whose words lands here is never a candidate either (see the bigram
# rule for why that costs us 'all this' -> 'Althys').
_COMMON_SOURCE_WORDS = frozenset(
    {str(w).lower() for w in _VM_PROTECTED}
    | {str(w).lower() for w in _COMMON_CAPS_LOWER}
    | set(_HARNESS_STOPWORDS)
    | set(_NUMBER_WORDS)
)

# ---------------------------------------------------------------------------
# The FORCE-source lexicon.
#
# data/common_words.txt is the top 10,000 English and top 10,000 Swedish
# words by frequency, merged (17,977 unique). It is NOT used to admit or
# refuse candidates in general — that would silence half the OFFER class,
# which the model is there to judge. It is used at ONE decision point: a
# word that ordinary speech contains may never be respelled into a name by
# code acting alone. Fabricated names and their deliberately misspelled test
# forms are absent from the list.
#
# Read once at import, read-only, ~140 KB, ~4 ms. A missing file degrades to
# the hand list above rather than raising — but ships as a test assertion, so
# it cannot silently go missing.
# ---------------------------------------------------------------------------
_SOURCE_LEXICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "data", "common_words.txt")
_INSTALLED_LEXICON_PATH = os.path.join(sys.prefix, "wiska-data", "common_words.txt")
COMMON_LEXICON_PATH = (_SOURCE_LEXICON_PATH if os.path.isfile(_SOURCE_LEXICON_PATH)
                       else _INSTALLED_LEXICON_PATH)


def _load_common_lexicon(path: str = COMMON_LEXICON_PATH) -> frozenset:
    words: set = set()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                word = line.strip()
                if word and not word.startswith("#"):
                    words.add(word.casefold())
    except Exception:  # pragma: no cover - packaging accident, not a code path
        return frozenset()
    return frozenset(words)


_COMMON_LEXICON = _load_common_lexicon()


def is_common_word(word: str) -> bool:
    """True when `word` is an ordinary English or Swedish word — the guard a
    hand-maintained denylist could never be."""
    key = str(word or "").casefold()
    if not key:
        return False
    return key in _COMMON_LEXICON or key in _COMMON_SOURCE_WORDS


# --------------------------------------------------------------------------
# Small pure helpers
# --------------------------------------------------------------------------
def _tokens(text: str) -> list:
    """[(token, start, end), ...] for every word-shaped span in `text`."""
    return [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text or "")]


def _edit_distance(a: str, b: str) -> int:
    """Levenshtein distance.  Hand-rolled so the module needs nothing beyond
    rapidfuzz.fuzz; the strings here are single tokens (a few characters)."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1,
                               current[j - 1] + 1,
                               previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


@lru_cache(maxsize=4096)
def _metaphone(value: str) -> str:
    if not _HAS_PHONETIC or not value:
        return ""
    try:
        return _jellyfish.metaphone(value)
    except Exception:
        return ""


@lru_cache(maxsize=4096)
def _soundex(value: str) -> str:
    if not _HAS_PHONETIC or not value:
        return ""
    try:
        return _jellyfish.soundex(value)
    except Exception:
        return ""


def metaphone_equal(a: str, b: str) -> bool:
    """Strict phonetic identity.  The bar for a CAPITALIZED source, which is
    already name-shaped: 'Thaverin'/'Taverin' is 0FRN vs TFRN and is refused,
    even at 93% character similarity."""
    ma, mb = _metaphone(a), _metaphone(b)
    return bool(ma and mb and ma == mb)


def phonetic_equal(a: str, b: str) -> bool:
    """Same metaphone OR same soundex.  'zevrenn'/'Zevrin' share a code."""
    if metaphone_equal(a, b):
        return True
    sa, sb = _soundex(a), _soundex(b)
    return bool(sa and sb and sa == sb)


def phonetic_near(a: str, b: str) -> bool:
    """Equality, or metaphone codes that agree on their first symbol and
    differ by at most ONE symbol.  This is the only door two-word source
    spans may use, and the one-symbol bound is what makes it a door rather
    than a hole:

        'all this' AL0S  vs 'Althys' AL0S  -> near, accepted
        'and let'  ANTLT vs 'Adin'  ATN    -> distance 2, refused

    Both pairs score 75% on code similarity and 67-80% on characters, so a
    ratio-based rule cannot separate them; the symbol count can.
    """
    if phonetic_equal(a, b):
        return True
    ma, mb = _metaphone(a), _metaphone(b)
    if not (ma and mb) or ma[0] != mb[0]:
        return False
    return _edit_distance(ma, mb) <= PHONETIC_NEAR_MAX_SYMBOLS


def _singularize(word: str) -> str:
    word = word.lower()
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def is_case_or_plural_transform(original: str, replacement: str) -> bool:
    """#70/#86 precedent: case-only, plural-only and tense-only "corrections"
    mean the dictated word was already a correctly spelled ordinary word."""
    left = (original or "").strip().lower()
    right = (replacement or "").strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    if left + "d" == right or left + "ed" == right \
            or right + "d" == left or right + "ed" == left:
        return True
    return _singularize(left) == _singularize(right)


def normalize_known_tokens(known_tokens) -> set:
    """Casefolded token set.  Multi-word and hyphenated entries are split,
    so passing a display name protects each of its parts — the same
    tokenization rule vocabulary_matcher.tokenize_contact_names uses."""
    out = set()
    for item in known_tokens or []:
        for tok, _s, _e in _tokens(str(item or "")):
            if not tok:
                continue
            out.add(tok.casefold())
            for part in re.split(r"['’\-]+", tok):
                if part:
                    out.add(part.casefold())
    return out


def _depunct(value: str) -> str:
    """Apostrophes and hyphens removed — 'its'/'it's' and 'to do'/'to-do'
    are punctuation normalization, never a name change."""
    return re.sub(r"['’\-]", "", value)


def _genitive_forms(token: str) -> set:
    """Casefolded forms of `token` for TOKEN-IDENTITY tests: depunctuated,
    plus the base with a genitive 's' removed.

    `_tokens` deliberately keeps "Marq's" whole — splitting on the apostrophe
    is what would let "Zevrin's" -> "Zevri's" past the veto as two separate
    edits. The cost is that a bare key membership test sees "marq's" and
    "marqs" as unrelated to "marq", which is exactly how a model writing
    "Marq's report" over "Jalen's report" escaped the target-reuse rule.
    Both the English apostrophe form and the Swedish suffix genitive reduce
    to the same base here, so the identity test asks the question it means.

    Short tokens keep their 's' ("is", "as", "us"): stripping there would
    invent collisions rather than resolve them.
    """
    key = _depunct(str(token or "").casefold())
    forms = {key}
    if len(key) > 2 and key.endswith("s"):
        forms.add(key[:-1])
    return forms


# --------------------------------------------------------------------------
# ALIGN
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Candidate:
    """One approved (dictated span -> context spelling) substitution."""

    source: str          # exactly as dictated (verbatim from the raw text)
    target: str          # exactly as it appears in the captured context
    score: int           # 0-100 character similarity
    via: str             # 'ratio' | 'phonetic' | 'bigram_phonetic' | ...
    span_words: int      # 1 or 2
    position: int        # char offset of the source span in the raw text
    kind: str = OFFER    # FORCE (code may apply it) | OFFER (model decides)

    @property
    def is_force(self) -> bool:
        return self.kind == FORCE

    def pair(self) -> tuple:
        return (self.source, self.target)

    def as_log(self) -> list:
        """JSON-serializable, names only — safe for the corpus sidecar."""
        return [self.source, self.target, int(self.score), self.kind]


def forced(candidates) -> list:
    """The FORCE-class subset — the only candidates code may apply alone."""
    return [c for c in candidates or [] if getattr(c, "kind", OFFER) == FORCE]


def _build_targets(context_entities, known_forms, custom_terms=None) -> list:
    """Verbatim proper-noun-shaped strings the harness may substitute TO.

    Multi-word entities are kept whole AND tokenized, so both "Zevrin Quen"
    and "Lin" are reachable.  Lowercase entries can never be targets (#86:
    a lowercase vocabulary entry is not a name) — which is also why
    lowercase Outlook contact tokens can protect names without ever
    becoming substitution targets. That asymmetry is the structural fix
    for the #116 defect-2 poisoning.

    Custom-dictionary terms are added FIRST, so the MAX_TARGETS cap can
    never crowd out a curated term, and they are exempt from the
    capitalization rule: #86 guards against context extraction picking up a
    lowercase word, and a hand-typed "cGNF" is not that.
    """
    targets: list = []
    seen: set = set()

    def add(raw, require_capital: bool = True):
        if len(targets) >= MAX_TARGETS:
            return
        value = " ".join(str(raw or "").split()).strip(" .,;:!?\"'()[]")
        if not value or len(value) < MIN_TARGET_LEN:
            # Three-character targets create common-word or fragment
            # collisions even when character and phonetic similarity are high.
            return
        if require_capital and not value[:1].isupper():
            return
        key = value.casefold()
        if key in seen:
            return
        seen.add(key)
        targets.append(value)

    for term in custom_terms or []:
        whole = " ".join(str(term or "").split())
        if not whole:
            continue
        add(whole, require_capital=False)
        if " " in whole or "-" in whole:
            for part in re.split(r"[\s/,;\-]+", whole):
                add(part, require_capital=False)
    for entity in context_entities or []:
        whole = " ".join(str(entity or "").split())
        if not whole:
            continue
        add(whole)
        if " " in whole or "-" in whole:
            for part in re.split(r"[\s/,;\-]+", whole):
                add(part)
    for form in known_forms or []:
        add(form)
    return targets


_VOCATIVE_PREFIX_RE = re.compile(
    r"(?:^|[.!?]\s+)(?:dear|hi|hello|hey|hej|thanks|thank\s+you|tack)"
    r"\s*,?\s*$",
    re.IGNORECASE,
)

# The same greeting words, but tolerating the degree modifiers people actually
# say between the thanks and the name. In "Thank you so much Mark ...",
# 'Mark' IS in the vocative slot, yet the strict
# regex above stops at "thank you" and refuses the two intervening words.
# The filler set is CLOSED and tiny on purpose: every word admitted here widens
# the only door through which a capitalized (already name-shaped) token may be
# respelled at the relaxed recipient bar.
_VOCATIVE_GREETING_RE = re.compile(
    r"(?:^|[.!?]\s+)"
    r"(?:dear|hi|hello|hey|hej|thanks|thank\s+you|tack|"
    r"good\s+morning|good\s+afternoon|good\s+evening|god\s+morgon)"
    r"((?:\s+[^\W\d_]+)*)"
    r"\s*,?\s*$",
    re.IGNORECASE,
)
_VOCATIVE_FILLER = frozenset(
    "so very much really again a lot så mycket igen".split())


def in_vocative_slot(raw_text: str, position: int) -> bool:
    """Is the token starting at `position` the addressee of a greeting?

    "Hi Mark", "Thanks Mark", "Thank you so much Mark", "Tack så mycket Mark"
    -> True.  "I told Mark about it" -> False, and that distinction is what
    keeps the recipient tier from rewriting correctly-dictated THIRD-PARTY
    names: a capitalized token mid-sentence is somebody else's name far more
    often than it is a misheard recipient.
    """
    if not raw_text or position <= 0:
        return False                     # nothing can precede the first token
    prefix = raw_text[:position]
    if _VOCATIVE_PREFIX_RE.search(prefix):
        return True
    match = _VOCATIVE_GREETING_RE.search(prefix)
    if not match:
        return False
    # An EMPTY filler group qualifies. Requiring a non-empty one made the four
    # greetings that only `_VOCATIVE_GREETING_RE` carries — "Good morning",
    # "Good afternoon", "Good evening", "God morgon" — dead in their natural
    # form while "Good morning so much Mark" absurdly qualified. The filler set
    # is a WIDENING allowance on top of a matched greeting, never a
    # requirement of one.
    filler = (match.group(1) or "").split()
    return all(word.casefold() in _VOCATIVE_FILLER for word in filler)


_VOWELS = frozenset("aeiouyåäö")


def _participant_targets(participant_entities) -> list[str]:
    """Unique name parts from this email's structured To/Cc fields.

    Three-letter names are too collision-prone as ambient window targets, but
    a direct recipient plus a greeting slot is high-value evidence.
    """
    targets: list[str] = []
    seen: set[str] = set()
    for entity in participant_entities or []:
        value = " ".join(str(entity or "").split()).strip(" .,;:!?\"'()[]")
        if not value:
            continue
        for part in re.split(r"[\s/,;\-]+", value):
            part = part.strip()
            key = part.casefold()
            if (len(part) < PARTICIPANT_MIN_LEN or not part[:1].isupper()
                    or key in seen):
                continue
            seen.add(key)
            targets.append(part)
    return targets


def _recipient_targets(participant_entities) -> list[str]:
    """To:-recipient strings eligible for the relaxed recipient tier.

    Whole display names AND their parts, so both "Marq Quill" and "Marq" are
    reachable.  Unlike `_participant_targets` this applies MIN_TARGET_LEN
    rather than PARTICIPANT_MIN_LEN: a three-letter target is a word fragment,
    and admitting one at RECIPIENT_OFFER_MIN would let 'more' reach 'Moe'.
    Short recipient names such as "Zio" remain reachable through the strict
    `_participant_candidates` tier, which requires edit distance <= 1.
    """
    targets: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = value.strip(" .,;:!?\"'()[]")
        if (len(value) < MIN_TARGET_LEN or not value[:1].isupper()
                or len(targets) >= MAX_RECIPIENT_TARGETS):
            return
        key = value.casefold()
        if key in seen:
            return
        seen.add(key)
        targets.append(value)

    for entity in participant_entities or []:
        whole = " ".join(str(entity or "").split()).strip(" .,;:!?\"'()[]")
        if not whole:
            continue
        add(whole)
        if " " in whole or "-" in whole:
            for part in re.split(r"[\s/,;\-]+", whole):
                if part:
                    add(part)
    return targets


def _vowel_only_near_miss(source_key: str, target_key: str) -> bool:
    """One-character vowel substitution with every consonant preserved."""
    if len(source_key) != len(target_key) \
            or _edit_distance(source_key, target_key) != 1:
        return False
    differences = [(a, b) for a, b in zip(source_key, target_key) if a != b]
    return bool(differences and differences[0][0] in _VOWELS
                and differences[0][1] in _VOWELS)


def _participant_candidates(raw_text: str, participant_entities,
                            known_tokens) -> list[Candidate]:
    """Candidates backed by direct To/Cc evidence for this exact email.

    A unique, capitalized one-character/phonetic miss in a greeting slot is
    FORCE: context prior + sound/spelling + syntax all agree. The same match
    elsewhere is only OFFER because another person may be under discussion.
    Ambiguous ties are refused rather than guessed.
    """
    targets = _participant_targets(participant_entities)
    if not raw_text or not targets:
        return []
    known = normalize_known_tokens(known_tokens)
    target_keys = {target.casefold() for target in targets}
    found: list[Candidate] = []
    for source, start, _end in _tokens(raw_text)[:MAX_SOURCE_TOKENS]:
        source_key = source.casefold()
        if (len(source) < PARTICIPANT_MIN_LEN or source_key in known
                or not source[:1].isupper() or is_common_word(source_key)):
            continue
        # An exact direct-participant spelling is stronger than every fuzzy
        # alternative. With recipients Zio Hall + Zeo Smith, "Thanks Zeo"
        # names Zeo and must never be redirected to Zio.
        if source_key in target_keys:
            continue
        matches = []
        for target in targets:
            target_key = target.casefold()
            if source_key == target_key:
                continue
            distance = _edit_distance(source_key, target_key)
            ratio = int(round(fuzz.ratio(source_key, target_key)))
            vowel_near = _vowel_only_near_miss(source_key, target_key)
            strict_phonetic = (distance <= 1
                               and metaphone_equal(source_key, target_key))
            if not (vowel_near or strict_phonetic):
                continue
            # Prefer the smallest edit, then the closest spelling. A tie at
            # both levels means the participant list is ambiguous: abstain.
            matches.append((distance, -ratio, target))
        if not matches:
            continue
        matches.sort(key=lambda item: (item[0], item[1], item[2].casefold()))
        best = matches[0]
        if (len(matches) > 1 and matches[1][0] == best[0]
                and matches[1][1] == best[1]):
            continue
        _distance, neg_ratio, target = best
        in_vocative = bool(_VOCATIVE_PREFIX_RE.search(raw_text[:start]))
        found.append(Candidate(
            source=source,
            target=target,
            score=-neg_ratio,
            via="participant_vocative" if in_vocative
                 else "participant_phonetic",
            span_words=1,
            position=start,
            kind=FORCE if in_vocative else OFFER,
        ))
    return found


def _finalize_candidates(found: list[Candidate], settings) -> list[Candidate]:
    """Rank/cap candidates while deduplicating overlapping OCCURRENCES.

    Source strings are not identities: the same spelling may be FORCE in a
    greeting and OFFER later in the sentence. Character spans preserve that
    distinction while still preventing a unigram and bigram from claiming the
    same raw occurrence.
    """
    found.sort(key=lambda c: (
        0 if c.is_force else 1,
        0 if c.via.startswith("participant_")
        else (1 if c.via.startswith("recipient_") else 2),
        -c.score, c.position, c.target, c.source))
    accepted: list[Candidate] = []
    used_ranges: list[tuple[int, int]] = []
    bigrams = 0
    for cand in found:
        start = cand.position
        end = start + len(cand.source)
        if any(not (end <= used_start or start >= used_end)
               for used_start, used_end in used_ranges):
            continue
        if cand.span_words >= 2:
            if bigrams >= MAX_BIGRAM_CANDIDATES:
                continue
            bigrams += 1
        used_ranges.append((start, end))
        accepted.append(cand)
        if len(accepted) >= settings.max_candidates:
            break
    return accepted


def _classify(source: str, source_key: str, target_key: str, span_words: int,
              settings: "HarnessSettings", custom_target: bool = False,
              recipient_target: bool = False, recipient_only: bool = False,
              in_vocative: bool = False) -> tuple:
    """(kind, score, via) for one (source, target) pair, or None to refuse.

    The FORCE bar is deliberately narrow: a lowercase single token, at least
    `deterministic_threshold` similar, phonetically equal, not an ordinary
    word of English or Swedish, and pointing at a CURATED target.  Everything
    else that survives is an OFFER — visible to the model, invisible to the
    deterministic layer.

    `recipient_target` marks a To: recipient of THIS email (Phase B). It moves
    the OFFER admission bar to RECIPIENT_OFFER_MIN for single tokens — see THE
    RECIPIENT TIER at the top of this module — and never grants FORCE.
    `recipient_only` additionally says the window did NOT show that name, so a
    refusal there is final rather than a hand-off to the ambient rules.
    `in_vocative` says the source token is the addressee of a greeting, which
    is the only position where a CAPITALIZED source gets the relaxed bar.
    """
    ratio = fuzz.ratio(source_key, target_key)
    score = int(round(ratio))
    force_min = max(90, settings.deterministic_threshold)

    if span_words >= 2:
        # Two-word spans are OFFER-class, always. Common phrases can resemble
        # names even under phonetic checks. What separates an admissible pair
        # is not similarity alone but the target's provenance:
        # a span of common words may only reach a CURATED term (D1), never an
        # ambient one, which is how 'all this' -> 'Althys' comes back without
        # 'let us' -> 'Linus' coming with it.  Enforced where the span is
        # built; here the class stays OFFER whatever the target's provenance.
        if ratio < BIGRAM_FLOOR or not phonetic_near(source_key, target_key):
            return None
        return (OFFER, score, "bigram_custom" if custom_target
                else "bigram_phonetic")

    # EVERY single-token candidate needs metaphone IDENTITY. Character
    # similarity is only a sanity bound, never evidence on its own.
    #
    # Loose character-only matching admits unrelated word/name pairs. Exact
    # metaphone identity supplies the additional signal for a single-token
    # offer; a fabricated alias such as 'zevrinn'/'Zevrin' shares a code.
    if not metaphone_equal(source_key, target_key) or score < PHONETIC_FLOOR:
        return None

    # THE RECIPIENT TIER. A To: member of this exact email is being addressed
    # by construction, so their spelling is request-scoped evidence, not
    # ambient screen text: admission relaxes to RECIPIENT_OFFER_MIN. Metaphone
    # identity above is still mandatory, the class is OFFER at every score
    # ('mark' is an ordinary word and code may never act on it alone), and the
    # relaxation is fenced differently for the two source shapes:
    #
    #   CAPITALIZED source -> VOCATIVE POSITION ONLY (regression).
    #     A capitalized token is already name-shaped, so the dictation is
    #     probably right, and mid-sentence it is usually somebody ELSE. With a
    #     A flat score bar admits capitalized third-party names that happen to
    #     resemble a recipient. The synthetic boundary matrix covers that
    #     collision class. The greeting slot, not the score alone, is what
    #     makes the recipient the likely referent.
    #
    #   LOWERCASE source -> must not be an ordinary word (THE TRUST RULE's
    #     lexicon, now applied to OFFERs in this tier and not only to FORCE).
    #     ASR writing a lowercase token means it heard a WORD. Sweeping the
    #     A frequency-lexicon sweep supplies many common-word collisions even
    #     when character and phonetic thresholds pass. The lexicon guard keeps
    #     the entire class out of the recipient tier.
    #
    # A curated target skips all of this: FORCE eligibility is strictly
    # stronger and must not be lost by also being a recipient.
    if recipient_target and not custom_target:
        if score >= RECIPIENT_OFFER_MIN:
            if not source[:1].isupper():
                if not is_common_word(source_key):
                    return (OFFER, score, "recipient_phonetic")
            elif in_vocative:
                return (OFFER, score, "recipient_vocative")
        if recipient_only:
            # The To: line was the ONLY evidence for this target, and the tier
            # just refused it. There is no ambient rule left to fall back on —
            # falling through here is how the lexicon guard above would be
            # silently defeated.
            return None
        # Otherwise the target is also on screen: continue into the ordinary
        # ambient rules, which decide on their own unchanged terms.

    if source[:1].isupper():
        # A capitalized token is already name-shaped, so the dictation is
        # probably RIGHT. Strongest evidence only, and never FORCE. This is
        # what protects 'Talya' (91 < 93) and 'Thaverin' (93 but 0FRN != TFRN).
        # Near-vacuous by design: correct_proper_nouns owns this class and
        # runs before ALIGN.
        if score < CAPITALIZED_OFFER_MIN:
            return None
        return (OFFER, score, "capitalized_phonetic")

    if len(source_key) <= CAUTION_SOURCE_LEN \
            and score < settings.similarity_threshold:
        # Extra caution: short tokens collide by chance. Belt and braces on
        # the Zevrin trap, which the metaphone rule above already refuses.
        return None

    # THE TRUST RULE. Ambient screen text is evidence for the model, never a
    # mandate for code (the ambient-target boundary); and no curated target may claim
    # an ordinary word of the language as its misheard source.
    if score >= force_min and custom_target and not is_common_word(source_key):
        return (FORCE, score, "phonetic")
    return (OFFER, score, "phonetic")


def generate_candidates(
        raw_text: str, context_entities=None, known_tokens=None,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
        similarity_threshold: int = DEFAULT_SIMILARITY_THRESHOLD,
        deterministic_threshold: int = DEFAULT_DETERMINISTIC_THRESHOLD,
        custom_terms=None, participant_entities=None,
        participant_entities_to=None, participant_entities_cc=None) -> list:
    """ALIGN: propose (dictated span -> context spelling) substitutions.

    Args:
        raw_text: the dictation as transcribed (post-fuzzy, pre-cleanup).
        context_entities: proper nouns / terms extracted from the window
            captured for THIS dictation.  Multi-word entities are used
            whole and tokenized.  AMBIENT: never a FORCE target.
        known_tokens: tokens the harness must treat as already correct —
            Outlook contact tokens, learned/custom vocabulary, and the
            user's `excluded_words`.  A known token is never the SOURCE of
            a candidate.
        max_candidates / similarity_threshold: clamped by HarnessSettings.
        custom_terms (D1): the user's hand-curated dictionary, verbatim.
            ALWAYS-available targets — they do not have to appear in the
            captured window, because curation is the evidence — the only
            targets FORCE accepts, and the only targets a two-word span of
            common words may reach.  Also protected sources.
        participant_entities: structured To/Cc names from this exact email.
            They use a source-aware policy so a short name such as Zio is
            reachable without weakening ambient matching globally.
        participant_entities_to (Phase B): structured To: names of this exact
            email, press-time verified by the caller. THE RECIPIENT TIER at
            the top of this module: relaxed single-token OFFER admission at
            RECIPIENT_OFFER_MIN with mandatory metaphone identity, plus source
            protection.  Never FORCE, never a bigram relaxation.
        participant_entities_cc (Phase B): structured Cc: names. SOURCE
            PROTECTION ONLY — a copied person is not being addressed, so their
            spelling carries no relaxed target admission.

    Returns a deterministic list, best score first.  Pure: no I/O.
    """
    settings = HarnessSettings(
        max_candidates=max_candidates,
        similarity_threshold=similarity_threshold,
        deterministic_threshold=deterministic_threshold).clamped()
    if not raw_text:
        return []
    # THE RECIPIENT TIER, half 2: To:/Cc: name parts are protected sources.
    # The Zevrin rule extended — a candidate is never generated FROM the name of
    # someone on this email's recipient lines, so "Thank you, Zevrin." with
    # Zevrin Quen in To: cannot produce 'Zevrin' -> 'Zevri' by any route.
    recipient_protected = normalize_known_tokens(
        list(participant_entities_to or []) + list(participant_entities_cc or []))
    participant_found = _participant_candidates(
        raw_text, participant_entities,
        normalize_known_tokens(known_tokens) | recipient_protected)
    targets = _build_targets(context_entities, known_tokens, custom_terms)
    # THE RECIPIENT TIER, half 1: To: names are always available as targets,
    # exactly like curated terms, because the To: line IS the evidence. Names
    # the ambient pool already contains keep their position (so the bigram
    # target pool is bit-identical to v1.3.0); only genuinely new ones are
    # appended, and those are single-token-only in the match loop below.
    ambient_keys = {t.casefold() for t in targets}
    recipient_targets = _recipient_targets(participant_entities_to)
    recipient_keys = {t.casefold() for t in recipient_targets}
    recipient_extra = [t for t in recipient_targets
                       if t.casefold() not in ambient_keys]
    targets = targets + recipient_extra
    recipient_extra_keys = {t.casefold() for t in recipient_extra}
    if not targets and not participant_found:
        return []
    if not targets:
        return _finalize_candidates(participant_found, settings)
    custom_keys = set()
    for term in custom_terms or []:
        whole = " ".join(str(term or "").split())
        if not whole:
            continue
        custom_keys.add(whole.casefold())
        for part in re.split(r"[\s/,;\-]+", whole):
            if part:
                custom_keys.add(part.casefold())
    # A curated term is correct by definition: never the SOURCE of a
    # candidate, even when it is too short to be a target.
    known = (normalize_known_tokens(known_tokens) | custom_keys
             | recipient_protected)
    target_keys = [(t, t.casefold()) for t in targets]
    # A word that already IS a context spelling is correct by observation —
    # never a source, and never part of a two-word source span (otherwise
    # "Althys and" phonetically "matches" Althys and would rewrite a correct
    # name plus the following word).
    already_correct = {key for _t, key in target_keys}

    # (source_text, source_key, span_words, position, constituent_keys,
    #  custom_only, in_vocative)
    spans: list = []
    toks = _tokens(raw_text)[:MAX_SOURCE_TOKENS]
    for i, (tok, start, _end) in enumerate(toks):
        key = tok.casefold()
        # HARD EXCLUSION 1 — a known token is correct by definition.
        if key in known or key in already_correct:
            continue
        if len(tok) >= MIN_SOURCE_LEN and key not in _COMMON_SOURCE_WORDS:
            spans.append((tok, key, 1, start, (key,), False,
                          in_vocative_slot(raw_text, start)))
        if i + 1 < len(toks):
            nxt, nxt_start, nxt_end = toks[i + 1]
            gap = raw_text[_end:nxt_start]
            if gap and not gap.isspace():
                continue          # punctuation between the words: not a span
            if not gap:
                continue
            nxt_key = nxt.casefold()
            if nxt_key in known or nxt_key in already_correct:
                continue          # HARD EXCLUSION 1, applied per constituent
            # Every word of a two-word span must be unusual unless the target
            # is curated. One uncommon word beside a function word is the
            # shape of ordinary speech, not of a split name. A split name has
            # two unusual halves: 'Zor Shipping'->'Zorrköping',
            # 'Sol gatan'->'Solgatan'.
            #
            # Curation reopens exactly one door: an otherwise ambiguous phrase
            # may be offered only when the user explicitly supplied the target.
            # Such a span may therefore exist only as an OFFER and only when
            # it points at a curated term (enforced in the match loop below).
            common_span = (key in _COMMON_SOURCE_WORDS
                           or nxt_key in _COMMON_SOURCE_WORDS)
            if common_span and not custom_keys:
                continue
            joined = tok + nxt
            if len(joined) >= BIGRAM_MIN_LEN:
                # Two-word spans never reach the recipient tier, so their
                # vocative flag is unused — kept False to keep the tuple shape
                # uniform rather than special-cased at the consumer.
                spans.append((raw_text[start:nxt_end], joined.casefold(), 2,
                              start, (key, nxt_key), common_span, False))
    if not spans:
        return _finalize_candidates(participant_found, settings)

    # One vectorized rapidfuzz pass instead of a Python loop over
    # spans x targets — the performance rule: the hot path may never
    # stall a paste, however long the dictation or the contact list.
    cutoff = min(PHONETIC_FLOOR, BIGRAM_FLOOR, settings.similarity_threshold)
    matrix = _rf_process.cdist([s[1] for s in spans],
                               [k for _t, k in target_keys],
                               scorer=fuzz.ratio, score_cutoff=cutoff)

    found: list = list(participant_found)
    for si, (source, source_key, span_words, position, parts,
             custom_only, in_vocative) in enumerate(spans):
        best = None
        for ti in matrix[si].nonzero()[0]:
            target, target_key = target_keys[ti]
            custom_target = target_key in custom_keys
            recipient_target = target_key in recipient_keys
            recipient_only = target_key in recipient_extra_keys
            if custom_only and not custom_target:
                # A span of ordinary words may only reach a curated term.
                continue
            if span_words >= 2 and recipient_only:
                # The recipient tier is single-token only. A To: name that the
                # window did not also show is a NEW target, and letting a
                # two-word span reach it would change the bigram class the
                # boundary tests reject. Recipient names the window did show keep
                # their ordinary ambient bigram behaviour.
                continue
            if source_key == target_key:
                continue                       # already correct
            if is_case_or_plural_transform(source_key, target_key):
                continue                       # #86: not a name typo
            l1, l2 = len(source_key), len(target_key)
            if max(l1, l2) > min(l1, l2) * MAX_LEN_RATIO:
                continue
            if span_words >= 2 and any(
                    fuzz.ratio(part, target_key) >= settings.similarity_threshold
                    or is_case_or_plural_transform(part, target_key)
                    for part in parts):
                # #79 precedent: if one word of the span already matches the
                # target on its own, the "merge" is really a drop-the-other-word
                # edit ("the science" -> "Sciences"), not a split-name recovery.
                continue
            verdict = _classify(source, source_key, target_key, span_words,
                                settings, custom_target=custom_target,
                                recipient_target=recipient_target,
                                recipient_only=recipient_only,
                                in_vocative=in_vocative)
            if verdict is None:
                continue
            kind, score, via = verdict
            # FORCE outranks a higher-scoring OFFER: a curated target the
            # deterministic layer may act on is worth more than an ambient
            # one it may only show the model.
            if best is None:
                best = (target, score, via, kind)
            else:
                rank, best_rank = (0 if kind == FORCE else 1), \
                    (0 if best[3] == FORCE else 1)
                if rank < best_rank or (rank == best_rank
                                        and (score, target) > (best[1], best[0])):
                    best = (target, score, via, kind)
        if best is not None:
            target, score, via, kind = best
            found.append(Candidate(source=source, target=target, score=score,
                                   via=via, span_words=span_words,
                                   position=position, kind=kind))

    return _finalize_candidates(found, settings)


# --------------------------------------------------------------------------
# Deterministic application (before CLEAN on every path)
# --------------------------------------------------------------------------
def _replacement_for(matched: str, target: str) -> str:
    """Target verbatim, except that a source occurrence which was
    capitalized (sentence start, or the model capitalized it) keeps an
    upper-case initial even if the target somehow does not have one."""
    if matched[:1].isupper() and target[:1].islower():
        return target[:1].upper() + target[1:]
    return target


def apply_candidates(text: str, candidates, min_score: int = 0,
                     force_only: bool = False) -> tuple:
    """Replace each candidate's exact ALIGN-time source span with its target.

    Returns (text, applied) where applied is [[source, target, score, kind], ...].
    Edits are selected against the unmodified input and applied right-to-left,
    so a shorter earlier replacement cannot shift a later candidate. No
    nearest-occurrence search is allowed: if the original span no longer
    matches exactly, uncertainty costs reach. Callers acting without model
    judgement must pass force_only=True.
    """
    if not text or not candidates:
        return text, []
    planned: list[tuple[int, int, str, int, list]] = []
    occupied: list[tuple[int, int]] = []
    for order, cand in enumerate(candidates):
        if cand.score < min_score:
            continue
        if force_only and not cand.is_force:
            continue
        start = cand.position
        end = start + len(cand.source)
        if start < 0 or end > len(text):
            continue
        observed = text[start:end]
        if observed.casefold() != cand.source.casefold():
            continue
        if (start > 0 and (text[start - 1].isalnum()
                           or text[start - 1] == "_")):
            continue
        if (end < len(text) and (text[end].isalnum() or text[end] == "_")):
            continue
        if any(not (end <= used_start or start >= used_end)
               for used_start, used_end in occupied):
            continue
        replacement = _replacement_for(observed, cand.target)
        planned.append((start, end, replacement, order, cand.as_log()))
        occupied.append((start, end))

    for start, end, replacement, _order, _entry in sorted(
            planned, key=lambda item: item[0], reverse=True):
        text = text[:start] + replacement + text[end:]
    applied = [entry for _start, _end, _replacement, _order, entry in sorted(
        planned, key=lambda item: item[3])]
    return text, applied


# --------------------------------------------------------------------------
# VERIFY
# --------------------------------------------------------------------------
def _sentence_initial(text: str, start: int) -> bool:
    idx = start - 1
    while idx >= 0 and text[idx].isspace():
        idx -= 1
    if idx < 0:
        return True
    return text[idx] in _SENTENCE_END


def _pair_block(raw_block: list, new_block: list) -> list:
    """Pair raw tokens with their replacements inside one diff block.

    Equal-length blocks pair positionally; otherwise each raw token takes
    its most similar unused counterpart.  Deterministic in both cases.
    """
    if len(raw_block) == len(new_block):
        return list(zip(raw_block, new_block))
    pairs: list = []
    used: set = set()
    for r in raw_block:
        best_idx, best_score = -1, PAIR_MIN_RATIO - 1
        for idx, c in enumerate(new_block):
            if idx in used:
                continue
            score = fuzz.ratio(r[0].casefold(), c[0].casefold())
            if score > best_score:
                best_idx, best_score = idx, score
        if best_idx >= 0:
            used.add(best_idx)
            pairs.append((r, new_block[best_idx]))
    return pairs


def _is_protected_name(raw_token: str, raw_start: int, raw_text: str,
                       cleaned_token: str, known: set) -> bool:
    """Is this raw token proper-noun-like enough that only the harness may
    change it?

    Known tokens always are.  Otherwise the token must be capitalized and
    must not be an ordinary capitalized word (COMMON_CAPS, pronouns,
    weekdays, numbers, function words).  Sentence-initial capitals are
    grammar rather than evidence, so there the bar is higher: a name-length
    token that the model ALSO rendered as a capitalized word.  That last
    clause protects the sentence-initial case, where "Zevrin wrote me back"
    put the name at the start of a sentence.
    """
    key = raw_token.casefold()
    if _is_contraction(raw_token):
        # "I'm" -> "I am" is a style decision (#4/#77), not a respell. It has
        # to be checked before `known` because a capitalized contraction is
        # otherwise indistinguishable from a mid-sentence proper noun, and
        # the veto would put the apostrophe back ("I'm am sure").
        return False
    if key in known:
        return True                     # contact / vocabulary / context token
    if key in _NON_NAME_CAPS or key in _COMMON_SOURCE_WORDS:
        return False
    if not raw_token[:1].isupper():
        return False
    if _sentence_initial(raw_text, raw_start):
        return (len(raw_token) >= MIN_SOURCE_LEN
                and cleaned_token[:1].isupper())
    return True                         # capitalized mid-sentence == proper-noun-like


def verify_output(raw_text: str, cleaned_text: str, candidates=None,
                  known_tokens=None) -> tuple:
    """VERIFY: veto unapproved name respellings after cleanup.

    (i)   revert every name-token change the harness did not approve;
    (ii)  recognize exact OFFER substitutions the model applied;
    (iii) never relocate or backfill a substitution after cleanup;
    (iv)  leave everything else — fillers, punctuation, casing, number
          formatting — exactly as the model produced it.

    Returns (final_text, report) with
    report = {'reverted': [[from, to], ...],
              'backfilled': [],  # retained for sidecar compatibility
              'approved_applied': [[source, target, score], ...]}.
    Names and counts only: no window content ever enters the report.
    """
    report = {"reverted": [], "backfilled": [], "approved_applied": []}
    # Defense in depth: runtime callers pass refreshed OFFER candidates only.
    # If a caller accidentally leaks an ALIGN-time FORCE candidate here, it
    # must not become post-cleanup authorization by another route.
    candidates = [cand for cand in (candidates or [])
                  if not getattr(cand, "is_force", False)]
    if not cleaned_text or not cleaned_text.strip():
        return cleaned_text, report

    known = normalize_known_tokens(known_tokens)
    for cand in candidates:               # approved targets are legitimate
        known |= {t.casefold() for t, _s, _e in _tokens(cand.target)}
    approved_replacements: dict[tuple[int, str, str], int] = {}
    # TARGET REUSE (regression, widened in a later regression). An approved target is
    # licensed for ONE raw occurrence. Writing it over a DIFFERENT token is not
    # a respell of that token, it is the substitution escaping its span — and
    # the existing "a rewrite, not a respell" escape below lets it through
    # whenever the two names are far apart. With To: Marq Quill and
    # "...Mark, and I told Jalen about it.", a model that writes 'Marq' in
    # BOTH slots destroys Jalen silently: edit_distance('jalen','marq') = 4 >
    # VETO_MAX_EDIT_DISTANCE.
    #
    # Compare normalized token bases rather than raw possessive or genitive
    # shapes; otherwise a suffix can hide an unapproved name replacement.
    # Membership is therefore tested on `_genitive_forms`, not on raw keys.
    approved_target_keys: set[str] = set()
    approved_source_keys: set[str] = set()
    for order, cand in enumerate(candidates):
        target_keys = {t.casefold() for t, _s, _e in _tokens(cand.target)}
        for target_key in target_keys:
            approved_target_keys |= _genitive_forms(target_key)
        for token, rel_start, _rel_end in _tokens(cand.source):
            approved_source_keys |= _genitive_forms(token)
            for target_key in target_keys:
                approved_replacements.setdefault(
                    (cand.position + rel_start, token.casefold(), target_key),
                    order)

    text = cleaned_text
    approved_orders: set[int] = set()
    if raw_text:
        raw_toks = _tokens(raw_text)
        new_toks = _tokens(text)
        matcher = SequenceMatcher(
            a=[t[0].casefold() for t in raw_toks],
            b=[t[0].casefold() for t in new_toks],
            autojunk=False)
        edits: list = []                  # (start, end, replacement, from, to)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "replace":
                continue                  # inserts/deletes are not respells
            raw_block = raw_toks[i1:i2]
            new_block = new_toks[j1:j2]
            pairs = _pair_block(raw_block, new_block)
            # TARGET REUSE, UNPAIRED-SPAN level. `_pair_block` only pairs tokens
            # that are at least PAIR_MIN_RATIO similar, so when the model
            # replaces a name with a PHRASE containing the approved target —
            # 'Jalen' -> "Marq's team", where 'jalen' scores 18 against "marq's"
            # and 22 against 'team' — nothing pairs and the token-level rule
            # below never runs on it.
            #
            # Adjacent diff blocks can contain both an approved pair and
            # another use of the target. A raw token consumed by its own
            # pairing has spent its licence; only the unpaired remainder may
            # license the remainder.
            #
            # The repair is likewise span-level, not block-level: restoring the
            # whole block would undo the legitimate 'Mark' -> 'Marq' edit
            # sitting beside the victim. Only the unpaired raw span comes back,
            # over the unpaired cleaned span. Both runs must be contiguous, so
            # the restore can never reach across a paired token and clobber an
            # approved edit; a non-contiguous shape is left to the token rules
            # rather than guessed at.
            paired_new_starts = {c[1] for _r, c in pairs}
            paired_raw_starts = {r[1] for r, _c in pairs}
            unpaired_raw_idx = [k for k, r in enumerate(raw_block)
                                if r[1] not in paired_raw_starts]
            unpaired_new_idx = [k for k, c in enumerate(new_block)
                                if c[1] not in paired_new_starts]

            def _contiguous(indexes: list) -> bool:
                return bool(indexes) and (indexes[-1] - indexes[0]
                                          == len(indexes) - 1)

            stray = [new_block[k] for k in unpaired_new_idx
                     if _genitive_forms(new_block[k][0].casefold())
                     & approved_target_keys]
            unpaired_forms: set = set()
            for k in unpaired_raw_idx:
                unpaired_forms |= _genitive_forms(raw_block[k][0].casefold())
            licensed = bool(unpaired_forms & (approved_target_keys
                                              | approved_source_keys))
            if (stray and not licensed
                    and _contiguous(unpaired_raw_idx)
                    and _contiguous(unpaired_new_idx)):
                b_start = new_block[unpaired_new_idx[0]][1]
                b_end = new_block[unpaired_new_idx[-1]][2]
                restored_span = raw_text[raw_block[unpaired_raw_idx[0]][1]:
                                         raw_block[unpaired_raw_idx[-1]][2]]
                edits.append((b_start, b_end, restored_span,
                              cleaned_text[b_start:b_end], restored_span))
            # Deliberately NOT `continue`: the paired tokens in this block still
            # need the token rules below — that is where an approved
            # substitution is RECOGNISED (approved_applied) and where every
            # other respell is vetted. The two edit spans are disjoint by the
            # contiguity guard above.
            for (r_tok, r_start, _r_end), (c_tok, c_start, c_end) in pairs:
                r_key, c_key = r_tok.casefold(), c_tok.casefold()
                if r_key == c_key:
                    continue
                approved_order = approved_replacements.get(
                    (r_start, r_key, c_key))
                if approved_order is not None:
                    approved_orders.add(approved_order)
                    continue              # this exact occurrence/target is approved
                if is_case_or_plural_transform(r_key, c_key):
                    continue              # #86 class: not a name change
                if _depunct(r_key) == _depunct(c_key):
                    continue              # "its" -> "it's": punctuation, not a name
                raw_forms = _genitive_forms(r_key)
                target_reuse = (
                    bool(_genitive_forms(c_key) & approved_target_keys)
                    and not (raw_forms & approved_target_keys)
                    and not (raw_forms & approved_source_keys))
                if not target_reuse:
                    # The two escapes below are for ordinary cleanup and for
                    # genuine rewrites. Neither may excuse target reuse: the
                    # approved target landing on an unrelated token is exactly
                    # the corruption shape, whatever the token looked like.
                    if not _is_protected_name(r_tok, r_start, raw_text,
                                              c_tok, known):
                        continue          # ordinary word: cleanup's business
                    if r_key not in known and \
                            _edit_distance(r_key, c_key) > VETO_MAX_EDIT_DISTANCE:
                        continue          # a rewrite, not a respell (#117 A1)
                restored = r_tok
                if (c_tok[:1].isupper() and restored[:1].islower()
                        and (not target_reuse
                             or _sentence_initial(cleaned_text, c_start))):
                    # The upcase exists because cleanup may move a name to a
                    # sentence start. Under target reuse the capital came from
                    # the NAME the model wrote, not from grammar, so restoring
                    # "there" must not yield "There" mid-sentence.
                    restored = restored[:1].upper() + restored[1:]
                edits.append((c_start, c_end, restored, c_tok, restored))
        for start, end, restored, was, now in sorted(edits, reverse=True):
            text = text[:start] + restored + text[end:]
        for _s, _e, _r, was, now in sorted(edits):
            report["reverted"].append([was, now])

    report["approved_applied"].extend(
        candidates[order].as_log() for order in sorted(approved_orders))
    return text, report


# --------------------------------------------------------------------------
# Settings (the only impure corner of this module)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class HarnessSettings:
    max_candidates: int = DEFAULT_MAX_CANDIDATES
    similarity_threshold: int = DEFAULT_SIMILARITY_THRESHOLD
    deterministic_threshold: int = DEFAULT_DETERMINISTIC_THRESHOLD

    def clamped(self) -> "HarnessSettings":
        def _int(value, fallback):
            try:
                return int(value)
            except (TypeError, ValueError):
                return fallback

        max_c = min(20, max(1, _int(self.max_candidates, DEFAULT_MAX_CANDIDATES)))
        sim = min(100, max(60, _int(self.similarity_threshold,
                                    DEFAULT_SIMILARITY_THRESHOLD)))
        det = min(100, max(70, _int(self.deterministic_threshold,
                                    DEFAULT_DETERMINISTIC_THRESHOLD)))
        det = max(det, sim)   # the deterministic path is never the looser one
        return HarnessSettings(max_candidates=max_c, similarity_threshold=sim,
                               deterministic_threshold=det)


def harness_settings() -> HarnessSettings:
    """Read ai_processing.harness from config, always clamped, never raises."""
    try:
        from utils import ConfigManager
        block = ConfigManager.get_config_value('ai_processing', 'harness') or {}
    except Exception:
        block = {}
    if not isinstance(block, dict):
        block = {}
    return HarnessSettings(
        max_candidates=block.get('max_candidates', DEFAULT_MAX_CANDIDATES),
        similarity_threshold=block.get('similarity_threshold',
                                       DEFAULT_SIMILARITY_THRESHOLD),
        deterministic_threshold=block.get('deterministic_threshold',
                                          DEFAULT_DETERMINISTIC_THRESHOLD),
    ).clamped()
