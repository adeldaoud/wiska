"""Offline tests for generalized application context capture (#104).

Run: python tests/benchmark/unit_tests/test_context_capture.py
"""

import sys
import time
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))

import context_agent
import vocabulary_onboarding
from context_agent import (
    ContentCapture,
    WalkBounds,
    _normalized_walk_bounds,
    capture_application_context,
    capture_outlook_item,
    walk_uia_tree,
)


class FakeCollection:
    def __init__(self, values, broken_indexes=()):
        self._values = list(values)
        self._broken_indexes = set(broken_indexes)

    @property
    def Count(self):
        return len(self._values)

    def Item(self, index):
        if index in self._broken_indexes:
            raise RuntimeError("stale recipient")
        return self._values[index - 1]


class FakeAddressEntry:
    def __init__(self, name):
        self.Name = name


class FakeRecipient:
    def __init__(self, name, recipient_type, address_entry_name=""):
        self.Name = name
        self.Type = recipient_type
        self.AddressEntry = FakeAddressEntry(address_entry_name)


class BrokenTypeRecipient:
    Name = "Must Not Escape"

    @property
    def Type(self):
        raise RuntimeError("recipient type unavailable")


class FakeMailItem:
    Class = context_agent.OL_CLASS_MAIL

    def __init__(self, *, subject="", body="", sender_name="",
                 sender_addr="", recipients=(), broken_indexes=()):
        self.Subject = subject
        self.Body = body
        self.SenderName = sender_name
        self.SenderEmailAddress = sender_addr
        self.Recipients = FakeCollection(recipients, broken_indexes)


class FakeValuePattern:
    def __init__(self, value):
        self.Value = value


class FakeDocumentRange:
    def __init__(self, text):
        self._text = text

    def GetText(self, max_chars):
        return self._text[:max_chars]


class FakeTextPattern:
    def __init__(self, text):
        self.DocumentRange = FakeDocumentRange(text)


class FakeControl:
    def __init__(self, name="", *, value="", text="", children=(),
                 offscreen=False, password=False, child_delay=0.0):
        self.Name = name
        self.IsOffscreen = offscreen
        self.IsPassword = password
        self._value = value
        self._text = text
        self._children = list(children)
        self._child_delay = child_delay

    def GetValuePattern(self):
        return FakeValuePattern(self._value) if self._value else None

    def GetTextPattern(self):
        return FakeTextPattern(self._text) if self._text else None

    def GetChildren(self):
        if self._child_delay:
            time.sleep(self._child_delay)
        return list(self._children)


def _walk(root, **overrides):
    values = {
        "max_depth": 8,
        "max_nodes": 600,
        "max_chars": 3000,
        "budget_ms": 45,
    }
    values.update(overrides)
    return walk_uia_tree(
        lambda: root,
        WalkBounds(**values),
        initialize_com=False,
    )


def test_one_blocking_uia_worker_cannot_starve_the_next_walk():
    blocked = FakeControl("Blocked root", child_delay=0.25)
    started = time.perf_counter()
    result = _walk(blocked, budget_ms=15)
    elapsed_ms = (time.perf_counter() - started) * 1000

    assert elapsed_ms <= 100, f"blocked walk took {elapsed_ms:.1f} ms"
    assert result.timed_out, result
    assert result.limit_reason == "time", result
    assert "Blocked root" in result.text  # partial result survives

    # The timed-out worker still owns its permit, but the second independently
    # accounted worker must remain available to the next dictation.
    next_started = time.perf_counter()
    available = _walk(FakeControl("Next dictation"), budget_ms=15)
    next_elapsed_ms = (time.perf_counter() - next_started) * 1000
    assert available.text == "Next dictation", available
    assert not available.skipped_busy, available
    assert available.worker_slot != result.worker_slot, (result, available)
    assert next_elapsed_ms < 100, f"second walk took {next_elapsed_ms:.1f} ms"

    # Let the fake blocking call return so later tests see both healthy slots.
    time.sleep(0.30)
    recovered = _walk(FakeControl("Recovered"), budget_ms=30)
    assert recovered.text == "Recovered", recovered


def test_last_good_snapshot_keeps_capture_available_when_both_workers_wedge():
    hwnd = 4242
    with context_agent._uia_cache_lock:
        context_agent._uia_last_good.clear()

    primed = context_agent.capture_window_walk(
        hwnd,
        WalkBounds(max_chars=200, budget_ms=20),
        root_factory=lambda: FakeControl("Last good text"),
        initialize_com=False,
    )
    assert primed.text == "Last good text", primed
    assert not primed.walk.served_from_cache, primed.walk

    # Empty roots block inside GetChildren, occupying both worker permits past
    # their caller deadlines. Each timeout and the subsequent busy call must
    # still return the age-capped per-window snapshot.
    first = context_agent.capture_window_walk(
        hwnd,
        WalkBounds(max_chars=200, budget_ms=15),
        root_factory=lambda: FakeControl(child_delay=0.25),
        initialize_com=False,
    )
    second = context_agent.capture_window_walk(
        hwnd,
        WalkBounds(max_chars=200, budget_ms=15),
        root_factory=lambda: FakeControl(child_delay=0.25),
        initialize_com=False,
    )
    busy_started = time.perf_counter()
    cached = context_agent.capture_window_walk(
        hwnd,
        WalkBounds(max_chars=200, budget_ms=15),
        root_factory=lambda: FakeControl("must not run"),
        initialize_com=False,
    )
    busy_elapsed_ms = (time.perf_counter() - busy_started) * 1000

    assert first.walk.served_from_cache and first.text == "Last good text", first
    assert second.walk.served_from_cache and second.text == "Last good text", second
    assert cached.walk.served_from_cache and cached.text == "Last good text", cached
    assert cached.walk.limit_reason == "cache_busy", cached.walk
    assert not cached.walk.skipped_busy, cached.walk
    assert busy_elapsed_ms < 20, f"cached busy fallback took {busy_elapsed_ms:.1f} ms"

    # No snapshot from another HWND may cross the isolation boundary.
    uncached = context_agent.capture_window_walk(
        hwnd + 1,
        WalkBounds(max_chars=200, budget_ms=15),
        root_factory=lambda: FakeControl("must not run"),
        initialize_com=False,
    )
    assert not uncached.text, uncached
    assert uncached.walk.skipped_busy, uncached.walk

    time.sleep(0.30)
    with context_agent._uia_cache_lock:
        context_agent._uia_last_good.clear()


def test_last_good_snapshot_expires_without_refreshing_on_cache_hits():
    hwnd = 4343
    now = time.monotonic()
    with context_agent._uia_cache_lock:
        context_agent._uia_last_good.clear()
        context_agent._uia_last_good[hwnd] = context_agent._CachedWindowWalk(
            captured_at=now - context_agent._UIA_CACHE_MAX_AGE_S - 1.0,
            text="Expired private text",
            fragments=("Expired private text",),
            nodes_visited=1,
            deepest_level=0,
        )
    attempted = context_agent.WindowWalkResult(
        limit_reason="busy", skipped_busy=True)
    assert context_agent._cached_window_walk(hwnd, attempted, now) is None
    with context_agent._uia_cache_lock:
        assert hwnd not in context_agent._uia_last_good


def test_timed_out_background_fill_cannot_regress_fuller_snapshot():
    hwnd = 4393
    now = time.monotonic()
    with context_agent._uia_cache_lock:
        context_agent._uia_last_good.clear()
    context_agent._remember_window_walk(
        hwnd,
        context_agent.WindowWalkResult(
            text="complete snapshot", fragments=["complete snapshot"]),
        now,
    )
    context_agent._remember_window_walk(
        hwnd,
        context_agent.WindowWalkResult(
            text="short", fragments=["short"], timed_out=True),
        now + 1.0,
    )
    with context_agent._uia_cache_lock:
        assert context_agent._uia_last_good[hwnd].text == "complete snapshot"

    # A naturally completed smaller window is a real state change, not a
    # partial regression, and therefore may replace the older snapshot.
    context_agent._remember_window_walk(
        hwnd,
        context_agent.WindowWalkResult(
            text="short", fragments=["short"], timed_out=False),
        now + 2.0,
    )
    with context_agent._uia_cache_lock:
        assert context_agent._uia_last_good[hwnd].text == "short"
        context_agent._uia_last_good.clear()


def test_late_bounded_completion_promotes_full_snapshot_for_next_call():
    hwnd = 4444
    with context_agent._uia_cache_lock:
        context_agent._uia_last_good.clear()

    first = context_agent.capture_window_walk(
        hwnd,
        WalkBounds(max_chars=200, budget_ms=15),
        root_factory=lambda: FakeControl(
            "Root", children=[FakeControl("Late child")], child_delay=0.08),
        initialize_com=False,
    )
    assert first.text == "Root", first
    assert first.walk.timed_out, first.walk

    # The caller already returned, but its same bounded worker may finish the
    # max-node/max-char walk off-path and promote it into the runtime cache.
    time.sleep(0.12)
    second = context_agent.capture_window_walk(
        hwnd,
        WalkBounds(max_chars=200, budget_ms=15),
        root_factory=lambda: FakeControl("Root", child_delay=0.25),
        initialize_com=False,
    )
    assert second.walk.served_from_cache, second.walk
    assert "Late child" in second.text, second
    assert second.walk.cache_age_ms < 1000, second.walk

    time.sleep(0.30)
    with context_agent._uia_cache_lock:
        context_agent._uia_last_good.clear()


def test_capture_strategy_focused_preserves_legacy_reader():
    with patch.object(context_agent, "read_nearby_text",
                      return_value="focused editor text") as reader:
        capture = capture_application_context(
            "notepad.exe", 123, "focused", WalkBounds())
    assert capture.source == "focused"
    assert capture.text == "focused editor text"
    reader.assert_called_once_with(max_chars=3000)


def test_config_bounds_are_hard_clamped():
    bounds = _normalized_walk_bounds(WalkBounds(
        max_depth=999,
        max_nodes=999_999,
        max_chars=999_999,
        budget_ms=999,
    ))
    assert bounds.max_depth == context_agent._HARD_WALK_MAX_DEPTH
    assert bounds.max_nodes == context_agent._HARD_WALK_MAX_NODES
    assert bounds.max_chars == context_agent._HARD_WALK_MAX_CHARS
    assert bounds.budget_ms == 32.0


def test_new_compose_captures_all_to_cc_names_and_subject():
    item = FakeMailItem(
        subject="Generalized context review",
        body="I have drafted the agenda.",
        recipients=[
            FakeRecipient("Ada Lovelace", 1),
            FakeRecipient("Grace Hopper", 1),
            FakeRecipient("", 2, "Katherine Johnson"),
            FakeRecipient("Private Bcc", 3),
        ],
    )
    capture = capture_outlook_item(item, "inspector")

    assert "Subject: Generalized context review" in capture.text
    assert "Private Bcc" not in capture.text
    assert "To:" not in capture.text and "Cc:" not in capture.text
    assert capture.proper_nouns == [
        "Ada Lovelace", "Grace Hopper", "Katherine Johnson"]
    assert capture.email_recipient_names == [
        "Ada Lovelace", "Grace Hopper", "Katherine Johnson"]


def test_outlook_per_recipient_failures_degrade_locally():
    item = FakeMailItem(
        subject="Partial collection",
        recipients=[
            FakeRecipient("First Person", 1),
            FakeRecipient("Broken Item Slot", 1),
            BrokenTypeRecipient(),
            FakeRecipient("Last Person", 2),
        ],
        broken_indexes={2},
    )
    capture = capture_outlook_item(item, "inspector")
    assert capture.proper_nouns == ["First Person", "Last Person"]
    assert "Must Not Escape" not in capture.text


def test_outlook_structured_names_survive_text_truncation():
    item = FakeMailItem(
        subject="A very long subject that cannot fit",
        body="x" * 500,
        recipients=[FakeRecipient("Srinivasa Ramanujan", 1)],
    )
    capture = capture_outlook_item(item, "inspector", max_chars=12)
    assert len(capture.text) == 12
    assert capture.proper_nouns == ["Srinivasa Ramanujan"]


def test_read_content_false_invokes_neither_outlook_nor_uia():
    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Inbox")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      return_value=False), \
         patch.object(context_agent, "capture_application_context",
                      side_effect=AssertionError("capture must stay disabled")) as capture, \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        result, future = context_agent.detect_context_async()

    assert result.nearby_text == ""
    assert future is None
    capture.assert_not_called()


def test_focus_changed_still_allows_outlook_context_capture():
    """THE PRESS-TIME AUTHORITY RULE, half 1 — focus change does not stop CAPTURE.

    A focus-sensitive reader must stop once the foreground window no longer
    matches the press-time HWND, because a reader that addresses the current
    focus would return another application's text. That hazard belongs to the
    READER, not to the dictation: the Outlook COM path selects its item by
    press-time HWND (`_select_active_mail_item`) and the UIA walk takes the
    HWND as its root, so neither can read the wrong surface. They keep running.

    Half 2 lives in
    `test_focus_change_revokes_recipient_authority_but_not_capture` and in
    `test_only_a_still_focused_matching_inspector_gets_participant_authority`:
    capture is not authority. The relaxed recipient tier additionally needs a
    still-focused matching Inspector, which a focus change revokes.
    """
    structured = ContentCapture(
        text="From: Rina Vale <rina.vale@example.org>\nSubject: SV: Context check",
        proper_nouns=["Rina Vale"],
        source="outlook_com",
        email_sender_name="Rina Vale",
        email_subject="SV: Context check",
        email_recipient_names=["Rina Vale"],
        participant_identity_verified=True,
    )

    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Inbox")) as detect, \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=909), \
         patch.object(context_agent, "capture_application_context",
                      return_value=structured) as capture, \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        result, _ = context_agent.detect_context_async(target_hwnd=111)

    assert result.nearby_text == structured.text
    assert result.email_sender_name == "Rina Vale"
    # Ambient extraction still runs over "<title> <captured text>", so the
    # structured name arrives alongside the regex hits from the header. The
    # claim under test is that the capture happened at all, not that the
    # entity list is exactly one element.
    assert "Rina Vale" in result.proper_nouns
    assert result.capture_source == "outlook_com"
    detect.assert_called_once_with(111)
    capture.assert_called_once()
    # ... and it read the PRESS-TIME window, not whatever is in front now.
    assert capture.call_args.args[1] == 111


def test_focus_change_revokes_recipient_authority_but_not_capture():
    """THE PRESS-TIME AUTHORITY RULE, half 2 — capture is not authority.

    A real focus-changed capture cannot satisfy
    `_participant_item_still_verified` (it compares the foreground window to
    the press-time Inspector HWND), so it returns
    participant_identity_verified=False. The window text and its names survive
    as AMBIENT evidence; the To:/Cc: role lists — the only ones carrying the
    relaxed recipient-tier admission — are emptied. Recipient trust is earned
    by a still-focused Inspector, never by a successful read.
    """
    structured = ContentCapture(
        text="Subject: Context check",
        proper_nouns=["Marq Quill"],
        source="outlook_com",
        email_recipient_names=["Marq Quill"],
        email_recipient_names_to=["Marq Quill"],
        email_recipient_names_cc=["Ada Lovelace"],
        participant_identity_verified=False,
    )

    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Compose")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=909), \
         patch.object(context_agent, "capture_application_context",
                      return_value=structured), \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        result, _ = context_agent.detect_context_async(target_hwnd=111)

    assert "Marq Quill" in result.proper_nouns      # ambient survives
    assert result.email_recipient_names == []       # authority revoked
    assert result.email_recipient_names_to == []
    assert result.email_recipient_names_cc == []
    assert result.participant_identity_verified is False


def test_verified_inspector_populates_both_recipient_roles():
    """The positive half: a verified press-time Inspector splits To: from Cc:.

    Only To: earns the harness's relaxed recipient-tier admission; Cc: rides
    along for SOURCE protection. Keeping the split at capture time is what
    lets `name_harness.generate_candidates` apply two different policies.
    """
    structured = ContentCapture(
        text="Subject: Phase B",
        proper_nouns=["Marq Quill", "Ada Lovelace"],
        source="outlook_com",
        email_recipient_names=["Marq Quill", "Ada Lovelace"],
        email_recipient_names_to=["Marq Quill"],
        email_recipient_names_cc=["Ada Lovelace"],
        participant_identity_verified=True,
    )

    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Compose")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent, "capture_application_context",
                      return_value=structured), \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        result, _ = context_agent.detect_context_async(target_hwnd=222)

    assert result.email_recipient_names_to == ["Marq Quill"]
    assert result.email_recipient_names_cc == ["Ada Lovelace"]
    assert result.participant_identity_verified is True


def test_focus_change_downgrades_the_focused_reader_to_the_hwnd_bound_walk():
    """`focused` is the one reader that cannot be trusted after an alt-tab.

    `read_nearby_text()` asks UIA for whatever control has focus NOW, so under
    the Outlook allowance it is the only way another application's text could
    enter the capture. It is downgraded to the HWND-rooted window walk rather
    than allowed through — capture stays bound to the press-time window.
    """
    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "focused"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Compose")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=909), \
         patch.object(context_agent, "capture_application_context",
                      return_value=ContentCapture(source="outlook_com")) as capture, \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        context_agent.detect_context_async(target_hwnd=111)

    assert capture.call_args.args[1] == 111
    assert capture.call_args.args[2] == "window_walk"

    # Unchanged when focus never moved: the configured strategy is honoured.
    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Compose")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=111), \
         patch.object(context_agent, "capture_application_context",
                      return_value=ContentCapture(source="outlook_com")) as capture, \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        context_agent.detect_context_async(target_hwnd=111)

    assert capture.call_args.args[2] == "focused"


def test_focus_change_outside_outlook_still_skips_the_content_read():
    """The reader-capability rule remains strict outside Outlook.

    Only Outlook has a press-time-HWND-addressed reader worth keeping. Every
    other application keeps the original behaviour: focus moved -> read
    nothing, rather than risk describing the wrong window.
    """
    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("notepad.exe", "Untitled")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=909), \
         patch.object(context_agent, "capture_application_context",
                      side_effect=AssertionError("must not read")) as capture, \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        result, _ = context_agent.detect_context_async(target_hwnd=111)

    capture.assert_not_called()
    assert result.nearby_text == ""


def test_window_walk_context_is_redacted_from_corpus_payload():
    from result_thread import _context_for_corpus

    walked = context_agent.ContextResult(
        nearby_text="private visible window text",
        proper_nouns=["Private Name"],
        capture_source="window_walk",
    )
    assert _context_for_corpus(walked, walked.proper_nouns) == ("", [])

    # #88 regression superseded the #104-era compatibility rule: focused
    # control text is generic app content, not an email body — it is now
    # runtime-only exactly like window walks. Only pure outlook_com
    # captures persist (pinned exhaustively in test_corpus_retention).
    focused = context_agent.ContextResult(
        nearby_text="legacy focused text",
        proper_nouns=["Legacy Name"],
        capture_source="focused",
    )
    assert _context_for_corpus(focused, focused.proper_nouns) == ("", [])


def test_structured_outlook_recipients_stay_out_of_corpus_nouns():
    from result_thread import _context_for_corpus

    outlook = context_agent.ContextResult(
        nearby_text="From: Legacy Sender\nSubject: Existing text",
        proper_nouns=["Legacy Sender", "New Recipient"],
        corpus_proper_nouns=["Legacy Sender"],
        capture_source="outlook_com",
    )
    assert _context_for_corpus(outlook, outlook.proper_nouns) == (
        "From: Legacy Sender\nSubject: Existing text", ["Legacy Sender"])


def test_reply_captures_original_sender_and_complete_to_cc_list():
    body = (
        "Thanks for the note.\n\n"
        "From: Emery North <emery.north@example.org>\n"
        "Sent: Thursday\nSubject: Earlier thread"
    )
    item = FakeMailItem(
        subject="Re: Earlier thread",
        body=body,
        sender_name="Current User",
        recipients=[
            FakeRecipient("Emery North", 1),
            FakeRecipient("David Hilbert", 1),
            FakeRecipient("Felix Klein", 2),
        ],
    )
    capture = capture_outlook_item(item, "inspector")

    assert "From: Emery North <emery.north@example.org>" in capture.text
    assert "To:" not in capture.text and "Cc:" not in capture.text
    assert capture.email_sender_name == "Emery North"
    assert capture.proper_nouns == [
        "Emery North", "David Hilbert", "Felix Klein"]
    assert capture.email_recipient_names == [
        "Emery North", "David Hilbert", "Felix Klein"]
    assert "Current User" not in capture.proper_nouns


def test_structured_outlook_names_flow_into_context_result_proper_nouns():
    structured = ContentCapture(
        text="Subject: Review",
        proper_nouns=["Chien-Shiung Wu", "Tsung-Dao Lee"],
        source="outlook_com",
        email_subject="Review",
        email_recipient_names=["Chien-Shiung Wu", "Tsung-Dao Lee"],
        participant_identity_verified=True,
    )

    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Compose - Outlook")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent, "capture_application_context",
                      return_value=structured) as capture, \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=[]):
        result, _ = context_agent.detect_context_async()

    assert "Chien-Shiung Wu" in result.proper_nouns
    assert "Tsung-Dao Lee" in result.proper_nouns
    assert "Chien-Shiung Wu" not in result.corpus_proper_nouns
    assert "Tsung-Dao Lee" not in result.corpus_proper_nouns
    assert result.email_subject == "Review"
    assert result.email_recipient_names == [
        "Chien-Shiung Wu", "Tsung-Dao Lee"]
    capture.assert_called_once()


def test_unverified_outlook_recipients_are_ambient_not_force_authority():
    structured = ContentCapture(
        text="Subject: Review",
        proper_nouns=["Zio Hall"],
        source="outlook_com",
        email_recipient_names=["Zio Hall"],
        participant_identity_verified=False,
    )

    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Review")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent, "capture_application_context",
                      return_value=structured):
        result, _ = context_agent.detect_context_async()

    assert "Zio Hall" in result.proper_nouns
    assert result.email_recipient_names == []


def test_outlook_item_selection_is_bound_to_the_press_time_hwnd():
    class Inspector:
        def __init__(self, hwnd, item):
            self.HWND = hwnd
            self.CurrentItem = item

    class Explorer:
        def __init__(self, hwnd, item):
            self.HWND = hwnd
            self.Selection = FakeCollection([item])

    inspector_item = FakeMailItem(subject="Inspector")
    explorer_item = FakeMailItem(subject="Explorer")

    class Outlook:
        def ActiveInspector(self):
            return Inspector(222, inspector_item)

        def ActiveExplorer(self):
            return Explorer(111, explorer_item)

    outlook = Outlook()
    assert context_agent._select_active_mail_item(outlook, 222) == \
        (inspector_item, "inspector")
    assert context_agent._select_active_mail_item(outlook, 111) == \
        (explorer_item, "selection")
    assert context_agent._select_active_mail_item(outlook, 999) == (None, None)


def test_only_a_still_focused_matching_inspector_gets_participant_authority():
    """THE PRESS-TIME AUTHORITY RULE, the AUTHORITY half, at source.

    Three independent conditions, all required:
      * the item came from an INSPECTOR — an Explorer HWND names a window, not
        an item, and its selection can change underneath us;
      * that Inspector's HWND is the press-time HWND;
      * it is STILL the foreground window when the recipients are read.

    Failing any of them is not an error: it demotes To:/Cc: to ambient window
    names (see `test_focus_change_revokes_recipient_authority_but_not_capture`),
    which is why capture may proceed after a focus change while the relaxed
    recipient tier may not.
    """
    item = FakeMailItem(subject="Compose")

    class Inspector:
        HWND = 222
        CurrentItem = item

    class Outlook:
        def ActiveInspector(self):
            return Inspector()

    with patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=222):
        assert context_agent._participant_item_still_verified(
            Outlook(), 222, "inspector")
        assert not context_agent._participant_item_still_verified(
            Outlook(), 222, "selection")
    with patch.object(context_agent._user32, "GetForegroundWindow",
                      return_value=333):
        assert not context_agent._participant_item_still_verified(
            Outlook(), 222, "inspector")


def test_global_outlook_roster_is_protection_only_not_request_context():
    """Synthetic bystander case: unrelated contacts must not become
    targets merely because they exist in the startup onboarding roster."""
    structured = ContentCapture(
        text="From: Maria Example\nSubject: Forskarskola",
        proper_nouns=["Maria Example", "Zio Hall"],
        email_recipient_names=["Maria Example", "Zio Hall"],
        source="outlook_com",
    )

    def config_value(*keys):
        if keys == ("context_agent", "read_content"):
            return True
        if keys == ("context_agent", "capture_strategy"):
            return "window_walk"
        return None

    with patch.object(context_agent, "detect_window",
                      return_value=("OUTLOOK.EXE", "Forskarskola")), \
         patch.object(context_agent.ConfigManager, "get_config_value",
                      side_effect=config_value), \
         patch.object(context_agent, "capture_application_context",
                      return_value=structured), \
         patch.object(vocabulary_onboarding, "get_vocabulary_as_list",
                      return_value=["Christopher Kallor",
                                    "Celina Vale Virello"]):
        result, _ = context_agent.detect_context_async()

    assert "Zio Hall" in result.proper_nouns
    assert "Christopher Kallor" not in result.proper_nouns
    assert "Celina Vale Virello" not in result.proper_nouns


def test_window_walk_breadth_first_deduplicates_and_skips_unsafe_nodes():
    deep = FakeControl("Deep text")
    first = FakeControl("First", value="shared", children=[deep])
    second = FakeControl("Second", text="shared")
    hidden = FakeControl("Hidden text", offscreen=True)
    password = FakeControl("Password label", value="secret", password=True)
    root = FakeControl("Window", children=[first, second, hidden, password])

    result = _walk(root)
    assert result.fragments[:5] == [
        "Window", "shared", "First", "Second", "Deep text"]
    assert result.fragments.count("shared") == 1
    assert "Hidden text" not in result.text
    assert "secret" not in result.text
    assert "Password label" not in result.text


def test_window_walk_character_cap_truncates_last_fragment():
    root = FakeControl("z" * 250)
    result = _walk(root, max_chars=100)
    assert len(result.text) == 100
    assert result.limit_reason == "chars"


def test_window_walk_depth_and_node_caps_are_independent():
    grandchild = FakeControl("Grandchild")
    first = FakeControl("First", children=[grandchild])
    second = FakeControl("Second")
    root = FakeControl("Root", children=[first, second])

    depth_limited = _walk(root, max_depth=1)
    assert "Grandchild" not in depth_limited.text
    assert depth_limited.limit_reason == "depth"

    node_limited = _walk(root, max_nodes=2)
    assert node_limited.fragments == ["Root", "First"]
    assert node_limited.limit_reason == "nodes"


def test_window_walk_harvests_priority_controls_before_slow_root():
    priority = FakeControl("Active document", text="x" * 200)
    slow_root = FakeControl("Slow root", child_delay=0.20)
    result = walk_uia_tree(
        lambda: slow_root,
        WalkBounds(max_chars=200, budget_ms=15),
        priority_factory=lambda: [priority],
        initialize_com=False,
    )
    assert result.text == "x" * 200
    assert result.limit_reason == "chars"
    assert not result.timed_out


def test_window_walk_keeps_focused_text_when_later_priority_lookup_wedges():
    def streamed_priority():
        yield FakeControl("Focused text")
        time.sleep(0.20)  # models a blocking GetParentControl call
        yield FakeControl("Late ancestor")

    result = walk_uia_tree(
        lambda: FakeControl("Root"),
        WalkBounds(max_chars=200, budget_ms=15),
        priority_factory=streamed_priority,
        initialize_com=False,
    )
    assert result.text == "Focused text", result
    assert result.timed_out, result
    assert result.limit_reason == "time", result

    # The streaming worker still owns one permit until its simulated COM call
    # returns; wait so later tests begin from a deterministic healthy pool.
    time.sleep(0.25)


def test_window_walk_skips_root_when_priority_saturates_coverage_target():
    """Drives the worker body directly: the thread-spawn version of this
    test raced its 20 ms real-clock budget against worker-thread start
    latency and flaked on loaded CI runners. Saturation is pure logic —
    test it synchronously; walk_uia_tree's thread/deadline plumbing is
    covered by the wedge and priority-harvest tests above."""
    import threading as _threading

    priority = FakeControl(text="x" * 190)

    def root_must_not_run():
        raise AssertionError("saturated priority branch must skip root")

    class _StubSlot:
        released = False

        def release(self):
            self.released = True

    bounds = _normalized_walk_bounds(WalkBounds(max_chars=200, budget_ms=20))
    state = context_agent._WalkState()
    stub_slot = _StubSlot()
    now = time.perf_counter()
    context_agent._walk_uia_worker(
        root_must_not_run,
        bounds,
        now,
        now + 60.0,   # deadline far away — no race possible
        _threading.Event(),
        state,
        time.perf_counter,
        False,
        lambda: [priority],
        stub_slot,
        None,
    )
    assert "\n".join(state.fragments) == "x" * 190
    assert state.limit_reason == "priority_saturated"
    assert not state.timed_out
    assert stub_slot.released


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
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({len(tests)} total)")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
