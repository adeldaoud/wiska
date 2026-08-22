# -*- coding: utf-8 -*-
"""Hand-editable custom dictionary (#117 Phase D1).

`<corpus>/vocabulary/custom-<user_id>.json` is the ONE vocabulary file that
belongs to the user.  Everything else under `vocabulary/` and `learned/` is
machine-recomputed (`vocabulary_onboarding` rewrites the Outlook roster,
`learn_analyze.consolidate` rewrites the learned file at every startup), so
a term typed into any of them is erased by the next run.  This module reads
its file and NEVER writes it — there is deliberately no save function here,
and no recompute path may acquire one.

Schema (both entry forms are accepted in the same list)::

    {
      "schema_version": "1.0.0",
      "terms": [
        "Althys",
        {"term": "Zevrin", "aliases": ["Zevran", "zevrinn", "Zevrinne"]},
        {"term": "Tardel", "note": "project-specific spelling"}
      ]
    }

A missing file is normal and silent: fresh installs, other machines, and the
CI runner all have none.  A malformed file is a warning and an empty
dictionary — a typo in a hand-edited file may never break dictation.

Why the file exists: deterministic layers can only fix what they can name.
Terms visible on screen may still be lost when the context extractor's
contact gate drops them. The three consumers this module
feeds are:

  1. `vocabulary_matcher.correct_proper_nouns` — only explicit aliases are
     deterministic pre-model corrections. This makes "zevrinn" -> "Zevrin"
     land while an undeclared coincidence such as "overlap" -> "Overleaf"
     cannot be inferred from fuzzy or phonetic similarity alone.
  2. `name_harness.generate_candidates` — custom terms are ALWAYS-available
     substitution targets (curation IS the evidence; they need not appear in
     the captured window) and, after a common-word false positive, the
     ONLY targets the FORCE class will accept.
  3. `result_thread._harness_known_tokens` — custom terms are protected
     SOURCES: a dictated token that is itself a custom term is correct by
     definition and neither ALIGN nor the model may respell it.
"""

from __future__ import annotations

import json
import logging
import os
import re

logger = logging.getLogger("wiska")

SCHEMA_VERSION = "1.0.0"

# Bounds. The file is hand-typed, so these exist to stop a pathological paste
# (a whole document, a 4 MB JSON) from reaching the hot path, not to ration a
# ordinary use: a curated domain list is tens of terms, not hundreds.
MAX_TERMS = 500
MAX_TERM_LENGTH = 60
MAX_ALIASES_PER_TERM = 20
MAX_FILE_BYTES = 1_000_000

_TERMS: list = []
_KEYS: frozenset = frozenset()
_ALIASES: dict[str, str] = {}

_PART_SPLIT_RE = re.compile(r"[\s/,;]+")


def _safe_user_id(user_id) -> str:
    """`user_id` reaches a filename, so it may not carry path structure."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(user_id or "")).strip("._-")
    return cleaned or "unknown"


def dictionary_path(corpus_root, user_id) -> str:
    """Absolute path of the custom dictionary for one user."""
    root = os.path.expanduser(str(corpus_root or ""))
    return os.path.join(root, "vocabulary", f"custom-{_safe_user_id(user_id)}.json")


def parse_terms(payload) -> list:
    """Pure: a parsed JSON payload -> the ordered verbatim term list.

    Accepts `{"terms": [...]}` (the documented schema) and a bare list (so a
    user who writes just the array still gets a working dictionary).  Each
    entry may be a plain string or a `{"term": ..., "note": ...}` object; the
    note is documentation for the human and is ignored here.  Unusable
    entries are skipped one by one — one bad line never voids the file.
    """
    if isinstance(payload, dict):
        raw = payload.get("terms")
    elif isinstance(payload, list):
        raw = payload
    else:
        raw = None
    if not isinstance(raw, list):
        return []

    terms: list = []
    seen: set = set()
    for entry in raw:
        value = entry.get("term") if isinstance(entry, dict) else entry
        if not isinstance(value, str):
            continue
        value = " ".join(value.split())
        if not value or len(value) > MAX_TERM_LENGTH:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(value)
        if len(terms) >= MAX_TERMS:
            break
    return terms


def parse_aliases(payload) -> dict[str, str]:
    """Pure alias -> canonical-term map from object entries.

    First declaration wins. An alias identical to any canonical term is
    ignored so a correctly dictated dictionary term cannot be redirected.
    """
    if isinstance(payload, dict):
        raw = payload.get("terms")
    elif isinstance(payload, list):
        raw = payload
    else:
        raw = None
    if not isinstance(raw, list):
        return {}
    canonical = {term.casefold() for term in parse_terms(payload)}
    aliases: dict[str, str] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        term = entry.get("term")
        values = entry.get("aliases")
        if not isinstance(term, str) or not isinstance(values, list):
            continue
        term = " ".join(term.split())
        if (not term or len(term) > MAX_TERM_LENGTH
                or term.casefold() not in canonical):
            continue
        for alias in values[:MAX_ALIASES_PER_TERM]:
            if not isinstance(alias, str):
                continue
            alias = " ".join(alias.split())
            key = alias.casefold()
            if (not alias or len(alias) > MAX_TERM_LENGTH
                    or any(ch.isspace() for ch in alias)
                    or key in canonical or key in aliases):
                continue
            aliases[key] = term
    return aliases


def term_keys(terms) -> set:
    """Casefolded lookup keys: every term whole, plus each of its words.

    A multi-word term therefore protects each of its parts as a dictated
    source, exactly as `name_harness.normalize_known_tokens` does for a
    contact display name.
    """
    keys: set = set()
    for term in terms or []:
        text = str(term or "").strip()
        if not text:
            continue
        keys.add(text.casefold())
        for part in _PART_SPLIT_RE.split(text):
            part = part.strip("-'’")
            if part:
                keys.add(part.casefold())
    return keys


def set_terms(terms) -> int:
    """Install a term list directly for tests and offline validation.

    Same normalization as the file path, so an in-memory dictionary and a
    loaded one are indistinguishable downstream.
    """
    global _TERMS, _KEYS, _ALIASES
    payload = list(terms or [])
    _TERMS = parse_terms(payload)
    _KEYS = frozenset(term_keys(_TERMS))
    _ALIASES = parse_aliases(payload)
    return len(_TERMS)


def clear() -> None:
    set_terms([])


def load_custom_dictionary(corpus_root, user_id) -> int:
    """Read the user's custom dictionary into module state.

    Called at startup (main.py) and from the tray "Refresh vocabulary"
    action.  Returns the number of terms loaded.  Never raises, never
    writes, safe to call repeatedly — each call fully replaces the previous
    contents, so a term deleted from the file disappears on refresh.
    """
    global _TERMS, _KEYS, _ALIASES
    path = dictionary_path(corpus_root, user_id)
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            logger.warning("custom dictionary exceeds %d bytes — ignored",
                           MAX_FILE_BYTES)
            _TERMS, _KEYS, _ALIASES = [], frozenset(), {}
            return 0
        with open(path, "r", encoding="utf-8-sig") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        # The normal state on a fresh install / a machine without one.
        _TERMS, _KEYS, _ALIASES = [], frozenset(), {}
        logger.debug("custom dictionary: none at %s (normal)", path)
        return 0
    except Exception as e:
        logger.warning("custom dictionary could not be read — ignored (%s)",
                       type(e).__name__)
        _TERMS, _KEYS, _ALIASES = [], frozenset(), {}
        return 0

    version = payload.get("schema_version") if isinstance(payload, dict) else None
    if version and str(version).split(".")[0] != SCHEMA_VERSION.split(".")[0]:
        logger.warning("custom dictionary: schema_version %s is newer than %s "
                       "— reading it anyway", version, SCHEMA_VERSION)
    _TERMS = parse_terms(payload)
    _KEYS = frozenset(term_keys(_TERMS))
    _ALIASES = parse_aliases(payload)
    if _TERMS:
        logger.info("custom dictionary: %d terms loaded", len(_TERMS))
        logger.debug("custom dictionary source: %s", os.path.basename(path))
    else:
        logger.info("custom dictionary has no usable terms")
    return len(_TERMS)


def terms() -> list:
    """The verbatim custom terms, in file order. A copy — callers may not
    mutate the live dictionary."""
    return list(_TERMS)


def keys() -> frozenset:
    """Casefolded keys (whole terms and their word parts)."""
    return _KEYS


def aliases() -> dict[str, str]:
    """Casefolded explicit alias -> verbatim canonical term. Copy."""
    return dict(_ALIASES)
