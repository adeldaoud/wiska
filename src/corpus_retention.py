"""#88: rolling retention purge for transient corpus context snapshots.

The corpus stores a content-hashed plaintext snapshot of the email body a
dictation replied to (contexts/msg_<hash8>.txt). Those snapshots are
working context, not ground truth. Unbounded accumulation is a privacy risk.
sent_emails/ is a deliberate ground-truth asset and is NEVER touched by
this module.

Features that delete user data ship DISABLED by default. Purging is explicit
opt-in via
corpus_options.context_retention_days > 0, per machine. The default is 0.

Safety properties (enforced here, pinned by tests):
- Only regular files named msg_*.txt DIRECTLY inside <corpus>/contexts/.
- No recursion, no symlink/junction following (audio/, sent_emails/,
  threads/, subdirectories, and odd names are structurally unreachable).
- retention_days <= 0 disables purging entirely.
- Failures degrade to counters; file CONTENT is never read or logged.
- Recovery behavior depends on the storage provider and is outside Wiska's
  guarantees.
"""

import logging
import os
import time

logger = logging.getLogger("wiska")

CONTEXT_FILE_PREFIX = "msg_"
CONTEXT_FILE_SUFFIX = ".txt"
# 0 = purging DISABLED (the default — deletion is opt-in, #108).
DEFAULT_RETENTION_DAYS = 0


def _parse_retention_days(value):
    """STRICT opt-in parse — returns an int or None (= disable).

    Malformed config must fail CLOSED, never open (#108 safety regression:
    int(True) == 1 enabled a one-day purge; 30.5 truncated to 30). Only a
    real int (bools excluded) or an integer-form string counts as the
    explicit human opt-in the standing rule requires.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        # isdecimal, not isdigit: superscripts like "²" pass isdigit but
        # raise in int() — isdecimal admits exactly what
        # int() accepts.
        if s.isdecimal() or (s.startswith("-") and s[1:].isdecimal()):
            return int(s)
    return None


def purge_expired_contexts(corpus_root, retention_days: int = DEFAULT_RETENTION_DAYS,
                           dry_run: bool = False, now: float | None = None) -> dict:
    """Delete expired context snapshots. Returns a stats dict; never raises.

    Age is judged by file mtime against `now` (defaults to time.time()).
    dry_run counts what WOULD be purged without deleting.
    """
    stats = {"enabled": False, "scanned": 0, "purged": 0,
             "kept": 0, "errors": 0, "dry_run": dry_run}
    # Safety regressions covered here:
    # - malformed retention values fail CLOSED via the strict parse
    #   (True/30.5 once enabled deletion), never raise
    # - falsy/relative roots must never resolve against the CWD
    #   (otherwise a relative directory could be targeted)
    parsed = _parse_retention_days(retention_days)
    if parsed is None:
        stats["errors"] += 1
        return stats
    retention_days = parsed
    stats["enabled"] = retention_days > 0
    if retention_days <= 0:
        return stats
    if corpus_root is None or not str(corpus_root).strip():
        stats["errors"] += 1
        return stats
    try:
        expanded = os.path.expanduser(str(corpus_root))
        if not os.path.isabs(expanded):
            stats["errors"] += 1
            return stats
        root = os.path.realpath(expanded)
        contexts_dir = os.path.join(root, "contexts")
        if not os.path.isdir(contexts_dir):
            return stats
        # A junction/symlink AT contexts/ redirects the scan outside the
        # corpus (a junction regression exercises this refusal path).
        # Canonical path must be unchanged by resolution, or we refuse.
        if os.path.realpath(contexts_dir) != contexts_dir:
            logger.warning("corpus retention: contexts/ is a link/junction — refusing to purge")
            stats["errors"] += 1
            return stats
        cutoff = (now if now is not None else time.time()) \
            - retention_days * 86400.0
        with os.scandir(contexts_dir) as entries:
            for entry in entries:
                try:
                    if not (entry.name.startswith(CONTEXT_FILE_PREFIX)
                            and entry.name.endswith(CONTEXT_FILE_SUFFIX)):
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    stats["scanned"] += 1
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                    if mtime < cutoff:
                        if not dry_run:
                            os.remove(entry.path)
                        stats["purged"] += 1
                    else:
                        stats["kept"] += 1
                except OSError:
                    stats["errors"] += 1
    except Exception as e:
        logger.debug("corpus retention: purge failed (non-fatal): %s", e)
        stats["errors"] += 1
    return stats


def run_startup_purge() -> dict | None:
    """Config-driven purge for the startup daemon thread. Logs counts only."""
    try:
        from utils import ConfigManager
        corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
        if not corpus_cfg.get('enabled', False):
            return None
        corpus_root = corpus_cfg.get('path', '~/wiska-corpus')
        days_raw = corpus_cfg.get('context_retention_days', DEFAULT_RETENTION_DAYS)
        parsed = _parse_retention_days(days_raw)
        if parsed is None:
            logger.info("corpus retention (#108): invalid context_retention_days=%r "
                        "— treating as disabled (deletion is strict opt-in)", days_raw)
            retention_days = DEFAULT_RETENTION_DAYS
        else:
            retention_days = parsed
        stats = purge_expired_contexts(corpus_root, retention_days)
        if not stats["enabled"]:
            logger.info("corpus retention (#88): disabled (context_retention_days=%s)",
                        days_raw)
        elif stats["purged"] or stats["errors"]:
            logger.info("corpus retention (#88): purged %d context snapshot(s) "
                        "older than %d days (%d kept, %d errors)",
                        stats["purged"], retention_days, stats["kept"],
                        stats["errors"])
        else:
            logger.info("corpus retention (#88): nothing to purge "
                        "(%d context snapshot(s), all within %d days)",
                        stats["kept"], retention_days)
        return stats
    except Exception as e:
        logger.debug("corpus retention startup failed (non-fatal): %s", e)
        return None
