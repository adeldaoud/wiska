"""Agentic context awareness — detect the target app and capture bounded context.

The caller runs this work on the context daemon while recording continues.
Level 1 selects a mode from the process name. Level 2 extracts vocabulary from
ephemeral context. Level 3 optionally reads the target through read-only Outlook
COM or a deadline-bounded UI Automation strategy.
"""

import ctypes
import ctypes.wintypes
import json
import logging
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, Future
from dataclasses import dataclass, field
from typing import Callable

from utils import ConfigManager

logger = logging.getLogger("wiska")

# Rule-based mode selection (Level 1 — instant)
APP_RULES = {
    'OUTLOOK.EXE': 'email',
    'WINWORD.EXE': 'email',
    'EXCEL.EXE': 'dictation',
    'POWERPNT.EXE': 'dictation',
    'Code.exe': 'code',
    'Code - Insiders.exe': 'code',
    'cursor.exe': 'code',
    'powershell.exe': 'code',
    'WindowsTerminal.exe': 'code',
    'cmd.exe': 'code',
    'slack.exe': 'dictation',
    'ms-teams.exe': 'dictation',
    'Teams.exe': 'dictation',
    'ONENOTE.EXE': 'notes',
    'Obsidian.exe': 'notes',
    'notepad.exe': 'dictation',
    'Notion.exe': 'notes',
}


@dataclass
class ContextResult:
    process_name: str = ''
    window_title: str = ''
    nearby_text: str = ''
    mode: str = 'dictation'
    vocabulary_boost: str = ''
    proper_nouns: list = None
    # Pre-#104-compatible subset for corpus logging. Runtime-only names from
    # structured capture (for example Outlook To/Cc) must not expand the disk
    # privacy surface merely because they improve the in-memory correction path.
    corpus_proper_nouns: list = None
    # #13 — agentic context awareness
    suggested_language: str = ''   # ISO-639-1 code detected from context text ('' = no suggestion)
    style: str = 'neutral'        # 'formal', 'casual', 'neutral'
    # Email metadata extracted from context (for corpus logging)
    email_subject: str = ''
    email_sender_name: str = ''
    email_sender_addr: str = ''
    # Structured To/Cc names from the active Outlook item. These carry a
    # stronger per-request prior than names merely visible in the message
    # body. Runtime-only: do not add them to persisted context snapshots.
    email_recipient_names: list = None
    # Phase B (#117): the same names split by ROLE. To: members are the people
    # the user is addressing, which is what earns the harness's relaxed
    # recipient-tier admission; Cc: members are not addressed and earn source
    # protection only. Both lists are populated ONLY when
    # `participant_identity_verified` is true — see the authority rule below.
    email_recipient_names_to: list = None
    email_recipient_names_cc: list = None
    email_message_id: str = ''
    capture_source: str = ''
    # ---------------------------------------------------------------------
    # THE PRESS-TIME AUTHORITY RULE (#117 Phase B).
    #
    # CAPTURE and AUTHORITY are two different privileges, and focus change
    # revokes only the second one:
    #
    #   CAPTURE  — every Outlook reader addresses the PRESS-TIME HWND
    #              (`_select_active_mail_item(outlook, target_hwnd)` and
    #              `capture_window_walk(target_hwnd)`), so it cannot read the
    #              wrong surface after an alt-tab. Capture therefore proceeds
    #              even when the foreground window has moved on.
    #   AUTHORITY — recipient-tier trust additionally requires
    #              `_participant_item_still_verified`: an INSPECTOR (a stable
    #              per-item window, unlike an Explorer whose selection can
    #              change) whose HWND equals the press-time HWND AND which is
    #              still the foreground window.
    #
    # A focus change therefore demotes To:/Cc: names to ambient window
    # entities, subject to every ordinary v1.3.0 rule. It never silently
    # deletes the context.
    # ---------------------------------------------------------------------
    participant_identity_verified: bool = False


@dataclass
class ContentCapture:
    """Ephemeral application content returned by a capture strategy."""

    text: str = ''
    proper_nouns: list[str] = field(default_factory=list)
    source: str = ''
    walk: 'WindowWalkResult | None' = None
    email_subject: str = ''
    email_sender_name: str = ''
    email_sender_addr: str = ''
    email_recipient_names: list[str] = field(default_factory=list)
    email_recipient_names_to: list[str] = field(default_factory=list)
    email_recipient_names_cc: list[str] = field(default_factory=list)
    # True only when these recipients were read from the Inspector whose
    # HWND still matches the press-time Outlook window after capture.
    participant_identity_verified: bool = False


@dataclass(frozen=True)
class WalkBounds:
    """Resource ceilings for a generic foreground-window UIA walk."""

    max_depth: int = 8
    max_nodes: int = 600
    max_chars: int = 3000
    budget_ms: float = 30.0


@dataclass
class WindowWalkResult:
    """Text plus diagnostics from a bounded UIA traversal."""

    text: str = ''
    fragments: list[str] = field(default_factory=list)
    nodes_visited: int = 0
    deepest_level: int = 0
    elapsed_ms: float = 0.0
    timed_out: bool = False
    limit_reason: str = ''
    error: str = ''
    skipped_busy: bool = False
    served_from_cache: bool = False
    cache_age_ms: float = 0.0
    worker_slot: int = -1


_executor = ThreadPoolExecutor(max_workers=1)
_user32 = ctypes.WinDLL('user32', use_last_error=True)


OL_CLASS_MAIL = 43  # olMail — value of MailItem.Class
OL_RECIPIENT_TO = 1
OL_RECIPIENT_CC = 2

# Windows can resume a timed join one scheduler quantum late. A 30 ms default
# and 32 ms hard ceiling retain margin inside the caller's 50 ms budget.
_HARD_WALK_BUDGET_MS = 32.0
_HARD_WALK_MAX_DEPTH = 32
_HARD_WALK_MAX_NODES = 5000
_HARD_WALK_MAX_CHARS = 20_000
_UIA_WALK_WORKERS = 2
_UIA_CACHE_MAX_AGE_S = 30.0
_UIA_CACHE_MAX_ENTRIES = 32
_UIA_CACHE_FILL_BUDGET_MS = 2000.0

# A lock is a worker permit: it stays owned by the daemon while that worker is
# inside UIA, including after the caller's deadline. With two independent
# permits, one poisoned COM call cannot make later dictations report busy.
_uia_walk_slots = tuple(threading.Lock() for _ in range(_UIA_WALK_WORKERS))


@dataclass(frozen=True)
class _CachedWindowWalk:
    captured_at: float
    text: str
    fragments: tuple[str, ...]
    nodes_visited: int
    deepest_level: int


_uia_cache_lock = threading.Lock()
_uia_last_good: dict[int, _CachedWindowWalk] = {}


def _acquire_uia_walk_slot() -> tuple[int, object | None]:
    """Return one free worker permit without ever waiting."""
    for slot_index, slot in enumerate(_uia_walk_slots):
        if slot.acquire(blocking=False):
            return slot_index, slot
    return -1, None


def _remember_window_walk(hwnd, walk: WindowWalkResult, now: float) -> None:
    """Keep one bounded, runtime-only last-good snapshot per window."""
    try:
        cache_key = int(hwnd or 0)
    except (TypeError, ValueError):
        return
    if (not cache_key or not walk.text or walk.served_from_cache
            or walk.skipped_busy):
        return
    snapshot = _CachedWindowWalk(
        captured_at=now,
        text=walk.text,
        fragments=tuple(walk.fragments),
        nodes_visited=walk.nodes_visited,
        deepest_level=walk.deepest_level,
    )
    with _uia_cache_lock:
        stale = [key for key, value in _uia_last_good.items()
                 if now - value.captured_at > _UIA_CACHE_MAX_AGE_S]
        for key in stale:
            _uia_last_good.pop(key, None)
        existing = _uia_last_good.get(cache_key)
        if (existing is not None and walk.timed_out
                and len(snapshot.text) < len(existing.text)):
            # A later background deadline must not regress a fuller fresh
            # snapshot. Naturally completed shorter windows still replace it.
            return
        if (cache_key not in _uia_last_good
                and len(_uia_last_good) >= _UIA_CACHE_MAX_ENTRIES):
            oldest = min(_uia_last_good,
                         key=lambda key: _uia_last_good[key].captured_at)
            _uia_last_good.pop(oldest, None)
        _uia_last_good[cache_key] = snapshot


def _cached_window_walk(hwnd, attempted: WindowWalkResult,
                        now: float) -> WindowWalkResult | None:
    """Return a fresh snapshot without extending its 30-second lifetime."""
    try:
        cache_key = int(hwnd or 0)
    except (TypeError, ValueError):
        return None
    if not cache_key:
        return None
    with _uia_cache_lock:
        snapshot = _uia_last_good.get(cache_key)
        if snapshot is None:
            return None
        age_s = max(0.0, now - snapshot.captured_at)
        if age_s > _UIA_CACHE_MAX_AGE_S:
            _uia_last_good.pop(cache_key, None)
            return None
    cause = 'busy' if attempted.skipped_busy else 'empty'
    if attempted.timed_out:
        cause = 'timeout'
    return WindowWalkResult(
        text=snapshot.text,
        fragments=list(snapshot.fragments),
        nodes_visited=snapshot.nodes_visited,
        deepest_level=snapshot.deepest_level,
        elapsed_ms=attempted.elapsed_ms,
        timed_out=attempted.timed_out,
        limit_reason=f'cache_{cause}',
        error=attempted.error,
        skipped_busy=False,
        served_from_cache=True,
        cache_age_ms=age_s * 1000.0,
        worker_slot=attempted.worker_slot,
    )


def _com_window_handle(window) -> int:
    """Best-effort integer HWND from an Outlook Inspector/Explorer."""
    try:
        return int(getattr(window, 'HWND', 0) or 0)
    except (TypeError, ValueError):
        return 0


def _select_active_mail_item(outlook, target_hwnd=None):
    """Select the MailItem belonging to `target_hwnd` when supplied."""
    try:
        target = int(target_hwnd or 0)
    except (TypeError, ValueError):
        target = 0
    # 1. Prefer the open compose/read window. The inbox can retain an
    # unrelated selection while an Inspector contains the actual reply.
    try:
        inspector = outlook.ActiveInspector()
        if (inspector is not None
                and (not target or _com_window_handle(inspector) == target)):
            item = inspector.CurrentItem
            if item is not None and getattr(item, 'Class', 0) == OL_CLASS_MAIL:
                return item, 'inspector'
    except Exception:
        pass

    # 2. Fall back to the email highlighted in the active Explorer.
    try:
        explorer = outlook.ActiveExplorer()
        if (explorer is not None
                and (not target or _com_window_handle(explorer) == target)
                and explorer.Selection and explorer.Selection.Count > 0):
            item = explorer.Selection.Item(1)
            if getattr(item, 'Class', 0) == OL_CLASS_MAIL:
                return item, 'selection'
    except Exception:
        pass
    return None, None


def _participant_item_still_verified(outlook, target_hwnd, source: str) -> bool:
    """Whether direct-recipient FORCE authority is bound to this Inspector.

    Explorer selections are useful ambient context, but an Explorer HWND does
    not identify one immutable item: selection can change within the same
    window. Only an Outlook Inspector has a stable per-item window identity.
    """
    if not target_hwnd or source != 'inspector':
        return False
    try:
        target = int(target_hwnd)
        if _user32.GetForegroundWindow() != target:
            return False
        inspector = outlook.ActiveInspector()
        return (inspector is not None
                and _com_window_handle(inspector) == target
                and getattr(inspector.CurrentItem, 'Class', 0) == OL_CLASS_MAIL)
    except Exception:
        return False


def get_active_mail_item():
    """Return (item, source) for the most relevant Outlook MailItem.

    This compatibility API returns a live COM proxy, so its caller must remain
    on the same thread. Context capture itself uses `capture_outlook_context`,
    which owns a balanced COM apartment and returns only plain Python data.
    """
    try:
        import pythoncom
        pythoncom.CoInitialize()
        import win32com.client
        outlook = win32com.client.Dispatch('Outlook.Application')
        return _select_active_mail_item(outlook)
    except Exception:
        return None, None


def parse_original_sender_from_body(body: str) -> tuple[str, str]:
    """Extract the original sender (name, email) from a reply draft's quoted body.

    A reply draft contains the quoted original email, typically prefixed by
    one of these headers that Outlook injects:
        From: Nila Quen <nila.quen@example.com>
        From: Nila Quen [mailto:nila.quen@example.com]
        Från: Nila Quen <nila.quen@example.com>     (Swedish Outlook)
        De: ...

    Returns ("", "") if no sender block is detected (not a reply, or plain text).
    """
    if not body:
        return "", ""
    import re
    # Try angle/bracket form with both name + email
    patterns = [
        r'(?:^|\n)\s*(?:From|Från|De|Von):\s*([^<\[\n]+?)\s*[<\[]\s*([^>\]\s]+@[^>\]\s]+)',
        r'(?:^|\n)\s*(?:From|Från|De|Von):\s*"?([^"<\n]+?)"?\s*<([^>]+)>',
    ]
    for pat in patterns:
        m = re.search(pat, body[:2000])  # only look at the top where headers live
        if m:
            name = m.group(1).strip()
            addr = m.group(2).strip()
            # Some Outlook clients prefix with "mailto:" inside the bracket form
            if addr.lower().startswith('mailto:'):
                addr = addr[7:]
            return name, addr
    # Name-only fallback
    m = re.search(r'(?:^|\n)\s*(?:From|Från|De|Von):\s*([^\n<]+)', body[:2000])
    if m:
        return m.group(1).strip(), ""
    return "", ""


def _safe_com_text(obj, name: str, *, strip: bool = True) -> str:
    """Read one COM string property without letting a stale proxy escape."""
    try:
        value = getattr(obj, name)
        if value is None:
            return ''
        value = str(value)
        return value.strip() if strip else value
    except Exception:
        return ''


def _iter_com_collection(collection):
    """Yield a COM collection by Count/Item, falling back to enumeration."""
    if collection is None:
        return
    try:
        count = int(collection.Count)
    except Exception:
        count = None
    if count is not None:
        for index in range(1, count + 1):
            try:
                yield collection.Item(index)
            except Exception:
                continue
        return
    try:
        yield from collection
    except Exception:
        return


def _merge_unique_names(existing: list[str], additions) -> list[str]:
    """Append complete, non-empty names with case-insensitive de-duplication."""
    seen = {str(name).strip().casefold() for name in existing if str(name).strip()}
    for value in additions or []:
        name = str(value).strip() if value is not None else ''
        key = name.casefold()
        if name and key not in seen:
            existing.append(name)
            seen.add(key)
    return existing


def _recipient_display_name(recipient) -> str:
    """Return a recipient's display name without resolving or mutating it."""
    name = _safe_com_text(recipient, 'Name')
    if name:
        return name
    try:
        address_entry = recipient.AddressEntry
    except Exception:
        address_entry = None
    return _safe_com_text(address_entry, 'Name') if address_entry is not None else ''


def _outlook_recipient_names(item) -> tuple[list[str], list[str]]:
    """Read all To/Cc display names. Bcc is intentionally excluded."""
    try:
        recipients = item.Recipients
    except Exception:
        recipients = None

    to_names: list[str] = []
    cc_names: list[str] = []
    for recipient in _iter_com_collection(recipients):
        try:
            recipient_type = int(recipient.Type)
        except Exception:
            continue
        if recipient_type not in (OL_RECIPIENT_TO, OL_RECIPIENT_CC):
            continue
        name = _recipient_display_name(recipient)
        if not name:
            continue
        target = to_names if recipient_type == OL_RECIPIENT_TO else cc_names
        _merge_unique_names(target, [name])
    return to_names, cc_names


def capture_outlook_item(item, source: str, max_chars: int = 3000) -> ContentCapture:
    """Capture plain data from one MailItem without mutating it.

    Kept separate from COM attachment so deterministic tests and read-only
    diagnostics can exercise the same extraction logic.
    """
    if item is None:
        return ContentCapture(source='outlook_com')

    try:
        max_chars = max(0, int(max_chars))
    except (TypeError, ValueError):
        max_chars = 3000

    body = _safe_com_text(item, 'Body', strip=False)
    subject = _safe_com_text(item, 'Subject')
    is_reply = source == 'inspector' and subject.lstrip().lower().startswith(
        ('re:', 'fwd:', 'fw:', 'sv:', 'vs:')
    )

    sender_name = ''
    sender_addr = ''
    if is_reply:
        sender_name, sender_addr = parse_original_sender_from_body(body)
    else:
        sender_name = _safe_com_text(item, 'SenderName')
        sender_addr = _safe_com_text(item, 'SenderEmailAddress')

    to_names, cc_names = _outlook_recipient_names(item)

    envelope = []
    if sender_name:
        rendered_sender = sender_name
        if sender_addr:
            rendered_sender += f" <{sender_addr}>"
        envelope.append(f"From: {rendered_sender}")
    # Recipient names deliberately remain structured in `proper_nouns` rather
    # than being rendered into `text`: the existing corpus path persists
    # Outlook context bodies, and #104 must not add recipient display names to
    # those files merely to feed the in-memory cleanup header.
    if subject:
        envelope.append(f"Subject: {subject}")
    if body:
        envelope.append(body)
    text = '\n'.join(envelope)[:max_chars]

    proper_nouns: list[str] = []
    _merge_unique_names(proper_nouns, [sender_name])
    _merge_unique_names(proper_nouns, to_names)
    _merge_unique_names(proper_nouns, cc_names)

    return ContentCapture(
        text=text,
        proper_nouns=proper_nouns,
        source='outlook_com',
        email_subject=subject,
        email_sender_name=sender_name,
        email_sender_addr=sender_addr,
        email_recipient_names=to_names + cc_names,
        email_recipient_names_to=to_names,
        email_recipient_names_cc=cc_names,
    )


def capture_outlook_context(max_chars: int = 3000,
                            target_hwnd=None) -> ContentCapture:
    """Read the active Outlook item inside a balanced COM apartment."""
    initialized = False
    try:
        import pythoncom
        pythoncom.CoInitialize()
        initialized = True
        import win32com.client
        outlook = win32com.client.Dispatch('Outlook.Application')
        item, source = _select_active_mail_item(outlook, target_hwnd)
        capture = capture_outlook_item(item, source or '', max_chars=max_chars)
        capture.participant_identity_verified = \
            _participant_item_still_verified(outlook, target_hwnd, source or '')
        logger.info(
            "Outlook COM: read %d chars and %d names (via %s)",
            len(capture.text), len(capture.proper_nouns), source or 'none')
        return capture
    except Exception as e:
        logger.error("Outlook COM read failed: %s: %s", type(e).__name__, e)
        return ContentCapture(source='outlook_com')
    finally:
        if initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def read_outlook_email(max_chars: int = 3000) -> str:
    """Compatibility wrapper returning only Outlook's captured text."""
    return capture_outlook_context(max_chars=max_chars).text


def _try_read_text(control, max_chars: int) -> str:
    """Try to read text from a UI Automation control."""
    try:
        vp = control.GetValuePattern()
        if vp and vp.Value and len(vp.Value) > 10:
            return vp.Value[:max_chars]
    except Exception:
        pass
    try:
        tp = control.GetTextPattern()
        if tp:
            text = tp.DocumentRange.GetText(max_chars)
            if text and len(text) > 10:
                return text[:max_chars]
    except Exception:
        pass
    return ''


def read_nearby_text(max_chars: int = 3000) -> str:
    """Read text content from the focused control via UI Automation.

    Returns up to max_chars of text from the active text field (email body,
    document, chat input, code editor, etc.). Returns '' if the control
    doesn't expose text or UI Automation is unavailable.
    """
    try:
        import uiautomation as auto
        focused = auto.GetFocusedControl()
        if not focused:
            return ''

        # Try TextPattern on focused control (works when cursor is in compose area)
        text = _try_read_text(focused, max_chars)
        if text and len(text) > 20:
            return text

        # If focused control has no text, walk up and search siblings
        # (handles case where inbox list is focused, not compose area)
        parent = focused.GetParentControl()
        for _ in range(5):
            if not parent:
                break
            text = _try_read_text(parent, max_chars)
            if text and len(text) > 20:
                return text
            parent = parent.GetParentControl()

        return ''
    except Exception as e:
        logger.debug("UI Automation read failed: %s", e)
        return ''


@dataclass
class _WalkState:
    fragments: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    char_count: int = 0
    nodes_visited: int = 0
    deepest_level: int = 0
    timed_out: bool = False
    limit_reason: str = ''
    error: str = ''


def _normalized_walk_bounds(bounds: WalkBounds | None = None) -> WalkBounds:
    """Clamp caller/config values so safety ceilings cannot be disabled."""
    bounds = bounds or WalkBounds()

    def _integer(value, default, minimum, maximum):
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = default
        return max(minimum, min(maximum, value))

    try:
        budget_ms = float(bounds.budget_ms)
    except (TypeError, ValueError):
        budget_ms = WalkBounds.budget_ms
    budget_ms = max(1.0, min(_HARD_WALK_BUDGET_MS, budget_ms))
    return WalkBounds(
        max_depth=_integer(bounds.max_depth, WalkBounds.max_depth,
                           0, _HARD_WALK_MAX_DEPTH),
        max_nodes=_integer(bounds.max_nodes, WalkBounds.max_nodes,
                           1, _HARD_WALK_MAX_NODES),
        max_chars=_integer(bounds.max_chars, WalkBounds.max_chars,
                           100, _HARD_WALK_MAX_CHARS),
        budget_ms=budget_ms,
    )


def _config_walk_bounds() -> WalkBounds:
    """Read walk settings from ConfigManager and apply hard safety clamps."""
    def _value(key, default):
        try:
            configured = ConfigManager.get_config_value('context_agent', key)
        except Exception:
            configured = None
        return default if configured is None else configured

    return _normalized_walk_bounds(WalkBounds(
        max_depth=_value('walk_max_depth', WalkBounds.max_depth),
        max_nodes=_value('walk_max_nodes', WalkBounds.max_nodes),
        max_chars=_value('walk_max_chars', WalkBounds.max_chars),
        budget_ms=_value('walk_budget_ms', WalkBounds.budget_ms),
    ))


def _uia_bool(control, property_name: str) -> bool:
    try:
        value = getattr(control, property_name)
        return bool(value() if callable(value) else value)
    except Exception:
        return False


def _uia_text_fragments(control, max_chars: int) -> list[str]:
    """Read ValuePattern, TextPattern, and Name from one safe UIA node."""
    if max_chars <= 0 or _uia_bool(control, 'IsPassword'):
        return []

    fragments: list[str] = []

    def _add(value):
        if value is None:
            return
        try:
            text = str(value).replace('\x00', '').strip()
        except Exception:
            return
        if text and text not in fragments:
            fragments.append(text[:max_chars])

    try:
        value_pattern = control.GetValuePattern()
        if value_pattern:
            _add(value_pattern.Value)
    except Exception:
        pass
    try:
        text_pattern = control.GetTextPattern()
        if text_pattern:
            _add(text_pattern.DocumentRange.GetText(max_chars))
    except Exception:
        pass
    try:
        _add(control.Name)
    except Exception:
        pass
    return fragments


def _append_walk_fragment(state: _WalkState, fragment: str,
                          max_chars: int) -> bool:
    """Append one unique fragment. Return False once the char cap is full."""
    if not fragment or fragment in state.seen:
        return True
    separator_cost = 1 if state.fragments else 0
    remaining = max_chars - state.char_count - separator_cost
    if remaining <= 0:
        state.limit_reason = state.limit_reason or 'chars'
        return False
    clipped = fragment[:remaining]
    if not clipped:
        state.limit_reason = state.limit_reason or 'chars'
        return False
    state.fragments.append(clipped)
    state.seen.add(fragment)
    state.char_count += separator_cost + len(clipped)
    if len(clipped) < len(fragment) or state.char_count >= max_chars:
        state.limit_reason = state.limit_reason or 'chars'
        return False
    return True


def _walk_uia_worker(root_factory: Callable[[], object], bounds: WalkBounds,
                     started: float, deadline: float,
                     stop_event: threading.Event,
                     state: _WalkState, clock: Callable[[], float],
                     initialize_com: bool,
                     priority_factory: Callable[[], list] | None,
                     slot,
                     completion_callback: Callable[[WindowWalkResult], None]
                     | None) -> None:
    """Traverse in a disposable daemon; the caller enforces the wall clock."""
    initialized = False
    try:
        if initialize_com:
            import pythoncom
            pythoncom.CoInitialize()
            initialized = True

        # The target is the foreground window, so its focused control is
        # often the richest semantic node (Terminal/Chrome documents expose
        # thousands of characters here). Harvest it and its ancestors first;
        # the remaining budget still performs the required window-root walk.
        if priority_factory is not None:
            try:
                priority_controls = priority_factory() or []
            except Exception:
                priority_controls = []
            for priority_depth, control in enumerate(priority_controls):
                if stop_event.is_set() or clock() >= deadline:
                    state.timed_out = True
                    state.limit_reason = state.limit_reason or 'time'
                    return
                if state.nodes_visited >= bounds.max_nodes:
                    state.limit_reason = state.limit_reason or 'nodes'
                    return
                state.nodes_visited += 1
                state.deepest_level = max(state.deepest_level, priority_depth)
                if _uia_bool(control, 'IsOffscreen'):
                    continue
                remaining = bounds.max_chars - state.char_count
                for fragment in _uia_text_fragments(control, remaining):
                    if stop_event.is_set() or clock() >= deadline:
                        state.timed_out = True
                        state.limit_reason = state.limit_reason or 'time'
                        return
                    if not _append_walk_fragment(
                            state, fragment, bounds.max_chars):
                        return

            # Once the active semantic branch already supplies 95% of the
            # character cap, a root traversal can improve coverage by at most
            # the remaining 5% while reintroducing slow provider calls. Stop
            # deterministically and keep the hot-path tail short.
            if state.char_count >= int(bounds.max_chars * 0.95):
                state.limit_reason = state.limit_reason or 'priority_saturated'
                return

        root = root_factory()
        if root is None:
            return
        queue = deque([(root, 0)])

        while queue and not stop_event.is_set():
            if clock() >= deadline:
                state.timed_out = True
                state.limit_reason = state.limit_reason or 'time'
                break
            if state.nodes_visited >= bounds.max_nodes:
                state.limit_reason = state.limit_reason or 'nodes'
                break

            control, depth = queue.popleft()
            state.nodes_visited += 1
            state.deepest_level = max(state.deepest_level, depth)

            # Off-screen subtrees cannot contribute visible text. Password
            # nodes are never harvested, although their non-password siblings
            # remain eligible.
            if _uia_bool(control, 'IsOffscreen'):
                continue

            remaining = bounds.max_chars - state.char_count
            for fragment in _uia_text_fragments(control, remaining):
                if stop_event.is_set() or clock() >= deadline:
                    state.timed_out = True
                    state.limit_reason = state.limit_reason or 'time'
                    break
                if not _append_walk_fragment(state, fragment, bounds.max_chars):
                    break
            if state.limit_reason == 'chars' or state.timed_out:
                break

            if depth >= bounds.max_depth:
                state.limit_reason = state.limit_reason or 'depth'
                continue

            try:
                children = control.GetChildren() or []
            except Exception:
                children = []
            if stop_event.is_set() or clock() >= deadline:
                state.timed_out = True
                state.limit_reason = state.limit_reason or 'time'
                break
            for child in children:
                queue.append((child, depth + 1))
    except Exception as e:
        state.error = f"{type(e).__name__}: {e}"
    finally:
        if initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
        if completion_callback is not None and state.fragments:
            completed_fragments = list(state.fragments)
            try:
                completion_callback(WindowWalkResult(
                    text='\n'.join(completed_fragments),
                    fragments=completed_fragments,
                    nodes_visited=state.nodes_visited,
                    deepest_level=state.deepest_level,
                    elapsed_ms=max(0.0, (clock() - started) * 1000.0),
                    timed_out=state.timed_out,
                    limit_reason=state.limit_reason,
                    error=state.error,
                ))
            except Exception:
                pass
        slot.release()


def walk_uia_tree(root_factory: Callable[[], object],
                  bounds: WalkBounds | None = None, *,
                  priority_factory: Callable[[], list] | None = None,
                  initialize_com: bool = True,
                  clock: Callable[[], float] = time.perf_counter,
                  completion_callback: Callable[[WindowWalkResult], None]
                  | None = None) -> WindowWalkResult:
    """Harvest a UIA tree and return by the configured deadline.

    The traversal itself is isolated in a daemon because an individual UIA COM
    call can block past an in-loop deadline check. Two independently accounted
    workers may be live, so one timed-out COM call cannot starve the next
    dictation. If both permits are poisoned, callers still fail open instead of
    accumulating abandoned threads.
    """
    bounds = _normalized_walk_bounds(bounds)
    started = clock()
    slot_index, slot = _acquire_uia_walk_slot()
    if slot is None:
        return WindowWalkResult(
            elapsed_ms=max(0.0, (clock() - started) * 1000.0),
            limit_reason='busy',
            skipped_busy=True,
        )

    deadline = started + (bounds.budget_ms / 1000.0)
    worker_deadline = deadline
    if completion_callback is not None:
        # The caller still joins only to `deadline`. The already-accounted
        # worker may use a short off-path tail to finish a bounded snapshot for
        # later dictations; no additional thread or permit is created.
        worker_deadline += _UIA_CACHE_FILL_BUDGET_MS / 1000.0
    stop_event = threading.Event()
    state = _WalkState()
    worker = threading.Thread(
        target=_walk_uia_worker,
        args=(root_factory, bounds, started, worker_deadline, stop_event,
              state, clock, initialize_com, priority_factory, slot,
              completion_callback),
        name=f'ctx-uia-walk-{slot_index}',
        daemon=True,
    )
    try:
        worker.start()
    except Exception:
        slot.release()
        raise

    worker.join(timeout=max(0.0, deadline - clock()))
    worker_alive = worker.is_alive()
    if worker_alive and completion_callback is None:
        stop_event.set()

    fragments = list(state.fragments)
    return WindowWalkResult(
        text='\n'.join(fragments),
        fragments=fragments,
        nodes_visited=state.nodes_visited,
        deepest_level=state.deepest_level,
        elapsed_ms=max(0.0, (clock() - started) * 1000.0),
        timed_out=state.timed_out or worker_alive,
        limit_reason=state.limit_reason or ('time' if worker_alive else ''),
        error=state.error,
        worker_slot=slot_index,
    )


def capture_window_walk(hwnd, bounds: WalkBounds | None = None,
                        root_factory: Callable[[], object] | None = None,
                        *, initialize_com: bool = True) -> ContentCapture:
    """Capture visible text from the UIA tree rooted at a window handle."""
    bounds = _normalized_walk_bounds(bounds)
    priority_factory = None
    if root_factory is None:
        def root_factory():
            import uiautomation as auto
            return auto.ControlFromHandle(hwnd)

        def priority_factory():
            # `detect_context_async` already enforces this identity check.
            # Repeat it so direct callers cannot borrow another window's text.
            if hwnd and _user32.GetForegroundWindow() != hwnd:
                return
            import uiautomation as auto
            focused = auto.GetFocusedControl()
            if focused is not None:
                # The focused semantic control is usually the richest branch.
                # Do not chase its parents: Chromium can spend the entire
                # deadline in GetParentControl, while the root BFS below is a
                # faster complementary source for the rest of the page.
                yield focused

    now = time.monotonic()
    prior_snapshot = _cached_window_walk(hwnd, WindowWalkResult(), now)

    def remember_completed(completed: WindowWalkResult) -> None:
        _remember_window_walk(hwnd, completed, time.monotonic())

    # A cap-saturated fresh snapshot cannot be made more complete under these
    # bounds. Keep attempting the normal hot refresh for current text, but do
    # not let redundant off-path fills occupy permits after its deadline.
    completion_callback = remember_completed
    if (prior_snapshot is not None
            and len(prior_snapshot.text) >= bounds.max_chars):
        completion_callback = None

    walk = walk_uia_tree(root_factory, bounds,
                         priority_factory=priority_factory,
                         initialize_com=initialize_com,
                         completion_callback=completion_callback)
    now = time.monotonic()
    cached = None
    if walk.skipped_busy or walk.timed_out or not walk.text:
        cached = _cached_window_walk(hwnd, walk, now)
    if (cached is not None
            and len(cached.text) >= len(walk.text)):
        walk = cached
    elif walk.text:
        _remember_window_walk(hwnd, walk, now)
    return ContentCapture(text=walk.text, source='window_walk', walk=walk)


def capture_application_context(process_name: str, target_hwnd,
                                strategy: str,
                                bounds: WalkBounds) -> ContentCapture:
    """Route Outlook to COM and all other/fallback reads to configured UIA."""
    outlook_capture = ContentCapture()
    if process_name.upper() == 'OUTLOOK.EXE':
        outlook_capture = capture_outlook_context(
            max_chars=bounds.max_chars, target_hwnd=target_hwnd)
        if outlook_capture.text:
            return outlook_capture

    if strategy == 'focused':
        fallback = ContentCapture(
            text=read_nearby_text(max_chars=bounds.max_chars),
            source='focused',
        )
    else:
        fallback = capture_window_walk(target_hwnd, bounds=bounds)

    # A partial Outlook capture may have structured names even if no renderable
    # body was available. Preserve them when falling back to UIA.
    if outlook_capture.source:
        _merge_unique_names(fallback.proper_nouns,
                            outlook_capture.proper_nouns)
        _merge_unique_names(fallback.email_recipient_names,
                            outlook_capture.email_recipient_names)
        _merge_unique_names(fallback.email_recipient_names_to,
                            outlook_capture.email_recipient_names_to)
        _merge_unique_names(fallback.email_recipient_names_cc,
                            outlook_capture.email_recipient_names_cc)
        fallback.participant_identity_verified = \
            outlook_capture.participant_identity_verified
        fallback.email_subject = outlook_capture.email_subject
        fallback.email_sender_name = outlook_capture.email_sender_name
        fallback.email_sender_addr = outlook_capture.email_sender_addr
        fallback.source = f"outlook_com+{fallback.source}"
    return fallback


def detect_window(hwnd=None) -> tuple[str, str]:
    """Return (process_name, window_title) of the given window.

    #80: callers that captured the press-time HWND pass it here, so a
    delayed background detection still describes the window the user was
    dictating into. Falls back to the current foreground window.
    """
    if not hwnd:
        hwnd = _user32.GetForegroundWindow()

    # Window title
    length = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value

    # Process name
    pid = ctypes.wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process_name = ''
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            exe_buf = ctypes.create_unicode_buffer(260)
            size = ctypes.wintypes.DWORD(260)
            kernel32.QueryFullProcessImageNameW(handle, 0, exe_buf, ctypes.byref(size))
            kernel32.CloseHandle(handle)
            process_name = exe_buf.value.split('\\')[-1]
    except Exception:
        pass

    return process_name, title


def apply_rules(process_name: str) -> str:
    """Level 1: instant mode selection from process name."""
    return APP_RULES.get(process_name, 'dictation')


def _extract_vocabulary_with_gemma(process_name: str, window_title: str, nearby_text: str) -> str:
    """Level 2: ask Gemma to extract names/terms from the window context."""
    try:
        from postprocessing.ai_processor import AIProcessor
        if AIProcessor._shared_llm is None:
            return ''

        prompt = (
            "Extract proper nouns, names, and key terms the user is likely to "
            "dictate based on this app context. Return ONLY a comma-separated list. "
            "If none found, return empty string. Be brief."
        )
        # Sanitize to ASCII — llama.cpp Q8_0 can crash on certain Unicode
        safe_title = window_title.encode('ascii', errors='replace').decode('ascii')
        parts = [f"App: {process_name}", f"Title: {safe_title}"]
        if nearby_text:
            safe_content = nearby_text[:200].encode('ascii', errors='replace').decode('ascii')
            parts.append(f"Content: {safe_content}")
        user_msg = '\n'.join(parts)

        with AIProcessor._llm_lock:
            response = AIProcessor._shared_llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": user_msg},
                ],
                max_tokens=64,
                temperature=0.0,
            )
        result = response['choices'][0]['message']['content'].strip()
        result = result.strip('"\'[]')
        if len(result) > 200:
            result = ''
        logger.debug("Context vocabulary: '%s' -> '%s'", window_title[:50], result)
        return result
    except Exception as e:
        logger.debug("Context vocabulary extraction failed: %s", e)
        return ''


# ---------------------------------------------------------------------------
# #13 — Language detection from context text
# ---------------------------------------------------------------------------

def _detect_context_language(text: str, allowed_languages: set[str] | None = None) -> str:
    """Detect the language of the context text (email body, document, etc.).

    Returns an ISO-639-1 code (e.g. 'en', 'sv') if confident, '' otherwise.
    Only returns languages in `allowed_languages` — we don't want to suggest
    Arabic just because a quoted email has an Arabic signature block.

    If allowed_languages is None, reads from ConfigManager (primary + secondary).
    Pass explicitly in tests or when ConfigManager isn't available.
    """
    if not text or len(text) < 40:
        return ''  # too short for reliable detection
    try:
        from langdetect import detect, DetectorFactory
        DetectorFactory.seed = 0  # deterministic
        # Use just the first 500 chars — enough for language, avoids noise
        # from quoted reply history (which may be in a different language).
        sample = text[:500]
        detected = detect(sample)

        # Only accept if it's one of the user's configured languages
        if allowed_languages is None:
            primary = ConfigManager.get_config_value('language_options', 'primary') or 'en'
            secondary = ConfigManager.get_config_value('language_options', 'secondary') or ''
            allowed_languages = {primary, secondary} - {''}

        if detected in allowed_languages:
            return detected
        return ''
    except Exception:
        return ''


# ---------------------------------------------------------------------------
# #13 — Style/formality detection from context
# ---------------------------------------------------------------------------

# Indicators of formal tone (case-insensitive patterns)
_FORMAL_INDICATORS = [
    r'\bDear\b', r'\bProfessor\b', r'\bDr\.\b', r'\bKind regards\b',
    r'\bBest regards\b', r'\bSincerely\b', r'\bRespectfully\b',
    r'\bTo whom it may concern\b',
    # Swedish formal
    r'\bMed vänlig hälsning\b', r'\bMed vänliga hälsningar\b',
    r'\bHögaktningsfullt\b', r'\bBästa\b',
]

# Indicators of casual tone
_CASUAL_INDICATORS = [
    r'\bHey\b', r'\bHi!\b', r'\bHi there\b', r'\bThanks!\b',
    r'\bCheers\b', r'\bno worries\b', r'\bsounds good\b',
    r'\bawesome\b', r'\bcool\b', r'\bbtw\b', r'\bfyi\b',
    # Swedish casual
    r'\bHej!\b', r'\bHejsan\b', r'\bTack!\b', r'\bKram\b',
    r'\bPuss\b', r'\bSkål\b',
]

# Apps that are inherently casual
_CASUAL_APPS = {'slack.exe', 'ms-teams.exe', 'Teams.exe', 'discord.exe'}

# Apps that are inherently neutral (no style suggestion)
_NEUTRAL_APPS = {'Code.exe', 'Code - Insiders.exe', 'cursor.exe',
                 'powershell.exe', 'WindowsTerminal.exe', 'cmd.exe'}


def _detect_style(process_name: str, text: str) -> str:
    """Detect the formality level from context.

    Returns 'formal', 'casual', or 'neutral'. Uses:
    1. App-level rules (Slack → casual, VS Code → neutral)
    2. Text-level heuristics (greeting patterns, sign-off patterns)

    Defaults to 'neutral' if no strong signal.
    """
    # App-level shortcut
    if process_name in _CASUAL_APPS:
        return 'casual'
    if process_name in _NEUTRAL_APPS:
        return 'neutral'

    if not text or len(text) < 20:
        return 'neutral'

    # Count formal vs casual indicators in the text
    text_lower = text[:1000]  # only look at the top
    formal_count = sum(1 for pat in _FORMAL_INDICATORS if re.search(pat, text_lower, re.IGNORECASE))
    casual_count = sum(1 for pat in _CASUAL_INDICATORS if re.search(pat, text_lower, re.IGNORECASE))

    if formal_count > casual_count and formal_count >= 1:
        return 'formal'
    if casual_count > formal_count and casual_count >= 1:
        return 'casual'
    return 'neutral'


def detect_context_async(target_hwnd=None) -> tuple[ContextResult, Future | None]:
    """Detect context: Level 1 instantly, Level 2+3 in background.

    Returns (instant_result, vocabulary_future). The future resolves
    during recording time — check it before Gemma filler cleanup.

    #80: when target_hwnd is given (the press-time foreground window),
    process/title come from that snapshot, and the content reads (Outlook
    COM, UIA — both target the CURRENT focus) only run while the focus
    still matches the snapshot. If the user has alt-tabbed away, we skip
    content rather than read the wrong window.
    """
    process_name, window_title = detect_window(target_hwnd)
    mode = apply_rules(process_name)

    # Level 3: read ephemeral text from the active app.
    #
    # Reader capability determines whether a focus change blocks capture.
    # A reader which addresses the current
    # focus would read the wrong window after an alt-tab. That is a property of
    # the READER, not of the dictation: Outlook COM selects its item by
    # press-time HWND (`_select_active_mail_item`), and the UIA window walk
    # takes the HWND as its root. Those two cannot read the wrong surface, so
    # they keep running; only the `focused` strategy — `read_nearby_text()`,
    # which asks UIA for whatever control has focus NOW — stays gated.
    #
    # Capture is not authority. Recipient-tier trust still requires
    # `participant_identity_verified` (a still-focused matching Inspector), so
    # a focus change demotes To:/Cc: to ambient names rather than losing them.
    read_content = ConfigManager.get_config_value('context_agent', 'read_content')
    nearby_text = ''
    content_capture = ContentCapture()
    focus_unchanged = (target_hwnd is None
                       or _user32.GetForegroundWindow() == target_hwnd)
    is_outlook_process = process_name.upper() == 'OUTLOOK.EXE'
    may_read = (read_content is None or read_content) and (
        focus_unchanged or is_outlook_process)
    if (read_content is None or read_content) and not may_read:
        logger.info("Context: focus moved since hotkey press — skipping content read")
    if may_read:
        strategy = ConfigManager.get_config_value(
            'context_agent', 'capture_strategy') or 'window_walk'
        if strategy not in ('focused', 'window_walk'):
            logger.warning("Context: invalid capture_strategy=%r; using window_walk",
                           strategy)
            strategy = 'window_walk'
        if not focus_unchanged and strategy == 'focused':
            # `focused` reads whatever control has focus NOW, so after an
            # alt-tab it is the one reader that could return another
            # application's text. Downgrade to the HWND-bound walk instead of
            # abandoning the press-time Outlook window.
            logger.info("Context: focus moved — using window_walk instead of "
                        "the focused reader")
            strategy = 'window_walk'
        bounds = _config_walk_bounds()
        capture_hwnd = target_hwnd or _user32.GetForegroundWindow()
        content_capture = capture_application_context(
            process_name, capture_hwnd, strategy, bounds)
        nearby_text = content_capture.text
        if content_capture.walk is not None:
            walk = content_capture.walk
            logger.info(
                "Context UIA: nodes=%d depth=%d chars=%d elapsed=%.1fms "
                "limit=%s timeout=%s",
                walk.nodes_visited, walk.deepest_level, len(walk.text),
                walk.elapsed_ms, walk.limit_reason or 'none', walk.timed_out)

    # #13 — detect language and style from context
    suggested_language = _detect_context_language(nearby_text)
    style = _detect_style(process_name, nearby_text)

    result = ContextResult(
        process_name=process_name,
        window_title=window_title,
        nearby_text=nearby_text,
        mode=mode,
        suggested_language=suggested_language,
        style=style,
        email_subject=content_capture.email_subject,
        email_sender_name=content_capture.email_sender_name,
        email_sender_addr=content_capture.email_sender_addr,
        email_recipient_names=(
            list(content_capture.email_recipient_names or [])
            if content_capture.participant_identity_verified else []
        ),
        # Role-split recipients follow the SAME authority gate as the combined
        # list above: unverified recipients are ambient evidence only, and must
        # never reach the harness's relaxed recipient tier.
        email_recipient_names_to=(
            list(content_capture.email_recipient_names_to or [])
            if content_capture.participant_identity_verified else []
        ),
        email_recipient_names_cc=(
            list(content_capture.email_recipient_names_cc or [])
            if content_capture.participant_identity_verified else []
        ),
        participant_identity_verified=bool(
            content_capture.participant_identity_verified),
        capture_source=content_capture.source,
    )

    lang_tag = f", lang={suggested_language}" if suggested_language else ""
    style_tag = f", style={style}" if style != "neutral" else ""
    logger.info("Context: process=%s mode=%s%s%s source=%s chars=%d",
                process_name, mode, lang_tag, style_tag,
                content_capture.source or 'none', len(nearby_text))

    # Level 2: extract proper nouns via regex (instant, no model)
    from vocabulary_matcher import extract_proper_nouns
    all_text = f"{window_title} {nearby_text}"
    corpus_nouns = extract_proper_nouns(all_text)
    nouns = list(corpus_nouns)
    _merge_unique_names(nouns, content_capture.proper_nouns)

    # The global Outlook roster is deliberately NOT merged here. It is loaded
    # once by vocabulary_matcher as lowercase protection tokens, but it may not
    # become a substitution target merely because a contact exists somewhere
    # in Outlook. Only entities from this active surface plus structured To/Cc
    # names are request-scoped targets; unrelated contacts are not.

    result.vocabulary_boost = ', '.join(nouns) if nouns else ''
    result.proper_nouns = nouns
    result.corpus_proper_nouns = corpus_nouns

    return result, None  # no background future needed — extraction is instant


def resolve_context(result: ContextResult, future: Future | None, timeout: float = 0.5) -> ContextResult:
    """Resolve the vocabulary future if it's done, with a short timeout."""
    if future is not None:
        try:
            vocab = future.result(timeout=timeout)
            if vocab:
                result.vocabulary_boost = vocab
                logger.debug("Context vocabulary: %s", vocab)
        except Exception:
            pass
    return result
