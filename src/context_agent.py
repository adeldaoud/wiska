"""Agentic context awareness — detects what the user is doing and adapts dictation.

Runs in parallel with recording so there's zero additional latency.
Level 1 (instant): rule-based mode selection from process name.
Level 2 (during recording): Gemma extracts vocabulary from window title + content.
Level 3 (optional): reads actual text content from focused control via UI Automation.
"""

import ctypes
import ctypes.wintypes
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, Future
from dataclasses import dataclass, field

from utils import ConfigManager

logger = logging.getLogger("localwisper")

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
    # #13 — agentic context awareness
    suggested_language: str = ''   # ISO-639-1 code detected from context text ('' = no suggestion)
    style: str = 'neutral'        # 'formal', 'casual', 'neutral'
    # Email metadata extracted from context (for corpus logging)
    email_subject: str = ''
    email_sender_name: str = ''
    email_sender_addr: str = ''
    email_message_id: str = ''


_executor = ThreadPoolExecutor(max_workers=1)
_user32 = ctypes.WinDLL('user32', use_last_error=True)


OL_CLASS_MAIL = 43  # olMail — value of MailItem.Class


def get_active_mail_item():
    """Return (item, source) for the most relevant Outlook MailItem.

    Priority:
      1. ActiveInspector — the open compose/read window (correct for replies)
      2. Explorer.Selection — the email highlighted in the inbox list

    `source` is 'inspector' or 'selection'. Returns (None, None) if nothing
    suitable is open. All exceptions absorbed.

    The Inspector-first preference is critical: when you open a reply draft,
    the inbox list may still show an unrelated email as 'selected'. Reading
    from Explorer.Selection in that state writes incorrect metadata.
    """
    try:
        import pythoncom
        pythoncom.CoInitialize()
        import win32com.client
        outlook = win32com.client.Dispatch('Outlook.Application')

        # 1. Prefer the open compose window (this covers reply drafts)
        try:
            inspector = outlook.ActiveInspector()
            if inspector is not None:
                item = inspector.CurrentItem
                if item is not None and getattr(item, 'Class', 0) == OL_CLASS_MAIL:
                    return item, 'inspector'
        except Exception:
            pass

        # 2. Fall back to the inbox selection (reading an email, not composing)
        try:
            explorer = outlook.ActiveExplorer()
            if explorer is not None and explorer.Selection and explorer.Selection.Count > 0:
                item = explorer.Selection.Item(1)
                if getattr(item, 'Class', 0) == OL_CLASS_MAIL:
                    return item, 'selection'
        except Exception:
            pass
    except Exception:
        pass
    return None, None


def parse_original_sender_from_body(body: str) -> tuple[str, str]:
    """Extract the original sender (name, email) from a reply draft's quoted body.

    A reply draft contains the quoted original email, typically prefixed by
    one of these headers that Outlook injects:
        From: Nils Anden <nils.anden@example.edu>
        From: Nils Anden [mailto:nils.anden@example.edu]
        Från: Nils Anden <nils.anden@example.edu>     (Swedish Outlook)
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


def read_outlook_email(max_chars: int = 3000) -> str:
    """Read the body of the active/selected Outlook email via COM.

    Uses Inspector (compose window) first, then Explorer.Selection. This
    matters for reply drafts, where the inbox selection may be unrelated to
    what the user is actually writing.
    """
    try:
        item, source = get_active_mail_item()
        if item is None:
            return ''

        body = item.Body or ''
        subject = item.Subject or ''

        # For reply drafts we pull the original sender from the quoted body
        # because the draft's own SenderName is the current user (not useful).
        is_reply = source == 'inspector' and subject.lower().startswith(
            ('re:', 'fwd:', 'fw:', 'sv:', 'vs:')
        )

        parts = []
        if is_reply:
            orig_name, orig_addr = parse_original_sender_from_body(body)
            if orig_name:
                parts.append(f"From: {orig_name}" + (f" <{orig_addr}>" if orig_addr else ""))
        else:
            sender = getattr(item, 'SenderName', '') or ''
            if sender:
                parts.append(f"From: {sender}")

        if subject:
            parts.append(f"Subject: {subject}")
        parts.append(body[:max_chars])
        text = '\n'.join(parts)

        # Content-free at INFO; the subject only appears at DEBUG so default
        # logs never carry email content.
        logger.info("Outlook COM: read %d chars (via %s%s)",
                    len(text), source, ', reply-draft' if is_reply else '')
        logger.debug("Outlook COM subject: '%s'",
                     subject[:40].encode('ascii', errors='replace').decode('ascii'))
        return text[:max_chars]
    except Exception as e:
        logger.error("Outlook COM read failed: %s: %s", type(e).__name__, e)
    return ''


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
    content rather than read the wrong window (design review).
    """
    process_name, window_title = detect_window(target_hwnd)
    mode = apply_rules(process_name)

    # Level 3: read text from the active app
    read_content = ConfigManager.get_config_value('context_agent', 'read_content')
    nearby_text = ''
    focus_unchanged = (target_hwnd is None
                       or _user32.GetForegroundWindow() == target_hwnd)
    if not focus_unchanged:
        logger.info("Context: focus moved since hotkey press — skipping content read")
    if (read_content is None or read_content) and focus_unchanged:
        if process_name.upper() == 'OUTLOOK.EXE':
            nearby_text = read_outlook_email(max_chars=3000)
        if not nearby_text:
            nearby_text = read_nearby_text(max_chars=3000)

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
    )

    content_preview = nearby_text[:60].replace('\n', ' ') if nearby_text else '(none)'
    safe_title = window_title[:40].encode('ascii', errors='replace').decode('ascii')
    safe_content = content_preview.encode('ascii', errors='replace').decode('ascii')
    lang_tag = f", lang={suggested_language}" if suggested_language else ""
    style_tag = f", style={style}" if style != "neutral" else ""
    logger.debug("Context: %s | %s -> mode=%s%s%s | content=%s",
                process_name, safe_title, mode, lang_tag, style_tag, safe_content)

    # Level 2: extract proper nouns via regex (instant, no model)
    from vocabulary_matcher import extract_proper_nouns
    all_text = f"{window_title} {nearby_text}"
    nouns = extract_proper_nouns(all_text)

    # Level 2b: merge onboarded vocabulary from Outlook scan (#56).
    # These are full compound names ("Mei-Lin Zhang", not "Mei", "Zhang")
    # extracted from the user's Contacts + Sent Items. Loaded once at
    # startup, cached in memory.
    try:
        corpus_path = ConfigManager.get_config_value('corpus_options', 'path') or '~/wiska-corpus'
        from vocabulary_onboarding import get_vocabulary_as_list
        onboarded = get_vocabulary_as_list(corpus_path)
        if onboarded:
            # Add onboarded names that aren't already in the context nouns
            existing_lower = {n.lower() for n in nouns}
            for term in onboarded:
                if term.lower() not in existing_lower:
                    nouns.append(term)
    except Exception as e:
        logger.debug("onboarded vocabulary not loaded: %s", e)

    result.vocabulary_boost = ', '.join(nouns) if nouns else ''
    result.proper_nouns = nouns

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
