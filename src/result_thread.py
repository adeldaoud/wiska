import re
import time
import traceback
import logging
import queue
import numpy as np
import webrtcvad
from PyQt5.QtCore import QThread, QMutex, pyqtSignal

from formatting.processor import FormattingProcessor
from utils import ConfigManager

logger = logging.getLogger("wiska")


def smart_edit_available() -> bool:
    """#75: Smart Edit is live on providers with a per-call instruction path.

    Local Gemma takes a per-call system prompt. claude_cli stays paused — its
    system prompt is fixed at subprocess spawn and cannot be overridden per
    call.
    """
    try:
        ai = ConfigManager.get_config_section('ai_processing') or {}
        return bool(ai.get('enabled')) and ai.get('provider') == 'local'
    except Exception:
        return False


# Integrity-check thresholds. Tuned for 16 kHz mono int16 WAV (~32 KB/sec)
# and sidecar JSONs that are typically 2-6 KB.
_MIN_AUDIO_BYTES    = 1024     # <1 KB means the WAV header barely exists
_MIN_SIDECAR_BYTES  = 200      # <200 bytes means JSON body is almost certainly empty


def _collect_capture_integrity_issues(audio_path, process_name, email_meta) -> list[str]:
    """Pure helper — returns a list of issue tags for a post-dictation check.

    Separated from the QThread method so it can be unit-tested without
    PyQt / COM / Outlook. The QThread wrapper handles side effects
    (logging, signal emit, monitor reattach).

    Checks in order:
      1. audio_not_written    — no WAV at audio_path
      2. audio_tiny           — WAV under _MIN_AUDIO_BYTES (broken header?)
      3. sidecar_not_written  — no JSON next to the WAV (corpus logger failed)
      4. sidecar_tiny         — JSON under _MIN_SIDECAR_BYTES (truncated write?)
      5. outlook_context_empty — dictation was in Outlook but no subject/sender

    Each tag is human-readable CSV-safe. Empty list = everything OK.
    """
    import os
    issues: list[str] = []

    # 1-2. Audio WAV on disk
    if not audio_path or not os.path.exists(audio_path):
        issues.append("audio_not_written")
    else:
        audio_size = os.path.getsize(audio_path)
        if audio_size < _MIN_AUDIO_BYTES:
            issues.append(f"audio_tiny ({audio_size} bytes)")

        # 3-4. Sidecar JSON — derive path from WAV path (same stem, .json ext)
        # We only check when the WAV exists, because if the WAV failed to
        # write, save_dictation aborted before touching the sidecar.
        try:
            sidecar_path = os.path.splitext(audio_path)[0] + ".json"
            if not os.path.exists(sidecar_path):
                issues.append("sidecar_not_written")
            else:
                sidecar_size = os.path.getsize(sidecar_path)
                if sidecar_size < _MIN_SIDECAR_BYTES:
                    issues.append(f"sidecar_tiny ({sidecar_size} bytes)")
        except Exception:
            # If path manipulation itself fails, don't mask the other issues.
            pass

    # 5. Outlook context
    is_outlook = (process_name or '').upper() == 'OUTLOOK.EXE'
    if is_outlook:
        em = email_meta or {}
        got_subject = bool(em.get('subject'))
        got_sender  = bool(em.get('sender_name'))
        if not (got_subject or got_sender):
            issues.append("outlook_context_empty")

    return issues


# Rounds 5-7 QA progressively killed every string-pattern approach to
# refusal detection (token sets, phrase lists, first-person grammar):
# rephrasings — passives ("cannot be emailed"), hedges ("I don't think
# I can"), or a DIFFERENT refusal than one the raw happened to contain —
# always evade enumeration. The categorical invariant that survives:
# LEGITIMATE CLEANUP NEVER ADDS NEGATION. It removes fillers, punctuates,
# converts numbers, and fixes names; it has no license to introduce
# not/cannot/refuse/sorry that the speaker did not say. So the screen
# counts negation/refusal markers PER TOKEN: any marker occurring more
# often in the output than in the raw dictation is an added negation and
# rejects. Contractions normalize first ("can't" -> "cant"), so a raw
# "cant" echoed as "can't" stays balanced, while a raw "i cant attend"
# never licenses an output "I refuse" (different marker, count 1 > 0).
# Markers are counted by equivalence class, not spelling:
# the negated-auxiliary family is a closed grammatical class recognized
# mechanically ("mustnt"/"havent" need no enumeration), and everything
# in it canonicalizes to one "not" key — so legitimate spelling
# exchanges inside the class ("cannot" -> "can't", "do not" -> "don't")
# stay balanced, while crossing INTO a class the raw never used
# (refuse-, sorry-, or any negation at all) still rejects.
_CTX_NEGAUX_RE = re.compile(
    r"^(?:ca|can|could|should|would|must|might|may|sha|shall|wo|will|"
    r"do|does|did|is|was|were|are|ai|has|have|had|need|ought|dare)nt$")
_CTX_NEG_WORDS = frozenset(
    "not cannot never unable aldrig inte icke ej".split())
_CTX_REFUSE_WORDS = frozenset(
    "refuse refuses refused refusing decline declines declined".split())
_CTX_SORRY_WORDS = frozenset(
    "sorry apologize apologise apologies tyvärr beklagar".split())
# Privative lexemes — negation encoded in the word itself ("I lack the
# ability to..."). A cleanup has no license to introduce
# these either; a user who says them has them in the raw.
_CTX_PRIVATIVE_WORDS = frozenset(
    "lack lacks lacking incapable impossible unavailable forbidden "
    "prohibited prevented barred powerless "
    "saknar omöjligt förbjudet oförmögen".split())

# Refusal shapes that carry no marker token: assistant self-reference
# and capability-scope phrases.
_CTX_ASSISTANT_SPEAK_RE = re.compile(
    r"\bas\s+an\s+ai\b"
    r"|\b(?:beyond|outside)\s+(?:my|our)\s+\w*"
    r"(?:abilit|capabilit|scope|power|remit)")


def _normalize_for_refusal_check(s: str) -> str:
    s = s.casefold().replace("’", "").replace("'", "")
    return " ".join(re.findall(r"\w+", s))


def _neg_class(token: str) -> str | None:
    if token in _CTX_NEG_WORDS or _CTX_NEGAUX_RE.match(token):
        return "not"
    if token in _CTX_REFUSE_WORDS:
        return "refuse"
    if token in _CTX_SORRY_WORDS:
        return "sorry"
    if token in _CTX_PRIVATIVE_WORDS:
        return "privative"
    return None


def _added_negation(norm_raw: str, norm_out: str,
                    exclude: set | None = None) -> bool:
    """exclude: context-NAME tokens — a name is a label, not an assertion
    ("Mission Impossible" must not count as refusal language; regression
    QA false positive). Excluded from marker counting on both sides."""
    from collections import Counter
    exclude = exclude or set()
    raw_counts = Counter(c for c in (
        _neg_class(t) for t in norm_raw.split() if t not in exclude) if c)
    out_counts = Counter(c for c in (
        _neg_class(t) for t in norm_out.split() if t not in exclude) if c)
    if any(out_counts[c] > raw_counts[c] for c in out_counts):
        return True
    return bool(_CTX_ASSISTANT_SPEAK_RE.search(norm_out)
                and not _CTX_ASSISTANT_SPEAK_RE.search(norm_raw))


def _validate_cleanup(raw_text: str, cleanup_text: str,
                      expected_lang: str | None,
                      proper_nouns: list[str] | None,
                      max_length_growth_ratio: float = 1.30,
                      t_cleanup_ms: float | None = None,
                      context_names: list | None = None,
                      ) -> tuple[str, bool, str]:
    """Validate Gemma's cleanup output before accepting it.

    Returns (text_to_use, accepted, reason).

    - text_to_use is cleanup_text if accepted, raw_text otherwise.
    - accepted is True if cleanup is safe to use.
    - reason is a short tag for logging/sidecar (e.g. "accepted",
      "rejected_language_flip", "rejected_length_explosion", etc.)

    The point of this wrapper is to prevent the historical Gemma-translates-
    Swedish-to-English bug from ever silently corrupting a transcription again.
    Better to ship the raw text than a "polished" version in the wrong language.
    """
    if not cleanup_text or not cleanup_text.strip():
        return raw_text, False, "rejected_empty_output"

    raw_clean = (raw_text or "").strip()
    cleanup_clean = cleanup_text.strip()

    # KEEP shortcut (#75): when the system prompt's "If already clean, output
    # exactly: KEEP" branch fires, the model returns the literal token "KEEP"
    # instead of echoing the full input back. Substitute the raw text and
    # report success — we got the (no-op) cleanup decision in 1 token instead
    # of N. Saves 200-1500 ms of generation per clean dictation.
    if cleanup_clean == "KEEP":
        return raw_text, True, "accepted_keep_shortcut"

    # Silent-failure detection (#66): if the AI processor caught an exception
    # internally (claude CLI not found, local model unloaded, session crashed)
    # it returns the input text unchanged. The other validator checks can't
    # catch this because identical-to-input passes all of them. The tell is
    # timing. A sub-50ms byte-identical response indicates that the request
    # likely did not traverse a cleanup model and should fail closed.
    if (t_cleanup_ms is not None
            and t_cleanup_ms < 50
            and cleanup_clean == raw_clean
            and raw_clean):
        return raw_text, False, "rejected_silent_failure_suspected"

    # Length sanity — cleanup should NOT grow text materially. Tightening
    # (filler removal) is fine; padding/expansion is suspicious.
    # Allow a small absolute slack (10 chars) for short inputs where adding
    # a period or capitalizing a word naturally extends length.
    growth = len(cleanup_clean) - len(raw_clean)
    if (raw_clean
            and growth > 10
            and len(cleanup_clean) > len(raw_clean) * max_length_growth_ratio):
        return raw_text, False, "rejected_length_explosion"

    # Language fidelity — the regression test that would have caught the
    # original Swedish-to-English bug
    if expected_lang and len(cleanup_clean.split()) >= 3:
        try:
            from langdetect import detect, DetectorFactory
            DetectorFactory.seed = 0
            detected = detect(cleanup_clean)
            if detected != expected_lang:
                return raw_text, False, "rejected_language_flip"
        except Exception:
            # langdetect not available or unsure — don't block on detector failure
            pass

    # Content-drift detection: if the cleanup output shares almost no content
    # tokens with the input, the model probably refused, hallucinated, or
    # went off-topic. Real cleanup keeps every word; we only need ~30% token
    # overlap for any legitimate filler-removal pass to clear the bar.
    # A cleanup model may respond to dictations phrased as instructions
    # ('Can you...', 'I want us to...') with a
    # role-refusal ("Not a dictation cleaning task. I clean speech-to-text
    # only.") that passed every other validator check. \w is Unicode-aware,
    # so Swedish (å/ä/ö) and Arabic tokens are handled the same as English.
    raw_tokens = {t for t in re.findall(r"\w+", raw_clean.casefold()) if len(t) >= 2}
    cleanup_tokens = {t for t in re.findall(r"\w+", cleanup_clean.casefold()) if len(t) >= 2}
    # #100: context-name corrections legitimately REPLACE raw tokens
    # ("sana" -> "sanna"), which would eat into the overlap ratio on
    # name-heavy dictations. Neutralization is EARNED, not assumed
    # Only context tokens actually present in the output
    # neutralize their fuzzy-near raw counterparts. A refusal that uses
    # no context names therefore faces the full, un-shrunk raw set.
    ctx_tokens = set()
    if context_names:
        for name in context_names:
            ctx_tokens.update(t for t in re.findall(r"\w+", str(name).casefold())
                              if len(t) >= 2)
    ctx_in_output = ctx_tokens & cleanup_tokens
    if ctx_in_output:
        from rapidfuzz import fuzz as _fuzz
        raw_tokens_for_drift = {
            t for t in raw_tokens
            if not any(_fuzz.ratio(t, c, score_cutoff=82) for c in ctx_in_output)
        }
    else:
        raw_tokens_for_drift = raw_tokens
    if ctx_in_output:
        # A name-bearing refusal ("I can't email Sanna Belfor the draft.")
        # can echo enough content to clear the
        # overlap bar. Refusals are first-person PHRASES ("i cant",
        # "cannot comply") that legitimate cleanup never introduces —
        # reject when such a phrase appears in the output but NOT in the
        # raw dictation, at any residual size. Apostrophe-normalized so
        # won't/can't/curly-quote variants all match, and so cleanup
        # legitimately ADDING an apostrophe ("cant" -> "can't") never
        # trips the screen on its own.
        norm_out = _normalize_for_refusal_check(cleanup_clean)
        norm_raw = _normalize_for_refusal_check(raw_clean)
        if _added_negation(norm_raw, norm_out, exclude=ctx_tokens):
            return raw_text, False, "rejected_context_screened_addition"
    if len(raw_tokens_for_drift) >= 4:
        overlap_ratio = len(raw_tokens_for_drift & (cleanup_tokens - ctx_in_output)) \
            / len(raw_tokens_for_drift)
        if overlap_ratio < 0.30:
            return raw_text, False, "rejected_content_drift"
    elif ctx_in_output:
        # Below the drift floor the screen is stricter: no added content
        # word at all except digit conversions.
        added = {t for t in cleanup_tokens - ctx_tokens - raw_tokens
                 if not t.isdigit()}
        if added:
            return raw_text, False, "rejected_context_screened_addition"

    # Proper-noun preservation — anything that was in the input AND was a
    # known context proper noun should still be in the output (case-insensitive
    # substring match)
    if proper_nouns:
        raw_lower = raw_clean.casefold()
        cleanup_lower = cleanup_clean.casefold()
        for pn in proper_nouns:
            pn_lower = pn.casefold()
            if pn_lower in raw_lower and pn_lower not in cleanup_lower:
                return raw_text, False, "rejected_lost_proper_noun"

    return cleanup_text, True, "accepted"


_CTX_LAST_TIMED_OUT = False  # #80: sticky until a detection completes again


_CLEANUP_HEALTH = {"success_seen": False, "fail_streak": 0, "warned": False}


def _cleanup_health_event(reason: str, accepted: bool) -> str | None:
    """Session-scoped health events for the cleanup pipeline (#96).

    The #66 detector catches silent provider failures internally; this makes
    the health USER-VISIBLE so an enabled-but-broken cleanup can never hide:
    - 'verified' on the FIRST accepted cleanup of the session (positive proof
      the model actually ran, shown once);
    - 'failing' when two consecutive suspected silent failures accumulate
      (warned once per session, no balloon spam);
    - None otherwise.
    """
    st = _CLEANUP_HEALTH
    if accepted:
        st["fail_streak"] = 0
        if not st["success_seen"]:
            st["success_seen"] = True
            return "verified"
        return None
    if reason == "rejected_silent_failure_suspected":
        st["fail_streak"] += 1
        if st["fail_streak"] >= 2 and not st["warned"]:
            st["warned"] = True
            return "failing"
    return None


def _resolve_context_future(future, timeout: float = 2.0):
    """Resolve the background context-detection future (#80).

    Returns a ContextResult or None. By the time this runs the recording has
    already ended, so the bounded wait is off the keystroke path entirely;
    if Outlook COM is still blocked past the timeout we proceed contextless
    rather than stall the paste.

    After one timeout, later resolves only adopt ALREADY-completed futures
    (zero wait) until a detection succeeds again — a persistently busy
    Outlook must not keep adding per-paste latency.
    """
    global _CTX_LAST_TIMED_OUT
    if future is None:
        return None
    effective = 0.0 if (_CTX_LAST_TIMED_OUT and not future.done()) else timeout
    try:
        result, _vocab_future = future.result(timeout=effective)
        _CTX_LAST_TIMED_OUT = False
        return result
    except TimeoutError:
        _CTX_LAST_TIMED_OUT = True
        logger.info("context not adopted (timeout) — proceeding without context")
        return None
    except Exception as e:
        logger.info("context not adopted (%s) — proceeding without context",
                    type(e).__name__)
        return None


def _context_for_corpus(context_result, proper_nouns) -> tuple[str, list]:
    """Keep new #104 capture data ephemeral (#104 / #88).

    The corpus historically persisted focused/Outlook context text. Expanding
    capture to a whole Chrome/Slack/Word window must not silently expand that
    privacy surface. Structured Outlook recipients likewise feed cleanup only,
    not the corpus noun list. Cleanup still receives the full in-memory text and
    names; the disk payload remains compatible with the pre-#104 capture path.
    """
    if context_result is None:
        return "", []
    source = getattr(context_result, 'capture_source', '') or ''
    # #88 safety regression: contexts/ is documented as EMAIL-BODY
    # snapshots — so only pure Outlook COM captures may persist. focused
    # control text, window walks, and outlook_com+<fallback> hybrids are
    # runtime-only, exactly like #104's window text.
    if source != 'outlook_com':
        return "", []
    text = getattr(context_result, 'nearby_text', '') or ''
    corpus_nouns = getattr(context_result, 'corpus_proper_nouns', None)
    if corpus_nouns is None:
        corpus_nouns = proper_nouns
    return text, list(corpus_nouns or [])


# ---------------------------------------------------------------------------
# Name harness plumbing (#117)
#
# REQUEST SCOPING. A synthetic terminal request with no extracted proper nouns
# must not inherit "Mova Zevri" from a previous message. The legacy
# relevant_context_names() path appended a module-level `_CONTACT_NAMES` roster
# to its candidate pool, so any dictation
# whose words fuzzy-match a contact-name part summons that contact — the
# spoken "Zevrin" matches the contact part "Zevri" at 89%, in every window,
# in any window. The harness closes that channel structurally: the cleanup payload
# is now built ONLY from candidates computed for this dictation out of this
# dictation's captured entities, and the contact roster is demoted to
# lowercase PROTECTION tokens, which can never become substitution targets.
# ---------------------------------------------------------------------------
def _custom_dictionary_terms() -> list:
    """The user's hand-curated terms (#117 D1). Empty when none is loaded."""
    try:
        import custom_dictionary as cd
        return cd.terms()
    except Exception as e:
        logger.debug("custom dictionary unavailable (non-fatal): %s", e)
        return []


def _harness_known_tokens() -> set:
    """Tokens the harness must treat as already correct (never a source).

    Outlook contact tokens + learned protected words + custom-dictionary
    terms + the user's `excluded_words`. All casefolded, which is exactly
    why they can protect a name without ever becoming a substitution target
    (name_harness._build_targets requires a capitalized verbatim form; the
    curated terms reach ALIGN as targets through their own channel, with
    their verbatim spelling intact).
    """
    tokens: set = set()
    try:
        import vocabulary_matcher as vm
        tokens |= {str(t).casefold() for t in vm._CONTACT_TOKENS}
        tokens |= {str(t).casefold() for t in vm._LEARNED_PROTECTED}
        tokens |= {str(t).casefold() for t in vm._load_user_excluded_words()}
    except Exception as e:
        logger.debug("harness known tokens unavailable (non-fatal): %s", e)
    try:
        import custom_dictionary as cd
        tokens |= {str(t).casefold() for t in cd.keys()}
    except Exception as e:
        logger.debug("custom dictionary tokens unavailable (non-fatal): %s", e)
    return tokens


def _harness_candidates(text: str, context_entities=None, settings=None,
                        participant_entities=None,
                        participant_entities_to=None,
                        participant_entities_cc=None) -> list:
    """ALIGN for ONE dictation. Values only — no module or instance state."""
    if not text:
        return []
    try:
        from name_harness import generate_candidates, harness_settings
        cfg = settings or harness_settings()
        return generate_candidates(
            text,
            context_entities=list(context_entities or []),
            known_tokens=_harness_known_tokens(),
            max_candidates=cfg.max_candidates,
            similarity_threshold=cfg.similarity_threshold,
            deterministic_threshold=cfg.deterministic_threshold,
            custom_terms=_custom_dictionary_terms(),
            participant_entities=list(participant_entities or []),
            participant_entities_to=list(participant_entities_to or []),
            participant_entities_cc=list(participant_entities_cc or []),
        )
    except Exception as e:
        logger.debug("name harness ALIGN failed (non-fatal): %s", e)
        return []


def _harness_preclean(text: str, context_entities=None, settings=None,
                      participant_entities=None,
                      participant_entities_to=None,
                      participant_entities_cc=None,
                      deterministic_enabled: bool = True) -> tuple:
    """ALIGN once, apply FORCE at exact spans, otherwise expose OFFERs.

    Cleanup never receives FORCE authority. If FORCE applies, the caller
    bypasses cleanup and no candidate continues downstream. If it does not,
    the original positions remain valid and only OFFER candidates continue.
    Any FORCE candidate that could not be applied is dropped rather than
    relocated later.
    """
    aligned = _harness_candidates(
        text, context_entities, settings,
        participant_entities=participant_entities,
        participant_entities_to=participant_entities_to,
        participant_entities_cc=participant_entities_cc)
    applied: list = []
    if deterministic_enabled and aligned:
        try:
            from name_harness import apply_candidates
            text, applied = apply_candidates(
                text, aligned, min_score=0, force_only=True)
        except Exception as e:
            logger.debug("name harness FORCE failed (non-fatal): %s", e)
    if applied:
        return text, aligned, applied, []
    offers = [candidate for candidate in aligned
              if not candidate.is_force]
    return text, aligned, applied, offers


def _clean_name_list(values) -> list[str]:
    """Preserve input order while dropping empty/duplicate entries.

    Order matters: `name_harness._recipient_targets` caps how many recipient
    names enter the target pool, and the To: line's own order is the closest
    thing to a priority the capture gives us.
    """
    out: list[str] = []
    seen = set()
    for value in values or []:
        name = str(value or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _will_call_cleanup(ai_config: dict, text: str, skip: bool,
                       deterministic_name_fixes=None) -> bool:
    """Whether this dictation may enter the stochastic cleanup layer.

    A pre-cleanup FORCE edit carries exact-occurrence authority. No output
    validator can prove that a rewrite did not delete that occurrence and
    insert the same spelling elsewhere. The same is true of explicit custom
    aliases applied by the earlier vocabulary stage. Dictations containing
    deterministic name fixes therefore bypass cleanup completely.
    """
    return (bool(ai_config.get('enabled')) and bool(text) and not skip
            and not bool(deterministic_name_fixes))


def _correct_context_names(text: str, context_entities=None) -> tuple[str, list]:
    """Run the deterministic vocabulary stage for every non-empty dictation.

    The user's explicit custom aliases are global and always available; they
    must not silently depend on whether this particular window happened to
    yield an ambient proper noun.
    """
    if not text:
        return text, []
    try:
        from vocabulary_matcher import correct_proper_nouns
        return correct_proper_nouns(text, list(context_entities or []))
    except Exception as e:
        logger.debug("context vocabulary correction failed (non-fatal): %s", e)
        return text, []


def _harness_verify(raw_text: str, cleaned_text: str, candidates,
                    context_entities=None) -> tuple:
    """VERIFY for ONE dictation. Never raises — on any failure the model's
    output passes through unchanged, exactly as before the harness."""
    try:
        from name_harness import normalize_known_tokens, verify_output
        protected = _harness_known_tokens() | normalize_known_tokens(context_entities)
        return verify_output(raw_text, cleaned_text, candidates, protected)
    except Exception as e:
        logger.debug("name harness VERIFY failed (non-fatal): %s", e)
        return cleaned_text, {"reverted": [], "backfilled": [],
                              "approved_applied": []}


class ResultThread(QThread):
    """Record -> transcribe -> optionally AI-process -> paste.

    Uses an always-on AudioCapture (passed in) so the microphone is already
    open when the hotkey fires. The pre-roll ring buffer captures speech
    from before the key was pressed — no more lost first words.
    """

    statusSignal = pyqtSignal(str)
    resultSignal = pyqtSignal(str)
    partialResultSignal = pyqtSignal(str)
    audioQualitySignal = pyqtSignal(str, float)  # (quality_label, rms_dbfs) — for tray notification
    captureIssueSignal = pyqtSignal(str)          # (issue_tags_csv) — tray balloon on capture problems
    cleanupHealthSignal = pyqtSignal(str, str)    # (#96: 'verified'|'failing', detail) — cleanup proof balloons

    def __init__(self, transcription_backend=None, audio_capture=None, mode=None,
                 edit_mode=False, selected_text='', context_vocabulary='',
                 context_proper_nouns=None, context_result=None,
                 context_future=None, mode_resolver=None):
        super().__init__()
        self.backend = transcription_backend
        self.audio = audio_capture
        self.mode = mode
        self.edit_mode = edit_mode
        self.selected_text = selected_text
        self.context_vocabulary = context_vocabulary
        self.context_proper_nouns = context_proper_nouns or []
        self.context_result = context_result  # ContextResult from context_agent — for corpus logging
        self.context_future = context_future  # #80: background context detection, adopted post-recording
        self.mode_resolver = mode_resolver    # #80: name -> Mode, for late auto-switch
        self.is_running = True
        self.sample_rate = None
        self.mutex = QMutex()

    def stop_recording(self):
        """Signal the recording loop to stop (called from key-up hook)."""
        if self.audio:
            self.audio.stop_recording()

    def stop(self):
        self.mutex.lock()
        self.is_running = False
        self.mutex.unlock()
        if self.audio and self.audio.is_recording:
            self.audio.stop_recording()
        self.statusSignal.emit('idle')
        self.wait()

    def _build_initial_prompt(self) -> str | None:
        parts = []
        cfg_prompt = ConfigManager.get_config_value('model_options', 'common', 'initial_prompt')
        if cfg_prompt:
            parts.append(cfg_prompt)
        vocab = ConfigManager.get_config_value('model_options', 'common', 'vocabulary')
        if vocab:
            parts.append(vocab)
        if self.mode and self.mode.vocabulary:
            parts.append(self.mode.vocabulary)
        if self.context_vocabulary:
            parts.append(self.context_vocabulary)
        return '. '.join(parts) if parts else None

    def _get_language(self) -> str:
        """Determine dictation language. Priority:
        1. Mode override (if mode explicitly sets a language)
        2. Context-detected language (#13 — from email/document text)
        3. Config primary language (fallback)
        """
        if self.mode and self.mode.language:
            return self.mode.language
        # #13 — use the language detected from the email/document context
        ctx = getattr(self, 'context_result', None)
        if ctx and ctx.suggested_language:
            logger.info("Using context-detected language: %s", ctx.suggested_language)
            return ctx.suggested_language
        return ConfigManager.get_config_value('language_options', 'primary') or 'en'

    # Default cleanup prompt — kept terse so Haiku spends less time on prefill
    # and is less likely to "think" beyond the narrow task. The strict-mode
    # checks (#47, #74) live in _validate_cleanup, not in the prompt itself,
    # so we can keep the instructions minimal here.
    _DEFAULT_CLEANUP_PROMPT = (
        "Clean speech-to-text. Output only the cleaned text — no preamble, "
        "no commentary. Fix punctuation and capitalization. Remove fillers "
        "(um, uh, like, you know). Keep every word, same language. "
        "If already clean, return unchanged."
    )

    @staticmethod
    def _should_skip_cleanup(text: str, mode_name: str = "dictation") -> bool:
        """Return True if the text is likely clean enough to skip the LLM call.

        Controlled by config ai_processing.always_clean (default: false).
        When true, every non-empty dictation runs through the LLM — best
        for machines where AI processing is fast (~1-2s).

        When false (or unset), uses mode-aware heuristic:
        - Email mode: never skip (quality matters for human readers)
        - Other modes: skip short (<40) and well-formed medium (40-200) text
        """
        text = text.strip()
        if not text:
            return True
        # Config override: always_clean = true → never skip
        try:
            from utils import ConfigManager
            always_clean = ConfigManager.get_config_value('ai_processing', 'always_clean')
            if always_clean:
                return False
        except Exception:
            pass
        # Email mode: always clean — quality matters for human readers
        if mode_name == "email":
            return False
        if len(text) < 40:
            return True
        if len(text) > 200:
            return False  # long text always benefits from cleanup
        # Medium text (40-200): skip if well-formed (no fillers + proper punctuation)
        fillers = {'um', 'uh', 'eh', 'like', 'you know', 'i mean',
                   'typ', 'liksom', 'alltsa', 'ba', 'assa'}
        text_lower = text.lower()
        if any(f' {f} ' in f' {text_lower} ' for f in fillers):
            return False  # has fillers — run cleanup
        ends_well = text.rstrip().endswith(('.', '?', '!', ':', ','))
        if ends_well:
            return True  # well-punctuated, no fillers — skip
        return False  # no punctuation — might need cleanup

    def _contraction_policy(self, text: str, mode_name: str) -> str:
        """Resolve ai_processing.contraction_style for THIS dictation (#4/#77).

        Returns 'expand' or 'as_spoken'. Any failure resolves to 'as_spoken':
        the setting may add words to the output, so an unreadable config must
        never be the reason it does.
        """
        try:
            from contraction_style import AS_SPOKEN, resolve_policy
            ctx = getattr(self, 'context_result', None)
            return resolve_policy(
                ConfigManager.get_config_value('ai_processing',
                                               'contraction_style'),
                mode=mode_name,
                detected_style=getattr(ctx, 'style', 'neutral') if ctx else 'neutral',
                is_english=self._is_english(text))
        except Exception as e:
            logger.debug("contraction style resolution failed (non-fatal): %s", e)
            return "as_spoken"

    def _get_ai_prompt(self) -> str:
        if self.mode and self.mode.ai_prompt:
            return self.mode.ai_prompt
        return (ConfigManager.get_config_value('ai_processing', 'system_prompt')
                or self._DEFAULT_CLEANUP_PROMPT)

    def run(self):
        try:
            if not self.is_running:
                return

            # Event-driven pre-warm: fire a non-blocking ping to the cleanup
            # provider while audio is being recorded. By the time the user
            # releases the hotkey and we want to send cleanup, the session
            # is warm. Replaces the old 180s periodic keep-warm timer.
            self._prewarm_cleanup_provider()

            self.statusSignal.emit('recording')
            ConfigManager.console_print('Recording...')

            self.sample_rate = self.audio.sample_rate
            audio_data = self._record_audio()

            if not self.is_running:
                return
            if audio_data is None:
                self.statusSignal.emit('idle')
                return

            duration = len(audio_data) / self.sample_rate
            logger.info('Recording: %.2fs (%d samples)', duration, len(audio_data))

            # #80: adopt the background context detection now — recording is
            # over, so waiting here never delays a keystroke. Includes the
            # mode auto-switch that used to happen on the hotkey path (the
            # tray checkmark is deliberately not flipped; cosmetic only).
            if self.context_future is not None:
                ctx = _resolve_context_future(self.context_future)
                self.context_future = None
                if ctx is not None:
                    self.context_result = ctx
                    self.context_proper_nouns = ctx.proper_nouns or []
                    self.context_vocabulary = ctx.vocabulary_boost or ''
                    if self.mode_resolver and ctx.mode and not self.edit_mode:
                        detected = self.mode_resolver(ctx.mode)
                        if detected:
                            self.mode = detected

            # Save debug audio if enabled
            debug_audio = ConfigManager.get_config_value('logging_options', 'save_audio')
            if debug_audio:
                self._save_debug_audio(audio_data)

            self.statusSignal.emit('transcribing')
            start_time = time.time()

            language = self._get_language()
            initial_prompt = self._build_initial_prompt()

            t_transcribe_start = time.perf_counter()
            result = self.backend.transcribe(
                audio_data, language=language, beam_size=1,
                initial_prompt=initial_prompt,
            )
            t_transcribe_ms = (time.perf_counter() - t_transcribe_start) * 1000
            text = result.text.strip() if result.text else ""
            parakeet_raw_text = text  # preserve for corpus
            text = self._format(text)

            whisper_time = time.time() - start_time
            safe_text = text.encode('ascii', errors='replace').decode('ascii')
            logger.info('Parakeet raw (%0.2fs, %d chars)', whisper_time, len(text))
            logger.debug('Parakeet raw text: %s', safe_text[:300])

            # Fuzzy proper noun correction from context (<1ms)
            fuzzy_before = text
            fuzzy_corrections_log = []
            t_fuzzy_start = time.perf_counter()
            if text:
                text, fuzzy_corrections_log = _correct_context_names(
                    text, self.context_proper_nouns)
            t_fuzzy_ms = (time.perf_counter() - t_fuzzy_start) * 1000
            fuzzy_corrected_text = text  # preserve for corpus
            self._last_fuzzy_corrections = fuzzy_corrections_log  # for sidecar

            # Smart Edit mode: the transcribed text is an INSTRUCTION, not content.
            # #75: live on local; still paused on claude_cli (spawn-time system prompt cannot be
            # overridden per call). When unavailable, no-op so we never paste
            # the spoken instruction over the user's selection.
            #
            # Defense-in-depth for the #75 safety regression (main.py aborts first):
            # edit_mode with an EMPTY selection must never fall through to
            # the dictation branch — that would paste the instruction.
            if self.edit_mode and not self.selected_text:
                ConfigManager.console_print(
                    'Smart Edit: no text captured — nothing pasted.'
                )
                self.statusSignal.emit('idle')
                self.resultSignal.emit('')
                return
            if self.edit_mode and self.selected_text and not smart_edit_available():
                ConfigManager.console_print(
                    'Smart Edit needs Smart Cleanup enabled with the local '
                    'provider. Selection left unchanged.'
                )
                self.statusSignal.emit('idle')
                self.resultSignal.emit('')
                return
            if self.edit_mode and self.selected_text:
                self.statusSignal.emit('processing')
                ConfigManager.console_print(
                    f'Smart Edit: instruction={len(text)} chars, '
                    f'selected={len(self.selected_text)} chars')
                text = self._smart_edit(self.selected_text, text)
            else:
                ai_config = ConfigManager.get_config_section('ai_processing') or {}
                mode_name = self.mode.name if self.mode and hasattr(self.mode, 'name') else "dictation"
                skip = self._should_skip_cleanup(text, mode_name) if text else True
                if skip and text:
                    logger.info("Smart Cleanup skipped (mode=%s, %d chars)",
                                mode_name, len(text))

                # ---- Contraction style (#4/#77) ----------------------
                # Resolved once, from THIS dictation's text (language gate),
                # mode (code mode is never touched) and the context agent's
                # style verdict. Rides the payload for the model AND runs
                # deterministically at the end of this branch, so the no-AI
                # path and a timed-out call get the same output shape.
                contraction_policy = (self._contraction_policy(text, mode_name)
                                      if text else 'as_spoken')

                # ---- ALIGN (#117) ------------------------------------
                # Computed here, from THIS dictation's text and THIS
                # dictation's captured entities, and carried onward as a
                # plain value. See the module header for why that is the
                # fix for the #116 cross-window name carryover.
                from name_harness import harness_settings
                harness_cfg = harness_settings()
                ctx = getattr(self, 'context_result', None)
                participants = (getattr(ctx, 'email_recipient_names', None)
                                if ctx is not None else None)
                participant_tos = (getattr(ctx, 'email_recipient_names_to', None)
                                   if ctx is not None else None)
                participant_ccs = (getattr(ctx, 'email_recipient_names_cc', None)
                                   if ctx is not None else None)
                # Phase B (#117): the role split. context_agent populates both
                # lists ONLY when the press-time Outlook Inspector was still
                # verified, so reaching here already means recipient-tier
                # authority. To: earns the relaxed ALIGN admission; Cc: earns
                # source protection only.
                participant_tos = _clean_name_list(participant_tos)
                participant_ccs = _clean_name_list(participant_ccs)
                verify_names = (list(self.context_proper_nouns or [])
                                + list(participants or [])
                                + participant_tos + participant_ccs)
                deterministic_enabled = ConfigManager.get_config_value(
                    'formatting_options', 'context_name_fixes')
                deterministic_enabled = deterministic_enabled is None \
                    or bool(deterministic_enabled)
                text, aligned_candidates, harness_applied, \
                    harness_candidates = _harness_preclean(
                        text, self.context_proper_nouns, harness_cfg,
                        participant_entities=participants,
                        participant_entities_to=participant_tos,
                        participant_entities_cc=participant_ccs,
                        deterministic_enabled=deterministic_enabled)
                self._last_harness_candidates = [c.as_log()
                                                 for c in aligned_candidates]
                if aligned_candidates:
                    logger.info("Name harness (#117): %d candidate(s)",
                                len(aligned_candidates))
                    logger.debug(
                        "Name harness candidate detail: %s",
                        "; ".join(f"'{c.source}' -> '{c.target}' "
                                  f"({c.score}, {c.via}, {c.kind})"
                                  for c in aligned_candidates)[:240])
                for source, target, score, _kind in harness_applied:
                    logger.debug(
                        "Context name pre-cleanup fix: '%s' -> '%s' (%d%%)",
                        source, target, score)
                if harness_applied:
                    logger.info("Context name pre-cleanup: %d fix(es)",
                                len(harness_applied))
                if harness_applied:
                    self._last_fuzzy_corrections = (
                        list(getattr(self, '_last_fuzzy_corrections', []))
                        + [entry[:3] for entry in harness_applied])
                    fuzzy_corrected_text = text
                applied_targets = [entry[1] for entry in harness_applied]
                validator_names = verify_names + applied_targets
                self._last_harness_report = {
                    "reverted": [], "backfilled": [],
                    "approved_applied": []}

                deterministic_name_fixes = (
                    list(fuzzy_corrections_log) + list(harness_applied))
                will_call_model = _will_call_cleanup(
                    ai_config, text, skip, deterministic_name_fixes)
                if (deterministic_name_fixes and ai_config.get('enabled')
                        and not skip):
                    logger.info(
                        "Smart Cleanup bypassed: deterministic name fix "
                        "must remain occurrence-scoped")

                if will_call_model:
                    self.statusSignal.emit('processing')
                    is_en = self._is_english(text)
                    lang = 'English' if is_en else 'Swedish'
                    expected_lang_code = 'en' if is_en else 'sv'
                    logger.info('Lang=%s | Before cleanup: %d chars', lang, len(text))

                    # Build context-aware prompt with language lock + vocabulary + style
                    extra = f"\n\nIMPORTANT: This text is in {lang}. Your output MUST be in {lang}."
                    # #74: vocabulary is disabled here to avoid prompt bloat.
                    # Fuzzy already runs proper-noun correction before this point.
                    # if self.context_vocabulary:
                    #     extra += f"\nCorrect spellings from context: {self.context_vocabulary}. Fix any misspellings of these names/terms."
                    # #13 — style hint from context detection
                    ctx = getattr(self, 'context_result', None)
                    ctx_style = ctx.style if ctx else 'neutral'
                    if ctx_style == 'formal':
                        extra += "\nTone: keep the language formal and professional."
                    elif ctx_style == 'casual':
                        extra += "\nTone: keep the language casual and conversational."
                    override_prompt = (self._get_ai_prompt() or '') + extra

                    # #117 (supersedes the #100 "Context: <names>" header):
                    # the only names on the wire are refreshed OFFER targets.
                    # FORCE edits are already present in `text`; their targets
                    # join the validator's protection set but are never sent
                    # as model instructions.
                    context_names = []
                    try:
                        from postprocessing.ai_processor import sanitize_context_names
                        # The payload is built independently from OFFER-only
                        # `harness_candidates`; this superset is for validator
                        # neutralization and also protects pre-applied targets.
                        context_names = sanitize_context_names(
                            [c.target for c in harness_candidates]
                            + applied_targets)
                    except Exception as e:
                        logger.debug("cleanup context names failed (non-fatal): %s", e)

                    raw_before_cleanup = text
                    t_cleanup_start = time.perf_counter()
                    cleanup_attempt = self._ai_process(
                        text, ai_config, prompt_override=override_prompt,
                        candidates=harness_candidates,
                        contraction_style=contraction_policy)
                    self._last_cleanup_ms = (time.perf_counter() - t_cleanup_start) * 1000

                    # Safety wrapper — discard if cleanup would corrupt the transcription
                    text, accepted, reason = _validate_cleanup(
                        raw_text=raw_before_cleanup,
                        cleanup_text=cleanup_attempt,
                        expected_lang=expected_lang_code,
                        proper_nouns=validator_names,
                        t_cleanup_ms=self._last_cleanup_ms,
                        context_names=context_names,
                    )
                    self._last_cleanup_outcome = reason
                    self._last_cleanup_attempt = cleanup_attempt if accepted else None
                    # #96: user-visible cleanup health (tray balloon via main)
                    health = _cleanup_health_event(reason, accepted)
                    if health:
                        provider_name = ai_config.get('provider', 'local')
                        self.cleanupHealthSignal.emit(
                            health,
                            f"{provider_name}, {self._last_cleanup_ms:.0f} ms")
                    if not accepted:
                        logger.warning('Smart Cleanup discarded (%s) — falling back to raw',
                                       reason)
                        logger.debug(
                            'Discarded cleanup candidate: %r',
                            cleanup_attempt[:120].encode(
                                'ascii', errors='replace').decode('ascii'))
                    else:
                        safe_out = text.encode('ascii', errors='replace').decode('ascii')
                        logger.info('Smart Cleanup accepted (%d chars)', len(text))
                        logger.debug('Smart Cleanup accepted text: %s', safe_out[:80])

                    # ---- VERIFY (#117) -------------------------------
                    # The deterministic layer gets the LAST word on model
                    # respellings. FORCE already ran on stable raw spans;
                    # VERIFY may veto or recognize an OFFER, but never
                    # backfills or relocates any substitution.
                    text, harness_report = _harness_verify(
                        raw_before_cleanup, text, harness_candidates,
                        verify_names)
                    self._last_harness_report = harness_report
                    if harness_report.get('reverted'):
                        logger.warning("Name harness veto — reverted %d change(s)",
                                       len(harness_report['reverted']))
                        logger.debug(
                            "Name harness veto detail: %s",
                            "; ".join(f"'{was}' -> '{now}'"
                                      for was, now in harness_report['reverted'])[:200])

                # ---- Contraction expansion (#4/#77) ------------------
                # LAST, after VERIFY, for two reasons: the veto compares the
                # raw dictation against the model's output, so an expansion
                # applied here can never look like a name change to it; and
                # whatever the model did or failed to do — declined, timed
                # out, was rejected by the validator — the deterministic
                # sweep still lands. Idempotent: re-running it on already
                # expanded text is a no-op.
                if text and contraction_policy == 'expand':
                    try:
                        from contraction_style import expand_contractions
                        text, expanded = expand_contractions(text)
                        if expanded:
                            logger.info("Contractions expanded (%d)", len(expanded))
                            logger.debug(
                                "Contraction expansion detail: %s",
                                "; ".join(f"{a} -> {b}" for a, b in expanded)[:160])
                    except Exception as e:
                        logger.debug("contraction expansion failed (non-fatal): %s", e)

            if not self.is_running:
                return

            elapsed = time.time() - start_time
            safe_final = text.encode('ascii', errors='replace').decode('ascii')
            ai_cfg = ConfigManager.get_config_section('ai_processing') or {}
            provider_label = ai_cfg.get('provider', 'local')
            logger.info('After cleanup [%s] (%0.2fs, %d chars)',
                        provider_label, elapsed, len(text))
            logger.debug('After cleanup text: %s', safe_final[:300])

            # Ensure trailing space survives regardless of which stage ran —
            # fuzzy matcher's split/join and Gemma's .strip() both drop trailing
            # whitespace. User wants consistent "space ready for next dictation".
            # NOT in edit mode (#75 QA): the result replaces a selection
            # verbatim — appending a space would mutate it, including on the
            # failure path that must return the selection unchanged.
            if (text and not self.edit_mode
                    and ConfigManager.get_config_value('post_processing', 'add_trailing_space')):
                if not text.endswith(' '):
                    text = text + ' '

            if text:
                self.partialResultSignal.emit(text)

            self.statusSignal.emit('idle')
            self.resultSignal.emit(text)

            # Audio-quality warning — surface to tray if the recording was unusually
            # quiet. Helps the user notice mic problems while they can still fix them.
            try:
                import math
                a = audio_data.astype('float64')
                if abs(a).max() > 1.0:
                    a = a / 32768.0
                rms = float((a ** 2).mean() ** 0.5)
                rms_dbfs = 20 * math.log10(rms) if rms > 0 else -120.0
                from corpus_logger import classify_audio_quality
                quality = classify_audio_quality(rms_dbfs)
                if quality in ('quiet', 'very_quiet'):
                    self.audioQualitySignal.emit(quality, rms_dbfs)
                    logger.warning('Audio quality: %s (RMS %.1f dBFS) — mic may be too quiet',
                                   quality, rms_dbfs)
            except Exception as e:
                logger.debug('audio quality check failed (non-fatal): %s', e)

            # Corpus logging — strictly additive, never breaks dictation.
            # #88 safety regression: in Smart Edit mode `text` is the
            # TRANSFORMED SELECTION — someone else's/document text, not the
            # user's dictation. The corpus keeps the spoken instruction
            # (parakeet_raw/fuzzy_corrected, the actual dictation) but never
            # the edited selection content.
            self._save_to_corpus(
                audio_data=audio_data,
                duration_s=duration,
                parakeet_raw=parakeet_raw_text,
                fuzzy_corrected=fuzzy_corrected_text,
                pipeline_final="" if self.edit_mode else text,
                t_transcribe_ms=t_transcribe_ms,
                t_fuzzy_ms=t_fuzzy_ms,
                t_end_to_end_ms=(time.time() - start_time) * 1000,
                language=language,
            )

        except Exception as e:
            traceback.print_exc()
            self.statusSignal.emit('error')
            self.resultSignal.emit('')

    def _record_audio(self) -> np.ndarray | None:
        recording_options = ConfigManager.get_config_section('recording_options')
        recording_mode = recording_options.get('recording_mode') or 'hold_to_record'
        min_duration_ms = recording_options.get('min_duration') or 100
        frame_size = self.audio.frame_size

        if recording_mode == 'hold_to_record':
            while self.is_running and self.audio.is_recording:
                time.sleep(0.03)
        else:
            silence_duration_ms = recording_options.get('silence_duration') or 500
            silence_frames = int(silence_duration_ms / (frame_size / self.sample_rate * 1000))
            vad = webrtcvad.Vad(2)
            speech_detected = False
            silent_frame_count = 0

            while self.is_running and self.audio.is_recording:
                try:
                    frame_data = self.audio.frame_queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                if len(frame_data) != frame_size:
                    continue
                frame = frame_data.astype(np.int16)
                if vad.is_speech(frame.tobytes(), self.sample_rate):
                    silent_frame_count = 0
                    if not speech_detected:
                        ConfigManager.console_print("Speech detected.")
                        speech_detected = True
                else:
                    silent_frame_count += 1
                if speech_detected and silent_frame_count > silence_frames:
                    self.audio.stop_recording()
                    break

        audio_data = self.audio.get_last_recording()
        if audio_data is None or len(audio_data) == 0:
            logger.warning('No audio captured (empty recording)')
            return None

        duration = len(audio_data) / self.sample_rate

        if (duration * 1000) < min_duration_ms:
            logger.warning('Discarded — too short: %.2fs', duration)
            return None
        return audio_data

    def _format(self, text: str) -> str:
        formatting_enabled = ConfigManager.get_config_value('formatting_options', 'enabled')
        if formatting_enabled is None or formatting_enabled:
            voice_commands = ConfigManager.get_config_value(
                'formatting_options', 'voice_commands')
            remove_fillers = ConfigManager.get_config_value(
                'formatting_options', 'remove_fillers')
            auto_capitalize = ConfigManager.get_config_value(
                'formatting_options', 'auto_capitalize')
            formatter = FormattingProcessor(
                voice_commands=(True if voice_commands is None
                                else voice_commands),
                remove_fillers=(True if remove_fillers is None
                                else remove_fillers),
                auto_capitalize=(True if auto_capitalize is None
                                 else auto_capitalize),
            )
            text = formatter.process(text)

        post = ConfigManager.get_config_section('post_processing') or {}
        text = text.strip()
        if post.get('remove_trailing_period') and text.endswith('.'):
            text = text[:-1]
        if post.get('add_trailing_space'):
            text += ' '
        if post.get('remove_capitalization'):
            text = text.lower()
        return text

    def _save_debug_audio(self, audio_data):
        """Save recording as WAV for debugging (compare audio vs transcription)."""
        try:
            import wave, os, datetime
            debug_dir = os.path.join(os.path.dirname(__file__), '..', 'logs', 'audio')
            os.makedirs(debug_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            path = os.path.join(debug_dir, f'recording_{ts}.wav')
            with wave.open(path, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(audio_data.tobytes())
            logger.info('Debug audio saved')
            logger.debug('Debug audio path: %s', path)
        except Exception as e:
            logger.error('Failed to save debug audio: %s', e)

    @staticmethod
    def _is_english(text: str) -> bool:
        """Quick heuristic: detect if text is likely English vs Swedish/Arabic."""
        swedish_chars = set('åäöÅÄÖ')
        if any(c in swedish_chars for c in text):
            return False
        arabic_range = any('\u0600' <= c <= '\u06FF' for c in text)
        if arabic_range:
            return False
        swedish_words = {'och', 'att', 'det', 'är', 'för', 'med', 'inte', 'har', 'som', 'kan',
                         'jag', 'den', 'ett', 'var', 'på', 'vi', 'ska', 'till', 'om', 'men'}
        words = set(text.lower().split())
        if len(words & swedish_words) >= 2:
            return False
        return True

    def _smart_edit(self, selected_text: str, instruction: str) -> str:
        """Apply the spoken instruction to the selection via the provider's
        editor path (#75). Any failure returns the selection unchanged —
        the spoken instruction must never be pasted over the user's text."""
        ai_config = ConfigManager.get_config_section('ai_processing') or {}
        ai_config = {**ai_config, 'enabled': True}
        try:
            from postprocessing.ai_processor import AIProcessor
            processor = AIProcessor(ai_config)
            edited, applied = processor.smart_edit(selected_text, instruction)
            if applied:
                ConfigManager.console_print(f'Smart Edit result: {edited[:80]}')
            else:
                ConfigManager.console_print('Smart Edit could not run — selection unchanged.')
            return edited
        except Exception as e:
            logger.error("Smart Edit failed: %s", e)
            return selected_text

    def _prewarm_cleanup_provider(self):
        """Fire a non-blocking pre-warm ping to the cleanup provider.

        Called the moment recording starts so the warm-up overlaps with
        audio capture and is invisible to the user. Self-deduping in the
        session classes — calling it on every dictation is cheap if the
        session is already warm.

        Relevant for the persistent claude_cli provider; other providers
        either have no idle penalty (local Gemma) or aren't supported here.
        """
        try:
            ai_config = ConfigManager.get_config_section('ai_processing') or {}
            if not ai_config.get('enabled'):
                return
            provider = ai_config.get('provider')
            if provider == 'claude_cli':
                from postprocessing.ai_processor import _ClaudeCliSession
                cli_model = ai_config.get('claude_cli_model') or 'haiku'
                _ClaudeCliSession.get(model=cli_model).prewarm()
        except Exception as e:
            logger.debug("prewarm cleanup provider failed (non-fatal): %s", e)

    def _ai_process(self, text: str, ai_config: dict, prompt_override: str = None,
                    candidates=None, contraction_style=None) -> str:
        try:
            from postprocessing.ai_processor import AIProcessor
            processor = AIProcessor(ai_config)
            ai_prompt = prompt_override or self._get_ai_prompt()
            return processor.process(text, system_prompt=ai_prompt,
                                     candidates=candidates,
                                     contraction_style=contraction_style)
        except Exception as e:
            logger.error("AI processing failed: %s", e)
            return text

    def _save_to_corpus(self, audio_data, duration_s, parakeet_raw, fuzzy_corrected,
                        pipeline_final, t_transcribe_ms, t_fuzzy_ms, t_end_to_end_ms,
                        language):
        """Write audio and full sidecar JSON to the configured corpus folder.

        Strictly additive — any failure is caught and logged. Never disrupts dictation.
        """
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if not corpus_cfg.get('enabled', False):
                return

            corpus_root = corpus_cfg.get('path', '~/wiska-corpus')

            from corpus_logger import DictationRecord, save_dictation, GIT_COMMIT
            from outlook_send_monitor import record_paste

            ai_config = ConfigManager.get_config_section('ai_processing') or {}
            cfg_common = ConfigManager.get_config_value('model_options', 'common') or {}

            ctx = self.context_result

            # Unpack context fields defensively — may be absent on non-Outlook apps
            process_name = getattr(ctx, 'process_name', '') if ctx else ''
            window_title = getattr(ctx, 'window_title', '') if ctx else ''
            nearby_text = getattr(ctx, 'nearby_text', '') if ctx else ''
            corpus_context_text, corpus_context_nouns = _context_for_corpus(
                ctx, self.context_proper_nouns)
            mode_name = getattr(ctx, 'mode', '') if ctx else ''
            ctx_source = "outlook_com" if process_name.upper() == 'OUTLOOK.EXE' and nearby_text \
                else ("ui_automation" if nearby_text else "none")

            # Email metadata pulled opportunistically from context — best-effort
            email_meta = self._pull_email_metadata() if process_name.upper() == 'OUTLOOK.EXE' else {}

            record = DictationRecord(
                audio=audio_data,
                sample_rate=self.sample_rate or 16000,
                duration_s=duration_s,
                user_id=corpus_cfg.get('user_id', 'unknown'),
                user_display_name=corpus_cfg.get('user_display_name', ''),
                hotkey="shift+capslock" if self.edit_mode else "capslock",
                edit_mode=self.edit_mode,
                selected_text=self.selected_text or "",
                backend_name="parakeet+fuzzy" if fuzzy_corrected != parakeet_raw else "parakeet-raw",
                backend_config={
                    "model": "nemo-parakeet-tdt-0.6b-v3",
                    "quantization": "fp32",
                    "beam_size": 1,
                },
                smart_cleanup_enabled=bool(ai_config.get('enabled')),
                smart_cleanup_output=getattr(self, '_last_cleanup_attempt', None),
                smart_cleanup_outcome=getattr(self, '_last_cleanup_outcome', ''),
                t_cleanup_ms=getattr(self, '_last_cleanup_ms', 0.0),
                microphone_device=getattr(self.audio, 'device_name', '') or '',
                native_sample_rate=self.sample_rate or 16000,
                was_resampled=False,
                mode=mode_name,
                process_name=process_name,
                window_title=window_title,
                context_source=ctx_source,
                context_text=corpus_context_text,
                context_proper_nouns=corpus_context_nouns,
                mode_rule_applied=f"{process_name}->{mode_name}" if process_name and mode_name else "",
                email_sender_name=email_meta.get('sender_name', ''),
                email_sender_address=email_meta.get('sender_address', ''),
                email_subject=email_meta.get('subject', ''),
                email_recipients=email_meta.get('recipients', []),
                email_message_id=email_meta.get('message_id', ''),
                email_in_reply_to=email_meta.get('in_reply_to', ''),
                email_references=email_meta.get('references', []),
                email_conversation_id=email_meta.get('conversation_id', ''),
                email_conversation_topic=email_meta.get('conversation_topic', ''),
                email_is_reply_draft=email_meta.get('is_reply_draft', False),
                email_outlook_source=email_meta.get('outlook_source', ''),
                parakeet_raw=parakeet_raw,
                fuzzy_corrected=fuzzy_corrected,
                pipeline_final=pipeline_final,
                fuzzy_corrections=getattr(self, '_last_fuzzy_corrections', []),
                harness_candidates=getattr(self, '_last_harness_candidates', []),
                harness_report=getattr(self, '_last_harness_report', None) or {},
                dictation_expected_lang=language or '',
                dictation_context_lang=getattr(self.context_result, 'suggested_language', '') if self.context_result else '',
                dictation_context_style=getattr(self.context_result, 'style', 'neutral') if self.context_result else 'neutral',
                t_transcription_ms=t_transcribe_ms,
                t_fuzzy_ms=t_fuzzy_ms,
                t_end_to_end_ms=t_end_to_end_ms,
            )

            audio_path = save_dictation(corpus_root, record, git_commit=GIT_COMMIT)

            # Register paste with the send monitor so ItemSend can correlate.
            # Not in edit mode (#88): the paste is the transformed selection,
            # and correlating it would copy that content into sent_emails
            # matched-slice records.
            if audio_path and not self.edit_mode:
                import socket, os
                hostname = socket.gethostname()
                ts_name = os.path.basename(audio_path).replace('.wav', '.json')
                sidecar_rel = f"audio/{hostname}/{ts_name}"
                from corpus_logger import _thread_id_from_subject
                thread_id = _thread_id_from_subject(email_meta.get('subject', ''))
                record_paste(thread_id, pipeline_final, sidecar_rel)

            # ---- Per-dictation integrity check (event-driven, replaces 60s polling) ----
            # Verify that the expected artifacts actually landed on disk.
            # If the user was in Outlook but we didn't capture email context,
            # the send monitor is probably detached — reattach NOW (before the
            # user sends an email we'd miss).
            self._verify_capture_integrity(
                audio_path=audio_path,
                process_name=process_name,
                email_meta=email_meta,
            )

        except Exception as e:
            logger.error("corpus: _save_to_corpus failed: %s", e, exc_info=True)

    def _verify_capture_integrity(self, audio_path, process_name, email_meta):
        """Post-dictation integrity check — catches silent capture failures.

        Wraps the pure helper _collect_capture_integrity_issues() and, on any
        issue, logs + emits captureIssueSignal for the tray. Also triggers an
        event-driven reattach of the Outlook send monitor if Outlook context
        came back empty.

        Replaces the old 60-second polling loop.
        """
        try:
            issues = _collect_capture_integrity_issues(
                audio_path=audio_path,
                process_name=process_name,
                email_meta=email_meta,
            )

            # If Outlook context was empty, proactively reattach the send
            # monitor. Done here (not in the pure helper) so the helper
            # stays testable without COM / Outlook.
            if "outlook_context_empty" in issues:
                try:
                    from outlook_send_monitor import ensure_attached_for_dictation
                    attached, reason = ensure_attached_for_dictation()
                    logger.info("corpus: event-driven reattach check — attached=%s (%s)", attached, reason)
                except Exception as e:
                    logger.debug("reattach check failed: %s", e)

            if issues:
                logger.warning("corpus: capture integrity issues: %s", ', '.join(issues))
                try:
                    self.captureIssueSignal.emit(', '.join(issues))
                except Exception:
                    pass
        except Exception as e:
            logger.debug("corpus: integrity check failed: %s", e)

    def _pull_email_metadata(self) -> dict:
        """Best-effort Outlook email metadata via COM.

        Prefers the open compose window (ActiveInspector) over the inbox
        selection — critical for reply drafts, where the inbox selection
        may be a different email than what the user is actually replying to.

        For reply drafts, the 'sender' is parsed from the quoted body
        (the ORIGINAL email's sender, who we're replying TO) rather than
        the draft's own SenderName (which is the current user).

        Never raises. Returns empty dict if Outlook is not accessible.
        """
        try:
            from context_agent import get_active_mail_item, parse_original_sender_from_body

            item, source = get_active_mail_item()
            if item is None:
                return {}

            subject = (item.Subject or "") if hasattr(item, 'Subject') else ""
            body = (item.Body or "") if hasattr(item, 'Body') else ""

            # Reply-draft detection — subject starts with RE:/Fwd:/SV:/VS:
            is_reply_draft = source == 'inspector' and subject.lower().startswith(
                ('re:', 'fwd:', 'fw:', 'sv:', 'vs:')
            )

            # Sender selection:
            # - Reply draft → parse original sender from quoted body
            # - Received email → item.SenderName/SenderEmailAddress
            if is_reply_draft:
                orig_name, orig_addr = parse_original_sender_from_body(body)
                sender_name = orig_name
                sender_address = orig_addr
            else:
                sender_name = (item.SenderName or "") if hasattr(item, 'SenderName') else ""
                sender_address = (item.SenderEmailAddress or "") if hasattr(item, 'SenderEmailAddress') else ""

            recipients = []
            try:
                for r in item.Recipients:
                    # Prefer SMTP-looking addresses over Exchange DNs
                    addr = r.Address or ""
                    name = r.Name or ""
                    recipients.append(addr or name or "")
            except Exception:
                pass

            message_id = ""
            in_reply_to = ""
            references = []
            try:
                pa = item.PropertyAccessor
                message_id = pa.GetProperty(
                    "http://schemas.microsoft.com/mapi/proptag/0x1035001E") or ""
            except Exception:
                pass
            try:
                in_reply_to = item.PropertyAccessor.GetProperty(
                    "http://schemas.microsoft.com/mapi/string/{00020386-0000-0000-C000-000000000046}/In-Reply-To") or ""
            except Exception:
                pass
            try:
                refs_raw = item.PropertyAccessor.GetProperty(
                    "http://schemas.microsoft.com/mapi/string/{00020386-0000-0000-C000-000000000046}/References") or ""
                references = [r for r in refs_raw.split() if r]
            except Exception:
                pass

            # Conversation identifiers — Outlook's native thread linkage
            conversation_id = ""
            conversation_topic = ""
            try:
                conversation_id = (item.ConversationID or "") if hasattr(item, 'ConversationID') else ""
            except Exception:
                pass
            try:
                conversation_topic = (item.ConversationTopic or "") if hasattr(item, 'ConversationTopic') else ""
            except Exception:
                pass

            return {
                "sender_name": sender_name,
                "sender_address": sender_address,
                "subject": subject,
                "recipients": recipients,
                "message_id": message_id,
                "in_reply_to": in_reply_to,
                "references": references,
                "conversation_id": conversation_id,
                "conversation_topic": conversation_topic,
                "is_reply_draft": is_reply_draft,
                "outlook_source": source,
            }
        except Exception as e:
            logger.debug("corpus: pull_email_metadata failed: %s", e)
            return {}
