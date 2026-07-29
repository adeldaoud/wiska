"""Proper noun extraction and fuzzy correction.

Extracts proper nouns from context text (email body, document) using
simple heuristics. After Parakeet transcribes, corrects misspelled
proper nouns using phonetic similarity. No LLM needed — <1ms total.
"""

import logging
import re

from rapidfuzz import fuzz

logger = logging.getLogger("localwisper")

# Optional phonetic encoder for the borderline-match fallback path (issue #35).
# Imported lazily-tolerantly so a missing jellyfish install just disables the
# fallback rather than crashing the matcher.
try:
    import jellyfish as _jellyfish
    _HAS_PHONETIC = True
except ImportError:
    _jellyfish = None
    _HAS_PHONETIC = False
    logger.info("jellyfish not installed — phonetic fuzzy-fallback disabled")

# Phonetic-fallback parameters
PHONETIC_MIN_RATIO = 50      # below this, words are too different even with same phonetic key
PHONETIC_MIN_LENGTH = 5      # short words generate noisy phonetic collisions
PHONETIC_MAX_LEN_DIFF = 2    # length difference tolerance

# Common words that are capitalized but NOT proper nouns
COMMON_CAPS = {
    # English
    'I', 'The', 'A', 'An', 'It', 'He', 'She', 'We', 'They', 'You',
    'This', 'That', 'My', 'Your', 'His', 'Her', 'Our', 'Their',
    'Dear', 'Hi', 'Hello', 'Thanks', 'Thank', 'Best', 'Regards',
    'Please', 'Yes', 'No', 'OK', 'Sorry', 'Sure',
    'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday',
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December',
    'From', 'To', 'Cc', 'Bcc', 'Subject', 'Sent', 'Date', 'Re', 'Fwd',
    'For', 'With', 'About', 'Between', 'Through', 'Under', 'Over',
    'AM', 'PM', 'FYI', 'ASAP', 'PS', 'NB',
    # Swedish
    'Hej', 'Tack', 'Mvh', 'Med', 'Och', 'Eller', 'Men', 'Jag', 'Vi',
    'Du', 'Ni', 'Det', 'Den', 'Kan', 'Ska', 'Har', 'Var', 'Hur',
    'Skickat', 'Skickad', 'Nara', 'Borde', 'Ocksa', 'Inte', 'Alla',
    'Kommer', 'Efter', 'Under', 'Mellan', 'Mycket', 'Bara', 'Sedan',
    'Till', 'Fran', 'Innan', 'Eller', 'Varje', 'Samma', 'Andra',
    'Igen', 'Finns', 'Detta', 'Deras', 'Vara', 'Vilken', 'Vilket',
    'Follow', 'Inbox', 'Sent', 'Items', 'Drafts',
    'Vilken', 'Funkar', 'Centralen', 'Press', 'Absolut',
    'Tex', 'Signed', 'Decision', 'Halfway', 'Seminar', 'Great',
    # Common words that appear capitalized in email subjects but aren't
    # proper nouns. Without these, "RE: Talks during the retreat" extracts
    # "Talks" as a proper noun, and the fuzzy matcher converts "tasks" → "Talks".
    'Talks', 'Tasks', 'Notes', 'Updates', 'Changes', 'Issues', 'Plans',
    'Questions', 'Ideas', 'Thoughts', 'Comments', 'Details', 'Actions',
    'Minutes', 'Agenda', 'Schedule', 'Report', 'Summary', 'Review',
    'Meeting', 'Meetings', 'Discussion', 'Feedback', 'Progress', 'Status',
    'Results', 'Findings', 'Proposal', 'Request', 'Invitation', 'Reminder',
    'Announcement', 'Information', 'Documents', 'Files', 'Data',
    'Project', 'Research', 'Analysis', 'Budget', 'Contract', 'Application',
    'Extending', 'Speaking', 'Program', 'Book', 'During', 'Check',
    'Young', 'Academy', 'Development', 'Copyright', 'Running', 'Creator',
    'Skall', 'Skills', 'Skill',
    'Building', 'Working', 'Getting', 'Setting', 'Looking',
    'Reading', 'Writing', 'Sending', 'Leading', 'Starting',
    # Common English words observed being over-extracted as proper nouns
    # from terminal/email context during testing.
    'Phase', 'Here', 'Multi', 'Step', 'Time', 'Result', 'Can',
    'Well', 'Also', 'Get', 'Max', 'Read', 'Write', 'Update',
    'Added', 'Run', 'Wrote', 'Set', 'Found', 'Now', 'New',
    'Use', 'All', 'Just', 'Full', 'More', 'Same', 'Like',
    'Still', 'First', 'Last', 'Next', 'Only', 'Each', 'Both',
    'Seconds', 'Total', 'Pass', 'Fail', 'Error', 'Done', 'Start',
    'Stop', 'Open', 'Close', 'Save', 'Load', 'Show', 'Hide',
    'Push', 'Pull', 'Merge', 'Test', 'Check', 'Clear', 'Reset',
    'View', 'Edit', 'Copy', 'Move', 'Delete', 'Search', 'Find',
    'Help', 'Exit', 'Quit', 'Back', 'Home', 'About', 'Info',
    # Calendar/scheduling words that appear capitalized in event titles
    'Today', 'Tomorrow', 'Meet', 'Meeting', 'Call', 'Join',
    'Lunch', 'Dinner', 'Coffee', 'Talk', 'Present', 'Attend',
    'Confirm', 'Cancel', 'Reschedule', 'Invite', 'Accept', 'Decline',
    'Weekly', 'Monthly', 'Daily', 'Biweekly',
    # File/folder/project words from email subjects and window titles
    'Folder', 'Folders', 'File', 'Files', 'Document', 'Documents',
    'Project', 'Projects', 'Proposal', 'Research', 'Works', 'Work',
    'Content', 'Contents', 'Section', 'Chapter', 'Draft', 'Version',
    'Paper', 'Papers', 'Article', 'Articles', 'Grant', 'Grants',
    'Budget', 'Report', 'Reports', 'Application', 'Applications',
    'Submission', 'Submissions', 'Invitation', 'Review', 'Reviews',
    'Answer', 'Question', 'Response', 'Request', 'Follow',
    'Word', 'Words', 'Number', 'Numbers', 'Letter', 'Letters',
}

MATCH_THRESHOLD = 85  # minimum similarity % to consider a match (raised from 70→80→85 — false positives at every level)
MIN_WORD_LENGTH = 4   # ignore short words — prevents matching "för", "man", etc.

# Short words have high random-collision rates with vocab items. Bump the
# threshold for them. Empirical regression today (2026-04-15): 'push' was
# fuzzy-matched to 'Opus' at 75%, 'sure' to 'Pure' at 75% — both should never
# have triggered. Requiring 90% for 4-letter and 80% for 5-letter words kills
# these false matches while still catching genuine misheard proper nouns
# (e.g. 'ording' -> 'Odins' at 80%+).
SHORT_WORD_LENGTHS = {4: 90, 5: 80}

# Common Swedish words that look similar to proper nouns — NEVER replace these
PROTECTED_WORDS = {
    # Swedish (original set)
    'borde', 'andra', 'funkar', 'funka', 'kommer', 'hanger', 'bara',
    'kanske', 'nara', 'nära', 'tänker', 'tanker', 'ocksa', 'också',
    'absolut', 'klockan', 'igenom', 'centralen', 'alltid', 'ibland',
    'mellan', 'mycket', 'sedan', 'under', 'skulle', 'kunde', 'borde',
    'förra', 'forra', 'senare', 'förstås', 'forstas', 'tänkte', 'tankte',
    # Common English verbs that recur in technical dictation and were getting
    # mis-corrected to context proper nouns (added 2026-04-15 after 'push'
    # repeatedly mapped to 'Opus' in a context window where 'Opus' was the
    # repo name. The pattern: any 4-6 letter common verb whose char set
    # partially overlaps a context proper noun is at risk).
    'push', 'pull', 'send', 'save', 'load', 'read', 'write', 'wrote',
    'open', 'close', 'edit', 'make', 'take', 'give', 'find', 'show',
    'pick', 'drop', 'move', 'copy', 'paste', 'undo', 'redo',
    'check', 'build', 'test', 'tune', 'tuned', 'tunes', 'fix', 'fixed',
    'run', 'runs', 'ran', 'add', 'set', 'get', 'got', 'put', 'use', 'used',
    'try', 'tried', 'think', 'know', 'knew', 'said', 'told', 'made', 'kept',
    'work', 'works', 'help', 'need', 'want', 'like', 'feel', 'look',
    'call', 'name', 'ask', 'sit', 'stand', 'walk', 'wait', 'turn',
    'talk', 'talks', 'task', 'tasks', 'take', 'takes', 'took', 'taken',
    'skill', 'skills', 'create', 'creates', 'created', 'creator',
    'context', 'general', 'central', 'special', 'potential', 'potentially',
    'issue', 'issues', 'agent', 'agents', 'advanced', 'compare', 'compared',
    'wonder', 'handle', 'handling', 'system', 'setup', 'forward',
    'probably', 'especially', 'interest', 'interested', 'interesting',
    'called', 'calling', 'calls',
    'manual', 'annual', 'actual', 'natural', 'normal', 'formal',
    'global', 'local', 'total', 'final', 'digital', 'original',
    'today', 'tomorrow', 'yesterday', 'tonight', 'meet', 'meeting',
    'thread', 'threads', 'threat', 'threats',
    'lunch', 'dinner', 'coffee', 'invite', 'join', 'attend',
    'confirm', 'cancel', 'weekly', 'monthly', 'daily',
    # Common English adjectives / adverbs / determiners
    'sure', 'pure', 'fine', 'good', 'bad', 'well', 'just', 'only', 'still',
    'even', 'ever', 'never', 'always', 'often', 'soon', 'late', 'early',
    'right', 'left', 'most', 'best', 'worst', 'less', 'more', 'much',
    'each', 'some', 'any', 'all', 'both', 'few', 'many', 'such', 'same',
    'true', 'false', 'real', 'easy', 'hard', 'safe', 'free', 'full',
    # Common English nouns that appear in dictation
    'time', 'idea', 'word', 'line', 'file', 'files', 'task', 'list', 'note',
    'point', 'place', 'thing', 'part', 'kind', 'side', 'level', 'rate',
    'data', 'info', 'name', 'page', 'item', 'view', 'mode', 'step',
    'plan', 'goal', 'role', 'team', 'user', 'host', 'path', 'code',
    # Additional common words that surfaced as false-positive corrections
    # during testing and were missing from the original hand-curated list.
    'that', 'this', 'what', 'will', 'with', 'them', 'they', 'than',
    'also', 'been', 'have', 'from', 'were', 'when', 'very', 'into',
    'about', 'which', 'their', 'would', 'could', 'should',
    'files', 'settings', 'feature', 'features', 'starting', 'failed',
    "i'll", "it's", "don't", "can't", "won't", "isn't", "didn't",
    "doesn't", "wasn't", "weren't", "hasn't", "haven't", "couldn't",
    # Conversational fillers commonly capitalized that aren't proper nouns
    'okay', 'yeah', 'yes', 'no', 'oh', 'ah', 'um', 'uh', 'hmm',
    # Top-200 common English words that should NEVER be fuzzy-corrected (#55).
    # Without this, "you"→"Young" (72%), "developing"→"Development" (76%),
    # "copying"→"Copyright" (75%) — all false positives from context nouns.
    # Parakeet knows these words perfectly; the fuzzy matcher only hurts them.
    'you', 'your', 'yours', 'they', 'them', 'their', 'theirs',
    'here', 'there', 'where', 'when', 'then', 'been', 'being',
    'have', 'having', 'does', 'doing', 'done', 'going', 'gone',
    'come', 'came', 'coming', 'become', 'became', 'becoming',
    'give', 'gave', 'given', 'giving', 'keep', 'keeping',
    'bring', 'brought', 'think', 'thinking', 'thought',
    'would', 'could', 'should', 'might', 'must', 'shall',
    'about', 'after', 'again', 'against', 'along', 'among',
    'around', 'away', 'back', 'before', 'behind', 'below',
    'beside', 'between', 'beyond', 'down', 'during', 'every',
    'first', 'follow', 'found', 'great', 'group', 'house',
    'large', 'last', 'later', 'learn', 'life', 'light',
    'little', 'long', 'made', 'making', 'means', 'money',
    'move', 'moved', 'moving', 'much', 'never', 'next',
    'night', 'number', 'often', 'order', 'other', 'others',
    'own', 'people', 'power', 'quite', 'seem', 'since',
    'small', 'start', 'started', 'starting', 'state', 'still',
    'story', 'such', 'system', 'these', 'those', 'three',
    'through', 'together', 'under', 'until', 'upon', 'using',
    'very', 'want', 'wanted', 'water', 'while', 'whole',
    'within', 'without', 'world', 'young', 'years',
    # Common verbs with -ing/-ed forms that collide with proper nouns
    'developing', 'development', 'copying', 'reading', 'writing',
    'working', 'building', 'running', 'getting', 'setting',
    'looking', 'asking', 'telling', 'showing', 'trying',
    'playing', 'saying', 'paying', 'staying', 'laying',
    'sending', 'spending', 'ending', 'finding', 'binding',
    'meeting', 'feeding', 'leading', 'heading', 'landing',
}


# ---------------------------------------------------------------------------
# Phase 4 (#43) — learned vocabulary integration
# ---------------------------------------------------------------------------
# At startup (or on refresh), the matcher reads the consolidated
# learned/vocabulary-<user_id>.json and merges it with the static sets.
# Three integration points:
#   1. learned_protected_words → added to PROTECTED_WORDS (never correct)
#   2. blocklist_pairs → stored as _BLOCKLIST; specific original→replacement blocked
#   3. reinforced_vocabulary → stored as _REINFORCED; per-term threshold lowered

_LEARNED_PROTECTED: set[str] = set()   # populated by load_learned_vocabulary()
_BLOCKLIST: set[tuple] = set()         # {(original_lower, replacement), ...}
_REINFORCED: dict[str, int] = {}       # {term_lower: boosted_threshold, ...}
_CONTACT_TOKENS: set[str] = set()      # populated by load_contact_tokens(); lowercase first/last name parts


# Minimum token length for contact-name parts. 2-char tokens like 'Ek' or 'Bo'
# cause too many random collisions when used as a single-word extraction gate
# (e.g. 'Wu' would let 'Run', 'Use', 'Sun' through any phonetic-near miss).
# The full compound 'Stellan Ek' is still in the matcher vocabulary list,
# so 2-char names are still fuzzy-correctable — they just don't qualify as
# standalone extraction triggers.
_CONTACT_TOKEN_MIN_LEN = 3


def tokenize_contact_names(names: list[str]) -> set[str]:
    """Convert a list of full contact names into the per-token set used by
    extract_proper_nouns to gate single-capitalized-word extraction.

    Splits on whitespace and hyphens, strips Outlook-style wrapping
    punctuation (apostrophes, commas, parentheses), lowercases, and drops
    tokens shorter than _CONTACT_TOKEN_MIN_LEN. Diacritics are preserved.

    Example:
        >>> tokenize_contact_names(["Mikael Strand", "'Johansson, Filip'"])
        {'mikael', 'strand', 'johansson', 'filip'}
    """
    tokens: set[str] = set()
    for name in names:
        if not name:
            continue
        # Split on any non-letter / non-diacritic character. Use the same
        # accent class as the extractor regex below for consistency.
        parts = re.split(r"[^a-zA-ZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝa-zàáâãäåæçèéêëìíîïðñòóôõöøùúûüý]+", name)
        for part in parts:
            part = part.strip()
            if len(part) >= _CONTACT_TOKEN_MIN_LEN:
                tokens.add(part.lower())
    return tokens


def load_contact_tokens(corpus_root: str) -> int:
    """Read the persisted Outlook contact list and populate _CONTACT_TOKENS.

    Called at LocalWisper startup (alongside load_learned_vocabulary).
    Returns the number of unique tokens loaded. Safe to call multiple times.
    Tolerates a missing onboarding file — fresh installs get an empty set
    and the extractor falls back to its legacy COMMON_CAPS-only behavior.
    """
    global _CONTACT_TOKENS
    try:
        from vocabulary_onboarding import get_vocabulary_as_list
        names = get_vocabulary_as_list(corpus_root)
        _CONTACT_TOKENS = tokenize_contact_names(names)
        if _CONTACT_TOKENS:
            logger.info("contact tokens loaded: %d unique parts from %d Outlook entries",
                        len(_CONTACT_TOKENS), len(names))
        else:
            logger.info("contact tokens: no Outlook onboarding file yet — extractor in legacy mode")
        return len(_CONTACT_TOKENS)
    except Exception as e:
        logger.debug("contact token load failed (non-fatal): %s", e)
        _CONTACT_TOKENS = set()
        return 0


def load_learned_vocabulary(corpus_root: str, user_id: str) -> int:
    """Read the learned vocabulary file and merge into the live matcher.

    Called at LocalWisper startup (from main.py) and on tray "Refresh
    vocabulary" click. Returns the number of learned entries loaded.

    Safe to call multiple times — clears and reloads each time.
    """
    global _LEARNED_PROTECTED, _BLOCKLIST, _REINFORCED
    _LEARNED_PROTECTED = set()
    _BLOCKLIST = set()
    _REINFORCED = {}

    try:
        from learn_analyze import load_learned_vocabulary as _load
        vocab = _load(corpus_root, user_id)
        if vocab is None:
            logger.info("learned vocab: no vocabulary file found for user '%s' (normal on first run)", user_id)
            return 0

        for entry in vocab.get("learned_protected_words", []):
            word = entry.get("word", "").lower()
            if word:
                _LEARNED_PROTECTED.add(word)

        for entry in vocab.get("blocklist_pairs", []):
            orig = entry.get("original", "").lower()
            repl = entry.get("replacement", "")
            if orig and repl:
                _BLOCKLIST.add((orig, repl))

        for entry in vocab.get("reinforced_vocabulary", []):
            word = entry.get("word", "").lower()
            if word:
                # For reinforced terms, lower the threshold to 60% (from 70%)
                # so we're more aggressive at catching mishearings of proven-good names.
                _REINFORCED[word] = 60

        total = len(_LEARNED_PROTECTED) + len(_BLOCKLIST) + len(_REINFORCED)
        if total > 0:
            logger.info("learned vocab: loaded %d protected, %d blocklist, %d reinforced for user '%s'",
                        len(_LEARNED_PROTECTED), len(_BLOCKLIST), len(_REINFORCED), user_id)
        return total
    except Exception as e:
        logger.debug("learned vocab: load failed (non-fatal): %s", e)
        return 0


def _load_user_excluded_words() -> set[str]:
    """Load the user's excluded_words from config and merge into PROTECTED_WORDS.

    This is the user-editable exclusion list — words that kept getting
    wrongly corrected. Add them in Settings (ai_processing.excluded_words)
    as a comma-separated string. They're merged at extraction time so
    they also block proper-noun extraction, not just correction.
    """
    try:
        excluded = ConfigManager.get_config_value('ai_processing', 'excluded_words') or ''
        if excluded:
            words = {w.strip().lower() for w in excluded.split(',') if w.strip()}
            return words
    except Exception:
        pass
    return set()


_CAP_WORD_RE = re.compile(
    r'\b[A-ZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝ][a-zàáâãäåæçèéêëìíîïðñòóôõöøùúûüý]{2,}\b'
)
_DIACRITIC_RE = re.compile(r'[À-ÿ]')


def _singularize_for_case_guard(word: str) -> str:
    """Conservative singular-ish lowercase form for the case/plural guard (#86)."""
    word = word.lower()
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _is_case_or_plural_transform(original: str, replacement: str) -> bool:
    """True when a 'correction' would only change case and/or plurality.

    #70 blocked case-only swaps (measuring -> Measuring); #86 extends the
    guard to case+plural (science -> Sciences, sciences -> Science), the
    class observed degrading production text on 2026-07-13. Such pairs mean
    the user's word is already a correctly spelled common word — a genuine
    proper-noun typo is never a bare case or plural shift.
    """
    left = original.strip().lower()
    right = replacement.strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    return _singularize_for_case_guard(left) == _singularize_for_case_guard(right)


def extract_proper_nouns(
    text: str,
    contact_tokens: set[str] | None = None,
) -> list[str]:
    """Extract likely proper nouns from text using capitalization heuristics.

    Two modes:
      * **Contact-aware (default once load_contact_tokens() has run):**
        A single capitalized word is kept only when it matches a contact
        token (case-insensitive), is in an adjacent run that contains at
        least one contact-token match, or contains diacritics. Common
        capitalized words from window titles / shell paths / Obsidian
        note names get filtered. This is the user-requested "primarily
        contacts" behavior — see issue #79.
      * **Legacy (when contact_tokens is empty):** Falls back to the
        COMMON_CAPS + user_excluded filter only. Used on fresh installs
        where the Outlook onboarding hasn't run yet, so the app still
        extracts something useful from context.

    The contact_tokens argument is an explicit override (mainly for tests);
    when None, the module-level _CONTACT_TOKENS cache is used.
    """
    if not text:
        return []

    if contact_tokens is None:
        contact_tokens = _CONTACT_TOKENS

    matches = list(_CAP_WORD_RE.finditer(text))
    if not matches:
        return []

    user_excluded = _load_user_excluded_words()
    excluded_caps = {w.capitalize() for w in user_excluded}

    # Identify adjacent capitalized-word runs. Two cap-words are "adjacent"
    # if they're separated only by whitespace, a hyphen, or an apostrophe.
    # Used for the "multi-word name run" extraction path.
    in_run: list[bool] = [False] * len(matches)
    for i in range(len(matches) - 1):
        gap = text[matches[i].end():matches[i + 1].start()]
        if gap and all(c in " -'" for c in gap):
            in_run[i] = True
            in_run[i + 1] = True

    # If contact_tokens is non-empty, we need to know which runs touch a
    # contact token so we can extract the whole run (not just the matching
    # half). Compute run membership and "run contains contact" once.
    run_id = [-1] * len(matches)
    run_has_contact: dict[int, bool] = {}
    if contact_tokens:
        current_run = -1
        for i in range(len(matches)):
            if i == 0 or not (in_run[i - 1] and in_run[i]):
                # Start of a new run (or a singleton — also given an id so
                # the dict lookup is uniform)
                current_run += 1
            run_id[i] = current_run
            if matches[i].group(0).lower() in contact_tokens:
                run_has_contact[current_run] = True

    nouns: list[str] = []
    seen: set[str] = set()
    for i, m in enumerate(matches):
        w = m.group(0)
        if w in COMMON_CAPS or w in excluded_caps or w in seen:
            continue

        if contact_tokens:
            # Contact-aware path: keep only if the word matches a contact
            # token, is in a run that contains one, or has diacritics.
            has_diacritics = bool(_DIACRITIC_RE.search(w))
            in_contact_run = run_has_contact.get(run_id[i], False)
            is_contact_match = w.lower() in contact_tokens
            if not (is_contact_match or in_contact_run or has_diacritics):
                continue

        seen.add(w)
        nouns.append(w)

    if nouns:
        safe = ', '.join(nouns[:10])
        logger.debug("Extracted proper nouns: %s", safe.encode('ascii', errors='replace').decode('ascii'))

    return nouns


def correct_proper_nouns(text: str, vocabulary: list[str]) -> tuple[str, list[list]]:
    """Replace misspelled words in text with matching vocabulary terms.

    Uses fuzzy string matching (Levenshtein ratio). Only replaces words
    that are phonetically similar to a vocabulary term above the threshold.

    Returns:
        (corrected_text, corrections_log) — corrections_log is a list of
        [original, replacement, score_int] entries, in the order corrections
        were applied. Empty list if no corrections were made. The list shape
        is JSON-serializable for direct sidecar logging.

        For 2-word merges, `original` is the space-joined raw words
        (e.g. "Sund gatan" -> "Sundsgatan"). For single-word corrections,
        `original` is the punctuation-stripped clean form.

    Example:
        >>> text, log = correct_proper_nouns("sundingsgatan", ["Sundsgatan"])
        >>> text
        'Sundsgatan'
        >>> log
        [['sundingsgatan', 'Sundsgatan', 87]]
    """
    if not text or not vocabulary:
        return text, []

    words = text.split()
    corrections: list[list] = []
    corrected = False
    user_excluded = _load_user_excluded_words()
    i = 0
    while i < len(words):
        word = words[i]
        clean = word.strip('.,!?;:')

        # Single-word match first
        single_match = None
        if (len(clean) >= MIN_WORD_LENGTH
                and clean not in vocabulary
                and clean.lower() not in PROTECTED_WORDS
                and clean.lower() not in _LEARNED_PROTECTED
                and clean.lower() not in user_excluded):
            best_score = 0
            best_term = None
            best_via_phonetic = False  # tracks how the match was chosen
            # Pre-compute clean's metaphone once (only if we can; gated by length too)
            clean_phonetic = None
            if _HAS_PHONETIC and len(clean) >= PHONETIC_MIN_LENGTH:
                try:
                    clean_phonetic = _jellyfish.metaphone(clean.lower())
                except Exception:
                    clean_phonetic = None

            # Higher confidence required for short words — they collide
            # randomly with anything in the vocab. See SHORT_WORD_LENGTHS.
            effective_threshold = SHORT_WORD_LENGTHS.get(len(clean), MATCH_THRESHOLD)

            for term in vocabulary:
                # #86: only ever swap TO a proper-noun-shaped term. Context
                # extraction can pick up capitalized common words from titles,
                # but a lowercase-initial vocabulary entry is never a name —
                # never let it rewrite the user's words.
                if not term[:1].isupper():
                    continue
                l1, l2 = len(clean), len(term)
                if max(l1, l2) > min(l1, l2) * 1.4:
                    continue
                # #70/#86: skip case-only AND case+plural "corrections".
                # If the words differ only in case (measuring -> Measuring)
                # or case+plurality (science -> Sciences; observed degrading
                # live text 2026-07-13), the user's word is already correct.
                if _is_case_or_plural_transform(clean, term):
                    continue
                score = fuzz.ratio(clean.lower(), term.lower())

                # Path A — character-level match above threshold
                if score >= effective_threshold and score > best_score:
                    best_score = score
                    best_term = term
                    best_via_phonetic = False

                # Path B — phonetic fallback for borderline matches (#35)
                # Only fires if char-similarity is in the borderline zone AND
                # both words encode to the same Metaphone key AND lengths are
                # comparable.
                elif (clean_phonetic is not None
                        and PHONETIC_MIN_RATIO <= score < MATCH_THRESHOLD
                        and abs(l1 - l2) <= PHONETIC_MAX_LEN_DIFF
                        and len(term) >= PHONETIC_MIN_LENGTH):
                    try:
                        term_phonetic = _jellyfish.metaphone(term.lower())
                    except Exception:
                        term_phonetic = None
                    if (term_phonetic and term_phonetic == clean_phonetic
                            and score > best_score):
                        best_score = score
                        best_term = term
                        best_via_phonetic = True

            # Phase 4 (#43): blocklist check — if this specific
            # (original, replacement) pair has been learned as a false
            # positive, skip it even if the score is high enough.
            if best_term and (clean.lower(), best_term) in _BLOCKLIST:
                logger.debug("learned blocklist: skipping '%s' -> '%s'", clean, best_term)
                best_term = None
            if best_term:
                single_match = (best_term, best_score, best_via_phonetic)

        # 2-word concatenation match (for Parakeet splits like 'Sund gatan' -> 'Sundsgatan')
        two_word_match = None
        if i + 1 < len(words):
            next_word = words[i + 1]
            next_clean = next_word.strip('.,!?;:')
            joined = (clean + next_clean).lower()
            # Skip if either word is already a correct vocab term, or first is too common.
            # The English stop-set was expanded after issue #79 — 'for registration'
            # was being merged to 'Registration' because 'for' wasn't listed.
            first_is_protected = (
                clean.lower() in PROTECTED_WORDS
                or len(clean) < 3
                or clean in vocabulary  # already a correct name, don't merge
                or clean.lower() in {
                    # Swedish prepositions/conjunctions/pronouns
                    'med', 'och', 'som', 'för', 'att', 'jag', 'vi', 'du', 'han', 'hon',
                    'till', 'från', 'över', 'efter', 'innan', 'utan',
                    # English prepositions, conjunctions, articles, common verbs
                    # — anything that would collapse 'X target' into 'Target' if
                    # the merge gate let it through.
                    'the', 'and', 'or', 'to', 'of', 'in', 'on', 'at', 'by', 'as',
                    'for', 'from', 'with', 'into', 'onto', 'upon', 'about',
                    'is', 'be', 'am', 'are', 'was', 'were', 'an',
                    'we', 'he', 'she', 'it', 'you', 'they', 'i',
                    'my', 'your', 'his', 'her', 'our', 'their', 'this', 'that',
                    'a',
                }
            )
            second_is_correct = next_clean in vocabulary
            # Issue #79: if the second word ALONE already fuzzy-matches the
            # target at the same threshold a single-word correction would
            # require, the merge would be a destructive 'drop the first word'
            # operation rather than a legitimate split-name recovery. Block
            # it. This catches the smoking gun 'for registration' -> 'Registration'
            # at 88% (joined ratio) where 'registration' alone is a 100% match.
            second_alone_matches_target = False
            if (len(joined) >= MIN_WORD_LENGTH
                    and joined not in PROTECTED_WORDS
                    and not first_is_protected
                    and not second_is_correct):
                best_score = 0
                best_term = None
                for term in vocabulary:
                    l1, l2 = len(joined), len(term)
                    if max(l1, l2) > min(l1, l2) * 1.4:
                        continue
                    score = fuzz.ratio(joined, term.lower())
                    if score > best_score and score >= MATCH_THRESHOLD:
                        # Check whether the second word alone is already
                        # close to this target — if so, this isn't a real
                        # merge candidate, it's a dropped-prefix accident.
                        if fuzz.ratio(next_clean.lower(), term.lower()) >= MATCH_THRESHOLD:
                            second_alone_matches_target = True
                            continue
                        best_score = score
                        best_term = term
                if best_term and not second_alone_matches_target:
                    two_word_match = (best_term, best_score, next_word, next_clean)

        # Prefer 2-word match only if it's clearly better than single-word
        use_two_word = (
            two_word_match is not None
            and (single_match is None or two_word_match[1] > single_match[1] + 5)
        )

        if use_two_word:
            term, score, second, second_clean = two_word_match
            trailing = second[len(second_clean):]
            words[i] = term + trailing
            del words[i + 1]
            corrected = True
            corrections.append([f"{clean} {second_clean}", term, int(score)])
            logger.debug("Fuzzy 2-word: '%s %s' -> '%s' (%d%% match)",
                         clean, second_clean, term, score)
        elif single_match:
            term, score, via_phonetic = single_match
            trailing = word[len(clean):]
            words[i] = term + trailing
            corrected = True
            corrections.append([clean, term, int(score)])
            tag = "phonetic" if via_phonetic else "ratio"
            logger.debug("Fuzzy correction (%s): '%s' -> '%s' (%d%%)",
                         tag, clean, term, score)
        i += 1

    return (' '.join(words) if corrected else text, corrections)
