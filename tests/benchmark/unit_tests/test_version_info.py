# -*- coding: utf-8 -*-
"""#113: the app version must be DERIVED from git and must never be able to
break startup or a dictation.

An old hardcoded constant could remain stale while the code changed. Deriving
it from git makes it truthful, but only if the derivation
is unconditionally safe: this runs on the startup path and inside the corpus
logger, so "no git binary", "no .git", "timeout", "nonzero exit" must all
degrade to a fallback string rather than raise.

Verifies:
  - get_version() returns a non-empty string starting with "v"
  - the no-git path (subprocess.run raising FileNotFoundError) yields the
    +nogit fallback, for version AND sha AND branch
  - pointing the repo-root seam at a non-repository directory raises nothing
  - a git call that times out or exits nonzero also degrades to the fallback
  - machines/<hostname>.json gains the four provenance fields, refreshed on
    re-registration, WITHOUT losing any pre-existing field

Startup-cost contracts (a 3 s timeout times three serial subprocesses is a 9 s
tray delay, so these are load-bearing, not cosmetic):
  - get_version() costs exactly ONE git subprocess, and it is the only one the
    synchronous startup path in main.py touches
  - sha + branch share a single lazy invocation
  - register_machine() never creates the corpus root

Run: python tests/benchmark/unit_tests/test_version_info.py
"""

import ast
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

_HAS_GIT = shutil.which("git") is not None
_HAS_CHECKOUT = (Path(__file__).resolve().parents[3] / ".git").exists()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

import version_info  # noqa: E402
from version_info import FALLBACK_VERSION  # noqa: E402

_FALLBACK = f"v{FALLBACK_VERSION}+nogit"


class _Seam:
    """Context manager that swaps version_info internals and restores them.

    Clears the lru_caches on entry AND exit so a test can never leak a faked
    version into another test (or into the real repo answer).
    """

    def __init__(self, repo_root=None, run=None):
        self._repo_root = repo_root
        self._run = run
        self._saved = {}

    def __enter__(self):
        self._saved["_repo_root"] = version_info._repo_root
        self._saved["run"] = subprocess.run
        if self._repo_root is not None:
            root = Path(self._repo_root)
            version_info._repo_root = lambda: root
        if self._run is not None:
            subprocess.run = self._run
        version_info.clear_caches()
        return self

    def __exit__(self, *exc):
        version_info._repo_root = self._saved["_repo_root"]
        subprocess.run = self._saved["run"]
        version_info.clear_caches()
        return False


def test_get_version_returns_v_prefixed_string():
    v = version_info.get_version()
    assert isinstance(v, str), f"expected str, got {type(v).__name__}"
    assert v, "get_version() returned an empty string"
    assert v.startswith("v"), f"version must start with 'v', got {v!r}"


def test_get_version_is_cached():
    """git is consulted once per process, not once per dictation."""
    version_info.clear_caches()
    first = version_info.get_version()
    calls = []
    original = subprocess.run

    def _counting_run(*a, **kw):
        calls.append(a)
        return original(*a, **kw)

    subprocess.run = _counting_run
    try:
        second = version_info.get_version()
    finally:
        subprocess.run = original
    assert second == first, f"cached call changed the answer: {first!r} -> {second!r}"
    assert not calls, f"cached get_version() still shelled out to git ({len(calls)}x)"


class _CountingRun:
    """Wraps the real subprocess.run and counts git invocations."""

    def __init__(self):
        self.calls = []
        self._original = subprocess.run

    def __call__(self, *a, **kw):
        self.calls.append(a[0] if a else kw.get("args"))
        return self._original(*a, **kw)

    def __enter__(self):
        version_info.clear_caches()
        subprocess.run = self
        return self

    def __exit__(self, *exc):
        subprocess.run = self._original
        version_info.clear_caches()
        return False


def test_startup_costs_at_most_one_git_subprocess():
    """get_version() is what the synchronous startup path blocks on. At most one
    subprocess — with a 3 s timeout that is a 3 s worst case, not 9 s."""
    with _CountingRun() as counter:
        version_info.get_version()
        assert len(counter.calls) <= 1, \
            f"get_version() spawned {len(counter.calls)} git subprocesses: {counter.calls}"
        if counter.calls:
            assert "describe" in counter.calls[0], counter.calls[0]


def test_sha_and_branch_share_one_lazy_invocation():
    """SHA and branch must cost ONE subprocess between them, resolved lazily."""
    if not _HAS_GIT or not _HAS_CHECKOUT:
        print("        SKIP (no git checkout or binary)")
        return
    with _CountingRun() as counter:
        sha = version_info.get_git_sha()
        branch = version_info.get_git_branch()
        assert len(counter.calls) == 1, \
            f"sha+branch spawned {len(counter.calls)} git subprocesses: {counter.calls}"
        # And the pair must be internally consistent / plausible.
        assert sha and len(sha) == 40, f"expected a full SHA, got {sha!r}"
        assert branch, "branch not resolved"
        # Repeat access is free.
        version_info.get_git_sha()
        version_info.get_git_branch()
        assert len(counter.calls) == 1, "cached sha/branch re-shelled out to git"


def _main_py_source():
    return (Path(__file__).resolve().parents[3] / "src" / "main.py").read_text(
        encoding="utf-8", errors="replace")


def _func_node(source: str, class_name: str, func_name: str) -> ast.FunctionDef:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == func_name:
                    return item
    raise AssertionError(f"{class_name}.{func_name} not found in main.py")


def _func_source(source: str, class_name: str, func_name: str) -> str:
    item = _func_node(source, class_name, func_name)
    return "\n".join(source.splitlines()[item.lineno - 1:item.end_lineno])


_VERSION_CALLS = ("get_version", "get_git_sha", "get_git_branch")

# The one method allowed to resolve SHA/branch: it IS the daemon thread body.
_PROVENANCE_METHOD = "_record_version_provenance"


def _calls_named(node: ast.AST, name: str) -> list:
    """Every ast.Call to `name` inside node — bare (`get_git_sha()`) AND
    module-qualified (`version_info.get_git_sha()`). Comments cannot match."""
    found = []
    for c in ast.walk(node):
        if not isinstance(c, ast.Call):
            continue
        f = c.func
        if getattr(f, "id", None) == name or getattr(f, "attr", None) == name:
            found.append(c)
    return found


def _calls_inside_try(func_node: ast.AST, name: str) -> set:
    """ids of calls to `name` that sit in the BODY of a try/except (not in a
    handler, where an exception would propagate anyway)."""
    guarded = set()
    for t in ast.walk(func_node):
        if isinstance(t, ast.Try) and t.handlers:
            for stmt in t.body:
                for c in _calls_named(stmt, name):
                    guarded.add(id(c))
    return guarded


def _class_methods(source: str, class_name: str) -> list:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return [i for i in node.body if isinstance(i, ast.FunctionDef)]
    raise AssertionError(f"class {class_name} not found in main.py")


def test_main_startup_path_blocks_on_version_only():
    """Structural guard: the synchronous startup path may reference get_version
    and nothing else from version_info — SHA/branch resolution belongs on the
    background thread. Pins the contract against a well-meaning future edit."""
    src = _main_py_source()
    init_node = _func_node(src, "WiskaApp", "__init__")

    assert _calls_named(init_node, "get_version"), "startup no longer logs the running version"
    for lazy in ("get_git_sha", "get_git_branch"):
        assert not _calls_named(init_node, lazy), \
            f"{lazy}() is back on the synchronous startup path — that is a second blocking git call"

    # And it must be guarded: an ImportError here would kill a headless
    # pythonw launch with no console to show the traceback.
    guarded = any(
        _calls_named(t, "get_version")
        for t in ast.walk(init_node)
        if isinstance(t, ast.Try) and t.handlers
    )
    assert guarded, "startup version banner is not inside a try/except"


def test_every_version_call_in_main_is_guarded():
    """EVERY version_info call in the app class must be inside a try/except, or
    live on the provenance daemon thread. A failed import is not cached in
    sys.modules, so an unguarded second call site re-raises even when the first
    one swallowed the failure — and under pythonw that is a silent death with
    no console to show the traceback."""
    src = _main_py_source()
    unguarded = []
    seen = 0
    for method in _class_methods(src, "WiskaApp"):
        for target in _VERSION_CALLS:
            calls = _calls_named(method, target)
            if not calls:
                continue
            guarded_ids = _calls_inside_try(method, target)
            for c in calls:
                seen += 1
                if id(c) in guarded_ids or method.name == _PROVENANCE_METHOD:
                    continue
                unguarded.append(f"{method.name}():{c.lineno} -> {target}()")
    assert seen, "no version_info calls found in WiskaApp — test is not looking at the app"
    assert not unguarded, "unguarded version_info call sites: " + "; ".join(unguarded)


def test_provenance_runs_on_a_daemon_thread():
    """Structural, not textual: a comment mentioning daemon=True must not pass."""
    src = _main_py_source()
    run_node = _func_node(src, "WiskaApp", "run")

    thread_calls = [c for c in ast.walk(run_node)
                    if isinstance(c, ast.Call) and getattr(c.func, "attr", None) == "Thread"]
    assert thread_calls, "run() starts no Thread(...)"

    ok = False
    for c in thread_calls:
        kw = {k.arg: k.value for k in c.keywords}
        target = kw.get("target")
        is_prov = isinstance(target, ast.Attribute) and target.attr == _PROVENANCE_METHOD
        daemon = kw.get("daemon")
        is_daemon = isinstance(daemon, ast.Constant) and daemon.value is True
        if is_prov and is_daemon:
            ok = True
    assert ok, f"no Thread(target=self.{_PROVENANCE_METHOD}, daemon=True) in run()"

    prov = _func_node(src, "WiskaApp", _PROVENANCE_METHOD)
    assert _calls_named(prov, "register_machine"), \
        "machine registration is not on the background thread"


def test_no_git_binary_falls_back():
    """No git on PATH -> FileNotFoundError -> fallback, never an exception."""

    def _no_git(*a, **kw):
        raise FileNotFoundError("git")

    with _Seam(run=_no_git):
        assert version_info.get_version() == _FALLBACK, version_info.get_version()
        assert version_info.get_git_sha() is None
        assert version_info.get_git_branch() is None


def test_git_timeout_falls_back():
    def _timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="git", timeout=3)

    with _Seam(run=_timeout):
        assert version_info.get_version() == _FALLBACK
        assert version_info.get_git_sha() is None


def test_nonzero_exit_falls_back():
    class _Proc:
        returncode = 128
        stdout = ""
        stderr = "fatal: not a git repository"

    with _Seam(run=lambda *a, **kw: _Proc()):
        assert version_info.get_version() == _FALLBACK
        assert version_info.get_git_branch() is None


def test_non_repo_root_never_raises():
    """Point the repo-root seam at a temp dir with no .git — must degrade quietly."""
    with tempfile.TemporaryDirectory() as td:
        with _Seam(repo_root=td):
            v = version_info.get_version()
            assert v == _FALLBACK, f"expected {_FALLBACK!r}, got {v!r}"
            assert version_info.get_git_sha() is None
            assert version_info.get_git_branch() is None


def test_missing_repo_root_never_raises():
    """Even a repo root that does not exist at all must not raise."""
    ghost = os.path.join(tempfile.gettempdir(), "wiska_no_such_dir_113")
    with _Seam(repo_root=ghost):
        assert version_info.get_version() == _FALLBACK


def test_untagged_repo_keeps_v_prefix():
    """`git describe --always` returns a bare SHA when no tag is reachable;
    the version string must still be v-prefixed and still carry the SHA."""

    class _Proc:
        returncode = 0
        stdout = "abcdef0\n"
        stderr = ""

    with tempfile.TemporaryDirectory() as td:
        (Path(td) / ".git").mkdir()
        with _Seam(repo_root=td, run=lambda *a, **kw: _Proc()):
            v = version_info.get_version()
            assert v.startswith("v"), v
            assert "abcdef0" in v, v


def test_dirty_tree_is_visible():
    class _Proc:
        returncode = 0
        stdout = "v1.0.1-17-gabcdef0-dirty\n"
        stderr = ""

    with tempfile.TemporaryDirectory() as td:
        (Path(td) / ".git").mkdir()
        with _Seam(repo_root=td, run=lambda *a, **kw: _Proc()):
            assert version_info.get_version() == "v1.0.1-17-gabcdef0-dirty"


def test_machines_json_gains_version_fields():
    """machines/<hostname>.json must carry the four provenance fields, refresh
    them on re-registration, and preserve everything already in the file."""
    from corpus_logger import register_machine

    with tempfile.TemporaryDirectory() as td:
        register_machine(td)

        hostname = socket.gethostname()
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in hostname)
        path = Path(td) / "machines" / f"{safe}.json"
        assert path.exists(), f"machine entry not written: {path}"

        entry = json.loads(path.read_text(encoding="utf-8"))
        for field in ("wiska_version", "localwisper_version", "git_sha", "git_branch", "version_updated_at"):
            assert field in entry, f"missing provenance field: {field}"
        assert entry["wiska_version"].startswith("v"), entry["wiska_version"]
        assert entry["version_updated_at"].startswith("20"), entry["version_updated_at"]
        # Pre-existing machine fields must survive the addition.
        for field in ("hostname", "os", "python_version", "first_seen", "last_seen"):
            assert field in entry, f"lost pre-existing field: {field}"
        assert entry["hostname"] == hostname

        # Simulate an older entry that predates #113 plus a hand-added field,
        # then re-register: existing data preserved, provenance (re)written.
        entry_v0 = dict(entry)
        for field in ("wiska_version", "localwisper_version", "git_sha", "git_branch", "version_updated_at"):
            entry_v0.pop(field)
        entry_v0["custom_note"] = "do not lose me"
        first_seen = entry_v0["first_seen"]
        path.write_text(json.dumps(entry_v0, ensure_ascii=False, indent=2), encoding="utf-8")

        register_machine(td)
        refreshed = json.loads(path.read_text(encoding="utf-8"))
        assert refreshed["custom_note"] == "do not lose me", "existing field clobbered"
        assert refreshed["first_seen"] == first_seen, "first_seen not preserved"
        for field in ("wiska_version", "localwisper_version", "git_sha", "git_branch", "version_updated_at"):
            assert field in refreshed, f"provenance not refreshed on update: {field}"


def test_sidecar_records_derived_version():
    """The sidecar must record the derived string, not the stale constant."""
    import numpy as np
    from corpus_logger import DictationRecord, save_dictation

    with tempfile.TemporaryDirectory() as td:
        n = 16000
        audio = (0.2 * np.sin(2 * np.pi * 440 * np.linspace(0, 1, n))) * 32767
        rec = DictationRecord(
            audio=audio.astype(np.int16), sample_rate=16000, duration_s=1.0,
            parakeet_raw="hello", fuzzy_corrected="hello", pipeline_final="hello",
        )
        path = save_dictation(td, rec, git_commit="testcommit")
        assert path is not None, "save_dictation returned None"

        sidecars = list((Path(td) / "audio" / socket.gethostname()).glob("*.json"))
        assert len(sidecars) == 1, f"expected 1 sidecar, got {len(sidecars)}"
        sidecar = json.loads(sidecars[0].read_text(encoding="utf-8"))
        recorded = sidecar["machine"]["wiska_version"]
        assert sidecar["machine"]["localwisper_version"] == recorded
        assert recorded == version_info.get_version(), \
            f"sidecar version {recorded!r} != derived {version_info.get_version()!r}"
        assert recorded != "0.8.0", "sidecar still records the stale hardcoded constant"


def _machine_entry_path(corpus_root) -> Path:
    hostname = socket.gethostname()
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in hostname)
    return Path(corpus_root) / "machines" / f"{safe}.json"


def test_interrupted_write_leaves_machine_entry_intact():
    """A daemon thread hard-killed at interpreter exit must not be able to
    truncate machines/<hostname>.json. A corrupt file lands in the regeneration
    path, which stamps a fresh first_seen — permanently destroying the true
    origin date on a corpus that exists precisely to preserve history."""
    from corpus_logger import register_machine

    with tempfile.TemporaryDirectory() as td:
        assert register_machine(td) is True
        path = _machine_entry_path(td)
        original = path.read_text(encoding="utf-8")
        first_seen = json.loads(original)["first_seen"]

        # Die between the temp-file write and the rename.
        real_replace = os.replace

        def _boom(src, dst):
            raise OSError("simulated interpreter death before rename")

        os.replace = _boom
        try:
            register_machine(td)  # strictly additive: must not raise
        finally:
            os.replace = real_replace

        after = path.read_text(encoding="utf-8")
        assert after == original, "interrupted write modified the machine entry"
        json.loads(after)  # still parseable — no truncation
        leftovers = [p.name for p in path.parent.glob("*.tmp")]
        assert not leftovers, f"temp files left behind: {leftovers}"

        # And the recovery path never invents a new origin date.
        register_machine(td)
        assert json.loads(path.read_text(encoding="utf-8"))["first_seen"] == first_seen, \
            "first_seen regenerated after a failed write"


def test_corrupt_machine_entry_is_regenerated():
    """The other half of the contract: a genuinely unparseable file IS replaced
    (otherwise the machine would never register again), and the replacement is
    a complete, valid entry with the provenance fields."""
    from corpus_logger import register_machine

    with tempfile.TemporaryDirectory() as td:
        assert register_machine(td) is True
        path = _machine_entry_path(td)
        path.write_text('{"hostname": "trunca', encoding="utf-8")  # truncated JSON

        assert register_machine(td) is True
        entry = json.loads(path.read_text(encoding="utf-8"))  # must parse again
        for field in ("hostname", "first_seen", "last_seen",
                      "wiska_version", "localwisper_version", "git_sha", "git_branch", "version_updated_at"):
            assert field in entry, f"regenerated entry missing {field}"


def test_register_machine_never_creates_the_corpus_root():
    """A missing corpus root means the configured path is wrong for this machine
    or has not been mounted. Conjuring an empty decoy corpus tree there would
    be worse than recording nothing."""
    from corpus_logger import register_machine

    with tempfile.TemporaryDirectory() as td:
        ghost = os.path.join(td, "not_synced_here", "Wiska-corpus")
        wrote = register_machine(ghost)
        assert wrote is False, "register_machine claimed it wrote to a missing root"
        assert not os.path.exists(ghost), f"register_machine created {ghost}"
        assert not os.path.exists(os.path.dirname(ghost)), "register_machine created parent dirs"
        assert os.listdir(td) == [], f"register_machine left debris: {os.listdir(td)}"


def test_git_commit_agrees_with_git_sha():
    """The sidecar's git_commit and machines.json's git_sha must never disagree
    — the old .git/HEAD file reader silently returned '' inside a worktree."""
    if not _HAS_GIT:
        print("        SKIP (no git binary on PATH)")
        return
    import corpus_logger

    sha = version_info.get_git_sha()
    if not sha:
        print("        SKIP (not a git checkout)")
        return
    commit = corpus_logger._get_git_commit()
    assert commit == sha[:7], f"git_commit {commit!r} != git_sha[:7] {sha[:7]!r}"
    # GIT_COMMIT is what result_thread stamps onto every sidecar.
    assert corpus_logger.GIT_COMMIT == sha[:7], \
        f"GIT_COMMIT {corpus_logger.GIT_COMMIT!r} != git_sha[:7] {sha[:7]!r}"


def test_single_authoritative_fallback_constant():
    """Product and legacy aliases must share the one true fallback constant."""
    import corpus_logger
    assert corpus_logger.WISKA_VERSION == FALLBACK_VERSION, (
        "two fallback constants have drifted apart: "
        f"{corpus_logger.WISKA_VERSION!r} vs {FALLBACK_VERSION!r}"
    )
    assert corpus_logger.LOCALWISPER_VERSION == corpus_logger.WISKA_VERSION


def _run_all():
    import inspect
    this_module = sys.modules[__name__]
    tests = [(name, fn) for name, fn in inspect.getmembers(this_module)
             if name.startswith("test_") and callable(fn)]
    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({len(tests)} total)")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
