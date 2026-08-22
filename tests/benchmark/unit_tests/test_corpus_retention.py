# -*- coding: utf-8 -*-
"""#88: the retention purge must delete EXACTLY expired contexts/msg_*.txt
files and be structurally unable to touch anything else — sent_emails/ is
ground truth, audio/ is the corpus itself, and subdirectories/symlinks/
odd names must all survive every run."""
import os
import sys
import tempfile
import time
import shutil
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from corpus_retention import purge_expired_contexts, DEFAULT_RETENTION_DAYS  # noqa: E402

DAY = 86400.0


def _make_tree():
    root = os.path.join(tempfile.gettempdir(), f"ret_test_{uuid.uuid4().hex}")
    now = time.time()

    def _write(rel, age_days):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("snapshot body")
        stamp = now - age_days * DAY
        os.utime(path, (stamp, stamp))
        return path

    old_ctx = _write("contexts/msg_aaaa1111.txt", 40)
    fresh_ctx = _write("contexts/msg_bbbb2222.txt", 5)
    decoy_name = _write("contexts/notes.txt", 40)          # wrong name
    decoy_nested = _write("contexts/sub/msg_cccc3333.txt", 40)  # nested — no recursion
    sent = _write("sent_emails/2030-01-02_mail.json", 40)  # synthetic ground truth
    audio = _write("audio/host/2030-01-02.json", 40)       # synthetic corpus item
    ctx_dirname = os.path.join(root, "contexts", "msg_dddd4444.txt")
    # A DIRECTORY named like a context file must survive (is_file gate).
    os.makedirs(ctx_dirname, exist_ok=True)
    return root, now, {
        "old_ctx": old_ctx, "fresh_ctx": fresh_ctx, "decoy_name": decoy_name,
        "decoy_nested": decoy_nested, "sent": sent, "audio": audio,
        "ctx_dirname": ctx_dirname,
    }


def test_purges_only_expired_direct_msg_files():
    root, now, paths = _make_tree()
    try:
        stats = purge_expired_contexts(root, retention_days=30, now=now)
        assert stats == {"enabled": True, "scanned": 2, "purged": 1,
                         "kept": 1, "errors": 0, "dry_run": False}, stats
        assert not os.path.exists(paths["old_ctx"])
        for key in ("fresh_ctx", "decoy_name", "decoy_nested", "sent",
                    "audio", "ctx_dirname"):
            assert os.path.exists(paths[key]), f"{key} must survive"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_dry_run_counts_without_deleting():
    root, now, paths = _make_tree()
    try:
        stats = purge_expired_contexts(root, retention_days=30, dry_run=True, now=now)
        assert stats["purged"] == 1 and stats["dry_run"] is True
        assert os.path.exists(paths["old_ctx"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_zero_or_negative_days_disables():
    root, now, paths = _make_tree()
    try:
        for days in (0, -5):
            stats = purge_expired_contexts(root, retention_days=days, now=now)
            assert stats["enabled"] is False and stats["purged"] == 0
        assert os.path.exists(paths["old_ctx"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_boundary_is_strictly_older_than_cutoff():
    root, now, _ = _make_tree()
    try:
        exact = os.path.join(root, "contexts", "msg_eeee5555.txt")
        with open(exact, "w") as f:
            f.write("x")
        stamp = now - 30 * DAY  # exactly at cutoff -> kept (mtime < cutoff purges)
        os.utime(exact, (stamp, stamp))
        purge_expired_contexts(root, retention_days=30, now=now)
        assert os.path.exists(exact)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_missing_or_invalid_root_is_safe():
    stats = purge_expired_contexts(
        os.path.join(tempfile.gettempdir(), f"missing_{uuid.uuid4().hex}"),
        retention_days=30)
    assert stats["purged"] == 0 and stats["errors"] == 0
    stats = purge_expired_contexts(None, retention_days=30)
    assert stats["purged"] == 0


def test_falsy_or_relative_roots_never_touch_cwd():
    """Safety regression: a missing root must never resolve through the CWD.
    Falsy and relative roots must refuse with an error count, leaving any
    coincidentally-named CWD files alone."""
    scratch = os.path.join(tempfile.gettempdir(), f"ret_cwd_{uuid.uuid4().hex}")
    bait_none = os.path.join(scratch, "None", "contexts", "msg_none1111.txt")
    bait_rel = os.path.join(scratch, "contexts", "msg_rel22222.txt")
    os.makedirs(os.path.dirname(bait_none), exist_ok=True)
    os.makedirs(os.path.dirname(bait_rel), exist_ok=True)
    old = time.time() - 40 * DAY
    for p in (bait_none, bait_rel):
        with open(p, "w") as f:
            f.write("bait")
        os.utime(p, (old, old))
    cwd = os.getcwd()
    try:
        os.chdir(scratch)
        for bad_root in (None, "", "   ", "relative/corpus"):
            stats = purge_expired_contexts(bad_root, retention_days=30)
            assert stats["purged"] == 0 and stats["errors"] == 1, (bad_root, stats)
        assert os.path.exists(bait_none)
        assert os.path.exists(bait_rel)
    finally:
        os.chdir(cwd)
        shutil.rmtree(scratch, ignore_errors=True)


def test_contexts_junction_refused():
    """Safety regression: a junction at contexts/ must not redirect the purge
    outside the corpus root. Resolution-changing contexts/ must refuse."""
    try:
        import _winapi
    except ImportError:
        print("  (skip: _winapi unavailable)")
        return
    root = os.path.join(tempfile.gettempdir(), f"ret_junc_{uuid.uuid4().hex}")
    target = os.path.join(tempfile.gettempdir(), f"ret_target_{uuid.uuid4().hex}")
    victim = os.path.join(target, "msg_victim99.txt")
    os.makedirs(root, exist_ok=True)
    os.makedirs(target, exist_ok=True)
    with open(victim, "w") as f:
        f.write("must survive")
    old = time.time() - 40 * DAY
    os.utime(victim, (old, old))
    try:
        _winapi.CreateJunction(target, os.path.join(root, "contexts"))
        stats = purge_expired_contexts(root, retention_days=30)
        assert stats["purged"] == 0 and stats["errors"] == 1, stats
        assert os.path.exists(victim), "junction target must never be purged"
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(target, ignore_errors=True)


def test_malformed_retention_values_fail_closed():
    """#108 safety regression: int(True) == 1 could enable a one-day purge and
    30.5 truncated to 30. Malformed values must DISABLE, never enable —
    only real ints (bools excluded) or integer-form strings opt in."""
    root, now, paths = _make_tree()
    try:
        for bad in ("garbage", None, object(), float("inf"), float("-inf"),
                    True, False, 30.5, "30.5", 1.0, "true", "", "²", "-²"):
            stats = purge_expired_contexts(root, retention_days=bad, now=now)
            assert stats["enabled"] is False and stats["errors"] == 1, (bad, stats)
            assert stats["purged"] == 0, bad
        assert os.path.exists(paths["old_ctx"])
        # Real opt-ins still work.
        for good in (30, "30"):
            stats = purge_expired_contexts(
                os.path.join(tempfile.gettempdir(), f"missing_{uuid.uuid4().hex}"),
                retention_days=good)
            assert stats["enabled"] is True, good
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_startup_path_fails_closed_on_malformed_config():
    """#108 safety regression (startup path): a config carrying true/30.5
    must not purge. Stubs ConfigManager so run_startup_purge sees the
    malformed value against a real fixture tree."""
    import types
    root, now, paths = _make_tree()
    fake_utils = types.ModuleType("utils")

    class _FakeCM:
        section = {}

        @staticmethod
        def get_config_section(name):
            return _FakeCM.section

    fake_utils.ConfigManager = _FakeCM
    saved = sys.modules.get("utils")
    sys.modules["utils"] = fake_utils
    try:
        import corpus_retention
        for bad in (True, 30.5, "30.5", "garbage"):
            _FakeCM.section = {"enabled": True, "path": root,
                              "context_retention_days": bad}
            stats = corpus_retention.run_startup_purge()
            assert stats is not None and stats["enabled"] is False, (bad, stats)
        assert os.path.exists(paths["old_ctx"]), "malformed config must never purge"
        # Explicit int still opts in through the startup path.
        _FakeCM.section = {"enabled": True, "path": root,
                          "context_retention_days": 30}
        stats = corpus_retention.run_startup_purge()
        assert stats["enabled"] is True and stats["purged"] == 1
    finally:
        if saved is not None:
            sys.modules["utils"] = saved
        else:
            sys.modules.pop("utils", None)
        shutil.rmtree(root, ignore_errors=True)


def test_context_for_corpus_persists_only_pure_outlook():
    """Safety regression: contexts/ is documented as email bodies, so
    only capture_source == 'outlook_com' may persist; focused text, window
    walks, hybrids, and unknown sources are runtime-only."""
    from types import SimpleNamespace
    from result_thread import _context_for_corpus

    def ctx(source):
        return SimpleNamespace(capture_source=source,
                               nearby_text="PRIVATE CONTROL TEXT",
                               corpus_proper_nouns=["Sanna"])

    text, nouns = _context_for_corpus(ctx("outlook_com"), ["fallback"])
    assert text == "PRIVATE CONTROL TEXT" and nouns == ["Sanna"]
    for source in ("focused", "window_walk", "outlook_com+focused",
                   "outlook_com+window_walk", "", "anything_else"):
        text, nouns = _context_for_corpus(ctx(source), ["fallback"])
        assert (text, nouns) == ("", []), source
    assert _context_for_corpus(None, ["x"]) == ("", [])


def test_default_retention_is_off():
    """#108 standing rule: deletion features ship DISABLED — the default
    must purge nothing, ever, until a human opts in."""
    assert DEFAULT_RETENTION_DAYS == 0
    root, now, paths = _make_tree()
    try:
        stats = purge_expired_contexts(root, now=now)  # default arg
        assert stats["enabled"] is False and stats["purged"] == 0
        assert os.path.exists(paths["old_ctx"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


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
        except Exception as e:
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({passed + failed} total)")
    return failed == 0


if __name__ == "__main__":
    sys.exit(0 if _run_all() else 1)
