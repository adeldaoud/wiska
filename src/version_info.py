"""Version provenance — the running version is DERIVED from git, never hand-bumped (#113).

Why: a hand-maintained constant can remain stale while the code changes, making
the tray, sidecars, and installations report the same version for different
builds. Deriving the value avoids manual bump omissions and merge noise.

`git describe --tags --always --dirty` is monotonic, automatic, merge-free and
always truthful: it encodes the last release tag, the number of commits since it,
the exact short SHA, and whether the working tree has uncommitted edits
(e.g. `v1.0.1-17-gabcdef0-dirty`). Tags therefore mark meaningful releases only —
between-tag builds label themselves.

Safety contract (this module runs on the app's startup path):
  * never raises — every failure mode returns the fallback;
  * never blocks longer than ``_GIT_TIMEOUT_S`` seconds;
  * never flashes a console window on Windows (CREATE_NO_WINDOW);
  * resolves the repo root from ``__file__``, NOT the process cwd (the app is
    launched from a .bat whose cwd is arbitrary);
  * caches — git is consulted once per process, not once per dictation.

Startup cost budget: the whole module costs AT MOST two git subprocesses per
process, and the synchronous startup path pays for at most ONE of them.
``get_version()`` is the only call the tray needs, so it is the only one the
main thread blocks on (<= 3 s worst case). SHA and branch resolve lazily and
share a single ``git rev-parse HEAD --abbrev-ref HEAD`` invocation; main.py
warms them on a background daemon thread. Three serial subprocesses on the
startup path would have meant a 9 s worst case before the tray icon exists.

FALLBACK_VERSION is the single authoritative hardcoded version in the codebase.
``corpus_logger.WISKA_VERSION`` is the product alias. The historical
``corpus_logger.LOCALWISPER_VERSION`` name remains only for consumers of old
corpus records.
"""

from __future__ import annotations

import re
import subprocess
from functools import lru_cache
from pathlib import Path

# The ONLY hardcoded version constant in the codebase. Used solely when git
# cannot answer (no git binary, no .git, timeout, nonzero exit).
FALLBACK_VERSION = "1.5.0"

# Hard ceiling on the startup cost of asking git. Cloud-synced checkouts and
# cold filesystem caches make Windows git calls occasionally slow; a stale
# version string is infinitely preferable to a delayed tray icon.
_GIT_TIMEOUT_S = 3

# Windows-only flag; 0 elsewhere (a nonzero creationflags on POSIX raises).
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# `git describe --always` falls back to a bare abbreviated SHA when no tag is
# reachable. Detect that so the returned string still carries a version prefix.
_BARE_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}(-dirty)?$")


def _repo_root() -> Path:
    """Repo root derived from this file's location (src/ -> repo root).

    Deliberately NOT the process cwd: Wiska is launched from desktop
    shortcuts and .bat files whose cwd is unrelated to the checkout, and a
    git call in the wrong directory would silently describe the wrong repo.

    This is the test seam — monkeypatch it to point the module at a
    non-repository directory.
    """
    return Path(__file__).resolve().parent.parent


def _run_git(*args: str) -> str | None:
    """Run a read-only git command in the repo root. Returns stripped stdout,
    or None on ANY failure. Never raises."""
    try:
        root = _repo_root()
        # A plain checkout has a .git directory; a linked worktree has a .git
        # FILE pointing at the main repo — exists() accepts both. Without this
        # guard git would walk up parent directories and could describe some
        # unrelated enclosing repository.
        if not (root / ".git").exists():
            return None
    except Exception:
        return None

    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            shell=False,
            stdin=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        # FileNotFoundError (no git on PATH), TimeoutExpired, OSError, ...
        return None

    if proc.returncode != 0:
        return None
    out = (proc.stdout or "").strip()
    return out or None


@lru_cache(maxsize=1)
def get_version() -> str:
    """Git-derived version string, e.g. ``v1.0.1-17-gabcdef0`` (cached).

    Always non-empty and always starts with "v". Falls back to
    ``v<FALLBACK_VERSION>+nogit`` when git cannot answer.
    """
    described = _run_git("describe", "--tags", "--always", "--dirty")
    if not described:
        return f"v{FALLBACK_VERSION}+nogit"
    if _BARE_SHA_RE.match(described):
        # No reachable tag — keep the "v" invariant, keep the SHA.
        return f"v{FALLBACK_VERSION}+{described}"
    if described[:1] not in ("v", "V"):
        # Tag without the conventional "v" prefix (e.g. "1.2.0-3-gabc1234").
        return f"v{described}"
    return described


@lru_cache(maxsize=1)
def _resolve_head() -> tuple:
    """(full_sha, branch) from ONE git invocation, or (None, None) — cached.

    Flag order matters: `git rev-parse HEAD --abbrev-ref HEAD` prints the full
    SHA first (before --abbrev-ref takes effect) and the branch second. Putting
    --abbrev-ref first would print the branch name twice. One subprocess instead
    of two also guarantees the pair is internally consistent.
    """
    out = _run_git("rev-parse", "HEAD", "--abbrev-ref", "HEAD")
    if not out:
        return (None, None)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if len(lines) < 2:
        return (lines[0] if lines else None, None)
    return (lines[0], lines[1])


def get_git_sha() -> str | None:
    """Full commit SHA of HEAD, or None if git cannot answer.

    Lazy: NOT resolved on the synchronous startup path. Shares one subprocess
    with get_git_branch(); cached via _resolve_head().
    """
    return _resolve_head()[0]


def get_git_branch() -> str | None:
    """Current branch name ("HEAD" when detached), or None. Lazy; see get_git_sha()."""
    return _resolve_head()[1]


def clear_caches() -> None:
    """Drop the cached answers. For tests only — the app resolves once."""
    get_version.cache_clear()
    _resolve_head.cache_clear()


if __name__ == "__main__":  # manual check: python src/version_info.py
    print(f"version : {get_version()}")
    print(f"sha     : {get_git_sha()}")
    print(f"branch  : {get_git_branch()}")
