import os
import sys

# Guard against pythonw.exe (GUI subsystem) having sys.stdout / sys.stderr == None.
# tqdm progress bars in huggingface_hub downloads crash otherwise on first run
# when models aren't yet cached locally (issue #28 bug 1).
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w')

# Load native inference runtimes before PyQt5. On Windows, Qt's bundled DLLs
# can otherwise shadow ONNX Runtime's dependencies and make the default
# Parakeet backend fail with a DLL initialization error.
import onnxruntime  # noqa: F401

# If the optional diarization extra is installed, load torch before PyQt5 for
# the same reason: Qt's DLLs can shadow torch's c10.dll on Windows.
try:
    import torch  # noqa: F401
except ImportError:
    torch = None

import ctypes
import ctypes.wintypes
import logging
import subprocess
import time
from logging.handlers import RotatingFileHandler

from audioplayer import AudioPlayer
from PyQt5.QtCore import QAbstractNativeEventFilter, QObject, QProcess, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication, QSystemTrayIcon, QMenu, QAction, QActionGroup, QMessageBox, QFileDialog

import threading
from concurrent.futures import Future

from audio_capture import AudioCapture
from context_agent import detect_context_async, resolve_context
from result_thread import ResultThread
from modes import ModeManager
from ui.main_window import MainWindow
from ui.settings_window import SettingsWindow
from ui.status_window import StatusWindow
from transcription import create_backend
from input_simulation import InputSimulator
from utils import ConfigManager, build_shell_argv

logger = logging.getLogger("wiska")
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WISKA_ICON = os.path.join(_REPO_ROOT, 'assets', 'wiska-logo.png')

def _detect_context_in_background(target_hwnd) -> Future:
    """#80: run context detection on a short-lived DAEMON thread.

    Daemon because a hung Outlook COM call must never block interpreter
    exit, and per-dictation because a hung read may only delay its own
    dictation, never queue behind a shared worker. The
    press-time HWND is passed so detection reads the window the user was
    actually dictating into, not whatever is foreground when the thread
    runs. COM is initialized inside the Outlook read path itself; the
    UIA fallback may return empty off the main thread, which degrades to
    contextless dictation.
    """
    fut: Future = Future()

    def _work():
        try:
            fut.set_result(detect_context_async(target_hwnd))
        except BaseException as e:
            fut.set_exception(e)

    threading.Thread(target=_work, name="ctx-detect", daemon=True).start()
    return fut

# ---------------------------------------------------------------------------
# Win32 RegisterHotKey + low-level keyboard hook for hold-to-record
# ---------------------------------------------------------------------------

WM_HOTKEY = 0x0312
WM_KEYUP = 0x0101
WM_SYSKEYUP = 0x0105
WH_KEYBOARD_LL = 13
MOD_ALT = 0x0001
MOD_CTRL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
HOTKEY_ID_ACTIVATE = 1

VK_MAP = {
    'F1': 0x70, 'F2': 0x71, 'F3': 0x72, 'F4': 0x73, 'F5': 0x74,
    'F6': 0x75, 'F7': 0x76, 'F8': 0x77, 'F9': 0x78, 'F10': 0x79,
    'F11': 0x7A, 'F12': 0x7B,
    'CAPSLOCK': 0x14, 'SCROLLLOCK': 0xAF, 'NUMLOCK': 0x90,
    'SPACE': 0x20, 'ENTER': 0x0D, 'TAB': 0x09, 'BACKSPACE': 0x08,
    'ESC': 0x1B, 'PAUSE': 0x13, 'INSERT': 0x2D, 'DELETE': 0x2E,
    'HOME': 0x24, 'END': 0x23, 'PAGEUP': 0x21, 'PAGEDOWN': 0x22,
    'UP': 0x26, 'DOWN': 0x28, 'LEFT': 0x25, 'RIGHT': 0x27,
}
for i, c in enumerate('ABCDEFGHIJKLMNOPQRSTUVWXYZ'):
    VK_MAP[c] = 0x41 + i
for i in range(10):
    VK_MAP[str(i)] = 0x30 + i


def parse_hotkey_combo(combo_string: str) -> tuple:
    modifiers = MOD_NOREPEAT
    vk_code = 0
    for part in combo_string.upper().split('+'):
        part = part.strip()
        if part in ('CTRL', 'CONTROL'):
            modifiers |= MOD_CTRL
        elif part == 'SHIFT':
            modifiers |= MOD_SHIFT
        elif part == 'ALT':
            modifiers |= MOD_ALT
        elif part in VK_MAP:
            vk_code = VK_MAP[part]
    return modifiers, vk_code


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def nativeEventFilter(self, eventType, message):
        try:
            if eventType == b'windows_generic_MSG':
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID_ACTIVATE:
                    self.callback()
                    return True, 0
        except Exception:
            pass
        return False, 0


# Low-level keyboard hook for detecting key-UP (hold-to-record support)
class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ('vkCode', ctypes.wintypes.DWORD),
        ('scanCode', ctypes.wintypes.DWORD),
        ('flags', ctypes.wintypes.DWORD),
        ('time', ctypes.wintypes.DWORD),
        ('dwExtraInfo', ctypes.POINTER(ctypes.c_ulong)),
    ]

HOOKPROC = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_int,
    ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM,
)


_user32 = ctypes.WinDLL('user32', use_last_error=True)
_user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int, HOOKPROC, ctypes.wintypes.HINSTANCE, ctypes.wintypes.DWORD,
]
_user32.SetWindowsHookExW.restype = ctypes.c_void_p
_user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
_user32.UnhookWindowsHookEx.restype = ctypes.wintypes.BOOL
_user32.CallNextHookEx.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM,
]
_user32.CallNextHookEx.restype = ctypes.c_long
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short


WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104


class KeyHook:
    """Low-level keyboard hook for hotkey detection.

    Two modes:
    - suppress=False (default): only watches key-UP and calls on_release.
      Used alongside RegisterHotKey which handles key-down.
    - suppress=True: intercepts BOTH key-down and key-up, suppressing them
      so the OS never sees the key. Calls on_press for down and on_release
      for up. Required for keys like CapsLock where RegisterHotKey cannot
      prevent the caps-toggle side effect.
    """

    def __init__(self, target_vk: int, on_press=None, on_release=None, on_edit_press=None, suppress=False):
        self.target_vk = target_vk
        self.on_press = on_press
        self.on_release = on_release
        self.on_edit_press = on_edit_press
        self.suppress = suppress
        self._hook = None
        self._proc = HOOKPROC(self._hook_cb)

    def install(self):
        self._hook = _user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, None, 0,
        )
        if not self._hook:
            logger.error("Failed to install WH_KEYBOARD_LL hook (err=%d)", ctypes.get_last_error())

    def uninstall(self):
        if self._hook:
            _user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    @staticmethod
    def _post(handler):
        """Defer a handler off the hook procedure (#80).

        Windows silently removes a WH_KEYBOARD_LL hook whose callback
        exceeds LowLevelHooksTimeout (~300 ms) — no error, no log. The
        handlers do Outlook COM / clipboard work that can blow that budget,
        which is the root cause of the intermittent dead-CapsLock bug.
        The hook is installed on the Qt main thread, so singleShot(0, ...)
        runs the handler on the next event-loop turn, after this callback
        has already returned. Deferral latency is instrumented: audio
        pre-roll covers 500 ms, so a busier event loop than that would
        lose early speech, so long deferrals are logged.
        """
        t0 = time.perf_counter()

        def _run():
            delay_ms = (time.perf_counter() - t0) * 1000
            if delay_ms > 300:
                logger.warning(
                    "hook handler deferred %.0f ms — event loop busy; audio "
                    "pre-roll covers 500 ms (#80)", delay_ms)
            handler()

        try:
            QTimer.singleShot(0, _run)
        except Exception as e:
            # No Qt event loop: DROP rather than run inline — inline work in
            # the hook procedure is the exact failure mode this path removes.
            logger.error("hook handler dropped — cannot defer (%s)", e)

    def _hook_cb(self, nCode, wParam, lParam):
        t0 = time.perf_counter()
        try:
            if nCode >= 0:
                kb = KBDLLHOOKSTRUCT.from_address(lParam)
                if kb.vkCode == self.target_vk:
                    # Skip injected/simulated events (from our _force_capslock_off)
                    LLKHF_INJECTED = 0x00000010
                    if kb.flags & LLKHF_INJECTED:
                        return _user32.CallNextHookEx(None, nCode, wParam, lParam)

                    VK_SHIFT = 0x10
                    shift_held = bool(_user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)

                    if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        if shift_held and self.on_edit_press:
                            self._post(self.on_edit_press)
                        elif self.on_press:
                            self._post(self.on_press)
                        if self.suppress:
                            return 1
                    elif wParam in (WM_KEYUP, WM_SYSKEYUP):
                        if self.on_release:
                            self._post(self.on_release)
                        if self.suppress:
                            return 1
            return _user32.CallNextHookEx(None, nCode, wParam, lParam)
        finally:
            dt_ms = (time.perf_counter() - t0) * 1000
            if dt_ms > 50:
                logger.warning(
                    "hook callback took %.0f ms — budget is ~300 ms before "
                    "Windows silently removes the hook (#80)", dt_ms)


# ---------------------------------------------------------------------------
# File transcription thread (unchanged)
# ---------------------------------------------------------------------------

class FileTranscriptionThread(QThread):
    progress = pyqtSignal(float, str)
    finished_signal = pyqtSignal(str)
    error_signal = pyqtSignal(str)

    def __init__(self, file_path, transcription_config, diarization_config, formatting_config):
        super().__init__()
        self.file_path = file_path
        self.transcription_config = transcription_config
        self.diarization_config = diarization_config
        self.formatting_config = formatting_config

    def run(self):
        try:
            from file_transcriber.transcriber import transcribe_file
            result = transcribe_file(
                self.file_path,
                transcription_config=self.transcription_config,
                diarization_config=self.diarization_config,
                formatting_config=self.formatting_config,
                progress_callback=lambda f, m: self.progress.emit(f, m),
            )
            self.finished_signal.emit(result)
        except Exception as e:
            self.error_signal.emit(str(e))


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------

class WiskaApp(QObject):
    def __init__(self):
        super().__init__()
        self.app = QApplication(sys.argv)
        self.app.setWindowIcon(QIcon(_WISKA_ICON))
        self.is_transcribing_file = False
        self._hotkey_registered = False
        self._hotkey_filter = None
        self._keyup_hook = None
        self._hotkey_vk = 0
        self._ignore_next_capslock = False

        self._setup_logging()
        ConfigManager.initialize()
        log_level = ConfigManager.get_config_value('logging_options', 'level') or 'INFO'
        logging.getLogger("wiska").setLevel(getattr(logging, log_level, logging.INFO))

        # First line of every session's log: exactly which code is running (#113).
        # get_version() is the ONE git subprocess the synchronous startup path
        # is allowed to block on (<= 3 s worst case) — the tray needs this value
        # anyway. Branch and SHA are resolved later, off the main thread, by
        # _record_version_provenance(). Guarded: a version lookup must never be
        # able to kill a headless pythonw launch.
        try:
            from version_info import get_version
            logger.info("Wiska %s", get_version())
        except Exception as e:
            logger.debug("version banner failed (non-fatal): %s", e)

        self.settings_window = SettingsWindow()
        self.settings_window.settings_closed.connect(self.on_settings_closed)
        # Defer restart by 100ms so the Settings dialog and QMessageBox
        # close cleanly before restart_app calls QApplication.quit().
        # Without this, Qt segfaults because the dialog is still alive
        # in the event loop when cleanup() destroys the app. See #54.
        from PyQt5.QtCore import QTimer
        self.settings_window.settings_saved.connect(
            lambda: QTimer.singleShot(100, self.restart_app)
        )

        if ConfigManager.config_file_exists():
            self.initialize_components()
        else:
            print('No valid configuration file found. Opening settings window...')
            self.settings_window.show()

    def _setup_logging(self):
        log_dir = os.path.join(os.path.dirname(__file__), '..', 'logs')
        os.makedirs(log_dir, exist_ok=True)
        lg = logging.getLogger("wiska")
        lg.setLevel(logging.INFO)
        handler = RotatingFileHandler(
            os.path.join(log_dir, "wiska.log"),
            maxBytes=10 * 1024 * 1024, backupCount=3,
        )
        fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
        handler.setFormatter(fmt)
        lg.addHandler(handler)
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        lg.addHandler(console)

    def initialize_components(self):
        self.input_simulator = InputSimulator()

        # Mode manager
        self.mode_manager = ModeManager()

        # Transcription model — used for file transcription (tray → Transcribe File).
        # Lazy-loaded on first use when dictation uses a separate backend (#68).
        transcription_config = {
            'backend': 'whisper',
            'model_size': ConfigManager.get_config_value('model_options', 'local', 'model'),
            'device': ConfigManager.get_config_value('model_options', 'local', 'device'),
            'compute_type': ConfigManager.get_config_value('model_options', 'local', 'compute_type'),
        }
        self.transcription_backend = create_backend(transcription_config)
        self._transcription_config = transcription_config
        self._transcription_loaded = False

        # Faster backend for live dictation (Parakeet or smaller Whisper)
        dictation_backend_name = ConfigManager.get_config_value('recording_options', 'dictation_backend')
        dictation_model = ConfigManager.get_config_value('recording_options', 'dictation_model')
        if dictation_backend_name and dictation_backend_name != 'whisper':
            # Dictation uses a separate backend (e.g. Parakeet) — lazy-load Whisper
            dictation_config = {'backend': dictation_backend_name, 'compute_type': 'int8'}
            logger.info("Loading dictation backend: %s", dictation_backend_name)
            self.dictation_backend = create_backend(dictation_config)
            self.dictation_backend.load_model(dictation_config)
            logger.info("Skipping Whisper preload — file transcription will lazy-load on first use (#68)")
        elif dictation_model and dictation_model != transcription_config['model_size']:
            dictation_config = {**transcription_config, 'model_size': dictation_model}
            logger.info("Loading dictation model: %s", dictation_model)
            self.dictation_backend = create_backend(dictation_config)
            self.dictation_backend.load_model(dictation_config)
            logger.info("Skipping Whisper preload — file transcription will lazy-load on first use (#68)")
        else:
            # Dictation IS whisper — must load eagerly
            self.transcription_backend.load_model(transcription_config)
            self._transcription_loaded = True
            self.dictation_backend = self.transcription_backend

        self.result_thread = None

        # Pre-load the local LLM only when cleanup is explicitly enabled and
        # its provider is local. Fresh installs must not download this optional model.
        from postprocessing.ai_processor import AIProcessor, should_preload_local_model
        ai_config = ConfigManager.get_config_section('ai_processing') or {}
        provider = ai_config.get('provider', 'local')
        ai_enabled = bool(ai_config.get('enabled', False))
        if should_preload_local_model(ai_config):
            AIProcessor.preload()
        else:
            logger.info("Skipping Gemma preload (cleanup_enabled=%s, provider=%s)",
                        ai_enabled, provider)

        # Session prewarms below are gated on the enabled flag: with Smart
        # Cleanup off, spawning an authenticated cloud session at startup
        # would be an un-opted-in network call.
        # Pre-warm the persistent Claude CLI session if provider is claude_cli (#61)
        # — eats the 10-25s bootstrap in the background so the first user dictation
        # gets ~2-4s cleanup instead of 15s+.
        if provider == 'claude_cli' and ai_enabled:
            import threading as _t
            def _prewarm():
                try:
                    from postprocessing.ai_processor import _ClaudeCliSession
                    cli_model = ConfigManager.get_config_value('ai_processing', 'claude_cli_model') or 'haiku'
                    _ClaudeCliSession.get(model=cli_model)
                except Exception as e:
                    logger.debug("claude_cli prewarm failed (non-fatal): %s", e)
            _t.Thread(target=_prewarm, name="claude_cli_prewarm", daemon=True).start()

        # Phase 3+4 (#43): consolidate learned vocabulary from the configured
        # corpus, then load it into the fuzzy matcher. Happens at startup,
        # takes ~1-2s even on a large corpus. The event logger (Phase 2)
        # appends new data during use; this reload picks it all up.
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if corpus_cfg.get('enabled', False):
                _corpus_root = corpus_cfg.get('path', '~/wiska-corpus')
                _user_id = corpus_cfg.get('user_id', 'unknown')
                from learn_analyze import consolidate
                from pathlib import Path as _P
                consolidate(_P(_corpus_root).expanduser().resolve(), _user_id)
                from vocabulary_matcher import load_learned_vocabulary as _load_lv
                n = _load_lv(_corpus_root, _user_id)
                if n > 0:
                    logger.info("Loaded %d learned vocabulary entries", n)
        except Exception as e:
            logger.debug("learned vocabulary startup: %s (non-fatal)", e)

        # Custom dictionary (#117 D1): the ONE vocabulary file the user owns.
        # Read-only here and everywhere — no recompute path may ever write it,
        # unlike learned/ (rewritten just above) and vocabulary/outlook-*.json
        # (rewritten by onboarding below). Missing file is normal and silent.
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if corpus_cfg.get('enabled', False):
                from custom_dictionary import load_custom_dictionary
                load_custom_dictionary(
                    corpus_cfg.get('path', '~/wiska-corpus'),
                    corpus_cfg.get('user_id', 'unknown'))
        except Exception as e:
            logger.debug("custom dictionary startup: %s (non-fatal)", e)

        # Name harness (#117): warm it off the hot path. Importing the module
        # is NOT enough — the first rapidfuzz.process.cdist call costs ~95 ms
        # on its own (numpy dispatch tables), so the warm-up runs a real
        # generate_candidates() pass on a dummy input. After this the
        # dictation path measures ~1.5 ms.
        try:
            import threading as _nh

            def _warm_name_harness():
                try:
                    from name_harness import generate_candidates
                    generate_candidates("warmup zevrinn exampletonn althys",
                                        ["Zevrin", "Exampleton"], {"warmup"})
                except Exception as exc:
                    logger.debug("name harness warm-up: %s (non-fatal)", exc)

            _nh.Thread(target=_warm_name_harness, name="name_harness_warm",
                       daemon=True).start()
        except Exception as e:
            logger.debug("name harness warm-up: %s (non-fatal)", e)

        # Corpus retention (#88/#108): OFF by default — purges contexts/
        # email snapshots only when corpus_options.context_retention_days
        # is explicitly set > 0 (deletion is strict opt-in). Background
        # daemon thread — never on the startup or
        # dictation path (the #98 lesson). Counts are logged; content never.
        try:
            import threading as _rt
            from corpus_retention import run_startup_purge as _retention_purge
            _rt.Thread(target=_retention_purge, name="corpus_retention",
                       daemon=True).start()
        except Exception as e:
            logger.debug("corpus retention startup: %s (non-fatal)", e)

        # Vocabulary onboarding (#56): on first run (or if vocabulary file is
        # missing), scan Outlook Contacts + Sent Items to learn the user's
        # proper nouns. Runs once, takes ~10-20s, and saves to the configured corpus.
        # Subsequent startups skip this (file already exists).
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if corpus_cfg.get('enabled', False):
                _corpus_root = corpus_cfg.get('path', '~/wiska-corpus')
                from pathlib import Path as _P
                import socket as _sock
                vocab_file = _P(_corpus_root).expanduser().resolve() / "vocabulary" / f"outlook-{_sock.gethostname()}.json"
                import time as _time
                needs_scan = False
                if not vocab_file.exists():
                    needs_scan = True
                    logger.info("First run: vocabulary file missing, will scan Outlook")
                elif (_time.time() - vocab_file.stat().st_mtime) > 86400:  # 24 hours
                    needs_scan = True
                    age_h = (_time.time() - vocab_file.stat().st_mtime) / 3600
                    logger.info("Vocabulary file is %.0f hours old, refreshing from Outlook", age_h)

                if needs_scan:
                    # The scan must not run on the main thread: it can walk
                    # multiple Outlook stores over COM and may launch Outlook.
                    # Keep startup responsive and load contact tokens after
                    # the background scan saves its result.
                    def _vocab_onboarding_bg(vocab_path=vocab_file, corpus_root=_corpus_root):
                        try:
                            from vocabulary_onboarding import scan_outlook_contacts, build_vocabulary, save_vocabulary
                            contacts = scan_outlook_contacts()
                            vocabulary = build_vocabulary(contacts)
                            save_vocabulary(vocabulary, vocab_path)
                            logger.info("Vocabulary onboarding complete: %d people, %d terms",
                                        len(vocabulary["people"]), len(vocabulary["terms"]))
                        except Exception as e:
                            # Onboarding failure is actionable and must remain
                            # visible at the default logging level.
                            logger.warning("Vocabulary onboarding failed: %s (will retry next startup)", e)
                        try:
                            from vocabulary_matcher import load_contact_tokens as _load_ct
                            _load_ct(corpus_root)
                        except Exception as e:
                            logger.debug("contact-token load after scan: %s (non-fatal)", e)

                    import threading as _thr
                    _thr.Thread(target=_vocab_onboarding_bg,
                                name="vocab_onboarding", daemon=True).start()

                # Issue #79: feed the persisted contact list to the proper-noun
                # extractor so single capitalized words from window titles /
                # Obsidian / shell paths don't leak in as fake proper nouns.
                # Falls back silently to legacy COMMON_CAPS-only mode when the
                # Outlook scan hasn't produced a file yet (the background scan
                # above reloads tokens itself when it finishes).
                try:
                    from vocabulary_matcher import load_contact_tokens as _load_ct
                    _load_ct(_corpus_root)
                except Exception as e:
                    logger.debug("contact-token load: %s (non-fatal)", e)
        except Exception as e:
            logger.debug("vocabulary onboarding check: %s (non-fatal)", e)

        # Always-on microphone with pre-roll buffer
        recording_options = ConfigManager.get_config_section('recording_options') or {}
        self.audio_capture = AudioCapture(
            sample_rate=recording_options.get('sample_rate') or 16000,
            device=recording_options.get('sound_device'),
        )

        # Register system-wide hotkey
        activation_key = ConfigManager.get_config_value('recording_options', 'activation_key') or 'capslock'
        modifiers_raw, self._hotkey_vk = parse_hotkey_combo(activation_key)
        recording_mode = ConfigManager.get_config_value('recording_options', 'recording_mode') or 'hold_to_record'

        # Single keys like CapsLock need full LL-hook suppression (RegisterHotKey
        # can't prevent the caps-toggle side effect). Combo keys use RegisterHotKey
        # for key-down consumption + LL-hook for key-up only.
        is_single_key = '+' not in activation_key
        suppress_keys = ['CAPSLOCK', 'SCROLLLOCK', 'NUMLOCK', 'INSERT']
        needs_full_suppress = is_single_key and activation_key.upper() in suppress_keys

        # Force CapsLock OFF before installing the hook (otherwise it stays stuck)
        if activation_key.upper() == 'CAPSLOCK':
            VK_CAPITAL = 0x14
            if ctypes.windll.user32.GetKeyState(VK_CAPITAL) & 1:
                from pynput.keyboard import Controller as KbController, Key
                kb = KbController()
                kb.press(Key.caps_lock)
                kb.release(Key.caps_lock)
                logger.info("CapsLock was ON — toggled OFF before hook install")

        if needs_full_suppress:
            # CapsLock etc: LL hook handles everything — suppress both down and up
            self._keyup_hook = KeyHook(
                self._hotkey_vk,
                on_press=self.on_activation,
                on_release=self._on_key_release if recording_mode == 'hold_to_record' else None,
                on_edit_press=self.on_edit_activation,
                suppress=True,
            )
            self._keyup_hook._app = self  # for ignore flag
            self._keyup_hook.install()
            logger.info("Hotkey via LL hook (suppressed): %s (VK=0x%X). Shift+key = Smart Edit.", activation_key, self._hotkey_vk)
        else:
            # Combo keys: RegisterHotKey for down, LL hook for up
            if self._hotkey_vk:
                ok = ctypes.windll.user32.RegisterHotKey(None, HOTKEY_ID_ACTIVATE, modifiers_raw, self._hotkey_vk)
                self._hotkey_registered = bool(ok)
                if ok:
                    logger.info("Hotkey registered: %s", activation_key)
                else:
                    logger.error("Failed to register hotkey: %s", activation_key)

            self._hotkey_filter = HotkeyFilter(self.on_activation)
            self.app.installNativeEventFilter(self._hotkey_filter)

            if recording_mode == 'hold_to_record' and self._hotkey_vk:
                self._keyup_hook = KeyHook(
                    self._hotkey_vk,
                    on_release=self._on_key_release,
                    suppress=False,
                )
                self._keyup_hook.install()
                logger.info("Key-up hook installed (VK=0x%X)", self._hotkey_vk)

        # #80 P0-2: hook health watchdog. Windows removes an overrunning LL
        # hook silently; the symptom is CapsLock toggling caps again. The
        # toggle bit can never legitimately turn ON while we suppress the
        # key, so it is treated as proof of hook loss: reinstall + clear
        # caps. Self-heals within one 10 s period instead of needing a
        # restart.
        self._hook_reinstalls = 0
        if needs_full_suppress and self._keyup_hook is not None:
            self._hook_watchdog = QTimer()
            self._hook_watchdog.timeout.connect(self._check_hook_health)
            self._hook_watchdog.start(10_000)

        # UI
        self.main_window = MainWindow()
        self.main_window.openSettings.connect(self.settings_window.show)

        self.status_window = StatusWindow()
        self.status_window.set_audio_capture(self.audio_capture)

        self.create_tray_icon()
        self.main_window.show()

        mode = self.mode_manager.get_active()
        ConfigManager.console_print(
            f'Wiska ready. Hotkey: {activation_key} | Mode: {mode.name} | '
            f'Recording: {recording_mode}'
        )

    # ------------------------------------------------------------------
    # Mic state indicator (tray icon + tooltip) — privacy UX
    # ------------------------------------------------------------------
    # The mic is always-on by design (0.5s pre-roll ring buffer eliminates
    # start-of-speech latency). That means the Windows 11 mic-in-use
    # privacy indicator stays ON permanently while Wiska runs — which
    # looks identical to a malicious app eavesdropping. To let the user
    # SEE actual capture state at a glance, we overlay a colored dot on
    # the tray icon and rewrite the tooltip:
    #   green  = mic hot, pre-roll ring buffer only (no persistence)
    #   red    = actively capturing a dictation (CapsLock held / Smart Edit)
    #   gray   = paused — mic stream released, Windows indicator turns off
    _MIC_STATE_COLORS = {
        "preroll":   "#2ecc71",  # green
        "capturing": "#e74c3c",  # red
        "paused":    "#95a5a6",  # gray
    }
    _MIC_STATE_TOOLTIPS = {
        "preroll":   "Wiska: mic live (pre-roll buffer only — nothing saved)",
        "capturing": "Wiska: capturing dictation",
        "paused":    "Wiska: mic paused (right-click to resume)",
    }

    def _make_state_icon(self, state: str) -> 'QIcon':
        """Overlay a colored status dot on the base logo for the given state."""
        from PyQt5.QtGui import QPixmap, QPainter, QColor, QBrush, QPen
        base = QPixmap(_WISKA_ICON)
        if base.isNull():
            return QIcon(_WISKA_ICON)
        pm = QPixmap(base)  # copy so we don't paint on the cached asset
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing)
        color_hex = self._MIC_STATE_COLORS.get(state, "#2ecc71")
        painter.setBrush(QBrush(QColor(color_hex)))
        painter.setPen(QPen(QColor(0, 0, 0, 180), 1))
        w, h = pm.width(), pm.height()
        d = int(min(w, h) * 0.38)  # dot ~38% of icon edge
        painter.drawEllipse(w - d - 1, h - d - 1, d, d)
        painter.end()
        return QIcon(pm)

    def _set_mic_state(self, state: str):
        """Update the tray icon + tooltip to reflect current capture state.

        Called from recording start/stop handlers and the pause toggle.
        Cheap — a 64x64 repaint + two setters. Safe to call from any
        Qt thread via QTimer.singleShot if needed.
        """
        if state not in self._MIC_STATE_COLORS:
            logger.debug("unknown mic state: %s", state)
            return
        self._mic_state = state
        try:
            from version_info import get_version
            self.tray_icon.setIcon(self._make_state_icon(state))
            # get_version() already carries its own "v" prefix (#113).
            self.tray_icon.setToolTip(
                f"Wiska {get_version()}\n{self._MIC_STATE_TOOLTIPS[state]}"
            )
        except Exception as e:
            logger.debug("tray state update failed: %s", e)

    def create_tray_icon(self):
        self.tray_icon = QSystemTrayIcon(QIcon(_WISKA_ICON), self.app)
        self._mic_state = "preroll"  # default at startup
        tray_menu = QMenu()

        # Version label at the top of the menu — non-clickable, just informational.
        # Git-derived (#113); the string already starts with "v".
        # Guarded like every other version call site: a failed import is NOT
        # cached in sys.modules, so an unimportable version_info would sail past
        # the guarded startup banner and then raise HERE, inside __init__ —
        # killing a pythonw launch with no console to show the traceback.
        try:
            from version_info import get_version
            version_label = f'Wiska {get_version()}'
        except Exception as e:
            logger.debug("version label failed (non-fatal): %s", e)
            version_label = 'Wiska'
        version_action = QAction(version_label, self.app)
        version_action.setEnabled(False)  # grayed out, not clickable
        tray_menu.addAction(version_action)
        tray_menu.addSeparator()

        show_action = QAction('Main Menu', self.app)
        show_action.triggered.connect(self.main_window.show)
        tray_menu.addAction(show_action)

        settings_action = QAction('Settings', self.app)
        settings_action.triggered.connect(self.settings_window.show)
        tray_menu.addAction(settings_action)

        # Mode submenu
        modes_menu = QMenu("Mode", tray_menu)
        self._mode_action_group = QActionGroup(self.app)
        self._mode_action_group.setExclusive(True)
        for mode_name in self.mode_manager.list_modes():
            action = QAction(mode_name, self.app, checkable=True)
            action.setChecked(mode_name == self.mode_manager.get_active().name)
            action.triggered.connect(lambda checked, n=mode_name: self._switch_mode(n))
            self._mode_action_group.addAction(action)
            modes_menu.addAction(action)
        tray_menu.addMenu(modes_menu)

        tray_menu.addSeparator()

        # Smart Cleanup toggle (filler removal + light tidying via Gemma)
        # Default OFF; user opts in. Safety wrapper in result_thread._validate_cleanup
        # discards Gemma output if it would corrupt the transcription (language flip,
        # length explosion, lost proper noun). See ai_processing config section.
        ai_cfg = ConfigManager.get_config_section('ai_processing') or {}
        self._cleanup_action = QAction("Smart Cleanup (light)", self.app, checkable=True)
        self._cleanup_action.setChecked(bool(ai_cfg.get('enabled')))
        self._cleanup_action.toggled.connect(self._on_cleanup_toggled)
        tray_menu.addAction(self._cleanup_action)

        # Outlook send monitor status indicator (#39).
        # Refreshed each time the menu opens — shows attached/detached state
        # of the ItemSend hook so user knows whether sent emails are being
        # captured. Click to force a manual reattach.
        self._outlook_status_action = QAction("Outlook monitor: …", self.app)
        self._outlook_status_action.triggered.connect(self._on_outlook_force_reattach)
        tray_menu.addAction(self._outlook_status_action)
        # Refresh status when menu is about to show
        tray_menu.aboutToShow.connect(self._refresh_outlook_status_label)

        transcribe_action = QAction("Transcribe File...", self.app)
        transcribe_action.triggered.connect(self.on_transcribe_file)
        tray_menu.addAction(transcribe_action)

        tray_menu.addSeparator()

        # Pause microphone — releases the audio stream entirely. The OS
        # mic-in-use indicator (Windows 11 privacy dot) turns OFF while
        # paused, giving the user visible proof the mic is not listening.
        # Resume re-opens the stream. Tied to _set_mic_state so the tray
        # icon reflects the new state immediately.
        # Phase 4 (#43): on-demand vocabulary refresh without restarting.
        refresh_vocab_action = QAction("Refresh vocabulary", self.app)
        refresh_vocab_action.triggered.connect(self._on_refresh_vocabulary)
        tray_menu.addAction(refresh_vocab_action)

        self._pause_action = QAction("Pause microphone", self.app, checkable=True)
        self._pause_action.setChecked(False)
        self._pause_action.toggled.connect(self._on_pause_toggled)
        tray_menu.addAction(self._pause_action)

        tray_menu.addSeparator()

        exit_action = QAction('Exit', self.app)
        exit_action.triggered.connect(self.exit_app)
        tray_menu.addAction(exit_action)

        # Attach menu + show the tray icon. Previously these two lines were
        # stuck at the end of _on_cleanup_toggled where tray_menu was out of
        # scope — the menu only worked by accident after the first toggle.
        # Fixed: attached here so it works from first launch.
        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.show()
        # Stamp the initial mic-state dot + tooltip. Must be after show()
        # so the icon is visible when we repaint it.
        self._set_mic_state("preroll")

    def _refresh_outlook_status_label(self):
        """Refresh the tray menu Outlook-monitor status label (#39)."""
        try:
            from outlook_send_monitor import attached_state
            state = attached_state()
            if state.get("attached"):
                last_ts = state.get("last_attached_ts", 0)
                age_s = max(0, time.time() - last_ts)
                if age_s < 60:
                    label = f"Outlook monitor: ✓ attached"
                else:
                    label = f"Outlook monitor: ✓ attached ({age_s/60:.0f} min ago)"
            else:
                label = "Outlook monitor: ⚠ detached — click to reattach"
            self._outlook_status_action.setText(label)
        except Exception as e:
            logger.debug("status label refresh failed: %s", e)

    def _on_outlook_force_reattach(self):
        """Tray-menu click — force an immediate reattach probe (#39)."""
        try:
            from outlook_send_monitor import force_reattach, is_attached
            force_reattach()
            # Give the monitor thread up to 1s to probe + attach
            import time
            for _ in range(10):
                time.sleep(0.1)
                if is_attached():
                    break
            attached = is_attached()
            msg = "Outlook monitor reattached" if attached else "Outlook not running — will retry every 60s"
            self.tray_icon.showMessage("Wiska", msg, msecs=2500)
            self._refresh_outlook_status_label()
        except Exception as e:
            logger.error("force reattach failed: %s", e)

    def _on_refresh_vocabulary(self):
        """Tray-menu callback: re-read the vocabulary mid-session.

        Two halves. The learned file is RECOMPUTED from all correction
        events across machines (~1-2s), and the user's custom dictionary
        (#117 D1) is RE-READ — never recomputed, so hand-editing the JSON
        and clicking here is the whole edit loop, no restart.
        """
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            _corpus_root = corpus_cfg.get('path', '~/wiska-corpus')
            _user_id = corpus_cfg.get('user_id', 'unknown')
            from learn_analyze import consolidate
            from pathlib import Path as _P
            vocab = consolidate(_P(_corpus_root).expanduser().resolve(), _user_id)
            from vocabulary_matcher import load_learned_vocabulary as _load_lv
            n = _load_lv(_corpus_root, _user_id)
            n_custom = 0
            try:
                from custom_dictionary import load_custom_dictionary
                n_custom = load_custom_dictionary(_corpus_root, _user_id)
            except Exception as e:
                logger.warning("custom dictionary refresh failed: %s", e)
            n_prot = len(vocab.get("learned_protected_words", []))
            n_block = len(vocab.get("blocklist_pairs", []))
            n_reinf = len(vocab.get("reinforced_vocabulary", []))
            msg = (f"Vocabulary refreshed from {vocab.get('computed_from_n_events', 0)} events: "
                   f"{n_prot} protected, {n_reinf} reinforced, {n_block} blocklist pairs; "
                   f"{n_custom} custom-dictionary terms.")
            self.tray_icon.showMessage("Wiska", msg,
                                       QSystemTrayIcon.Information, msecs=4000)
        except Exception as e:
            logger.error("vocabulary refresh failed: %s", e)
            self.tray_icon.showMessage("Wiska",
                                       f"Vocabulary refresh failed: {e}",
                                       QSystemTrayIcon.Warning, msecs=4000)

    def _on_pause_toggled(self, checked: bool):
        """Tray-menu callback: pause or resume the microphone stream.

        Pausing releases the audio stream → Windows mic-in-use indicator
        turns off → user can see the mic is truly idle.
        Resuming re-opens the stream → ring buffer refills → dictation
        works again on the next CapsLock press.

        If pause/resume fails at the driver level, the checkbox is
        reverted and a tray balloon surfaces the error.
        """
        try:
            if checked:
                ok = self.audio_capture.pause()
                if ok:
                    self._set_mic_state("paused")
                    self.tray_icon.showMessage(
                        "Wiska", "Microphone paused. Windows will show the "
                        "mic indicator turning off within a few seconds.",
                        QSystemTrayIcon.Information, msecs=3000)
                    logger.info("mic paused by user")
                else:
                    self._pause_action.blockSignals(True)
                    self._pause_action.setChecked(False)
                    self._pause_action.blockSignals(False)
                    self.tray_icon.showMessage(
                        "Wiska", "Failed to pause microphone. Check logs.",
                        QSystemTrayIcon.Warning, msecs=3000)
            else:
                ok = self.audio_capture.resume()
                if ok:
                    self._set_mic_state("preroll")
                    self.tray_icon.showMessage(
                        "Wiska", "Microphone resumed. Dictation is ready.",
                        QSystemTrayIcon.Information, msecs=2500)
                    logger.info("mic resumed by user")
                else:
                    # Resume failed — keep the checkbox checked (still paused)
                    self._pause_action.blockSignals(True)
                    self._pause_action.setChecked(True)
                    self._pause_action.blockSignals(False)
                    self.tray_icon.showMessage(
                        "Wiska", "Failed to resume microphone. Another app "
                        "may have claimed it in exclusive mode. Check logs.",
                        QSystemTrayIcon.Warning, msecs=4000)
        except Exception as e:
            logger.error("pause toggle failed: %s", e)

    def _on_cleanup_toggled(self, checked: bool):
        """Tray-menu callback: persist Smart Cleanup toggle to config + log."""
        try:
            ConfigManager.set_config_value(checked, 'ai_processing', 'enabled')
            ConfigManager.save_config()
            state = "ON" if checked else "OFF"
            logger.info("Smart Cleanup toggled %s by user", state)
            try:
                self.tray_icon.showMessage("Wiska", f"Smart Cleanup: {state}", msecs=1500)
            except Exception:
                pass
        except Exception as e:
            logger.error("Failed to persist Smart Cleanup toggle: %s", e)
            # Revert the checkbox visually so it matches actual state
            self._cleanup_action.blockSignals(True)
            self._cleanup_action.setChecked(not checked)
            self._cleanup_action.blockSignals(False)


    def _switch_mode(self, name: str):
        self.mode_manager.set_active(name)
        for action in self._mode_action_group.actions():
            action.setChecked(action.text() == name)
        self.tray_icon.showMessage("Wiska", f"Mode: {name}", msecs=1500)

    def cleanup(self):
        if self._hotkey_registered:
            ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_ID_ACTIVATE)
            self._hotkey_registered = False
        if self._keyup_hook:
            self._keyup_hook.uninstall()
            self._keyup_hook = None
        if hasattr(self, 'audio_capture'):
            self.audio_capture.close()
        if self.input_simulator:
            self.input_simulator.cleanup()
        # Close persistent Claude CLI subprocess (issue #61)
        try:
            from postprocessing.ai_processor import _ClaudeCliSession
            _ClaudeCliSession.shutdown()
        except Exception:
            pass
    def exit_app(self):
        self.cleanup()
        QApplication.quit()

    def restart_app(self):
        self.cleanup()
        QApplication.quit()
        QProcess.startDetached(sys.executable, sys.argv)

    def on_settings_closed(self):
        if not ConfigManager.config_file_exists():
            QMessageBox.information(
                self.settings_window, 'Using Default Values',
                'Settings closed without saving. Default values are being used.',
            )
            self.initialize_components()

    # ---- Hotkey handling ----

    def _force_capslock_off(self):
        """Force CapsLock OFF. Uses keybd_event which sets LLKHF_INJECTED flag,
        so our LL hook skips these simulated events."""
        VK_CAPITAL = 0x14
        if ctypes.windll.user32.GetKeyState(VK_CAPITAL) & 1:
            ctypes.windll.user32.keybd_event(VK_CAPITAL, 0x3A, 0, 0)
            ctypes.windll.user32.keybd_event(VK_CAPITAL, 0x3A, 2, 0)  # KEYEVENTF_KEYUP

    def _check_hook_health(self):
        """#80 P0-2: detect and repair silent LL-hook removal (10 s QTimer)."""
        hook = getattr(self, '_keyup_hook', None)
        if hook is None or not hook.suppress:
            return
        VK_CAPITAL = 0x14
        caps_on = bool(ctypes.windll.user32.GetKeyState(VK_CAPITAL) & 1)
        # Third-party software toggling caps would
        # also trip this. With CapsLock as the dictation hotkey that toggle
        # is unwanted anyway, so one reinstall + force-off per 10 s cycle is
        # the desired outcome, not a false positive; it cannot loop because
        # force-off clears the bit.
        if caps_on or not hook._hook:
            self._hook_reinstalls += 1
            logger.warning(
                "hook watchdog: %s — reinstalling LL hook (reinstall #%d)",
                "caps toggle bit ON (suppression failed)" if caps_on
                else "hook handle is gone",
                self._hook_reinstalls)
            try:
                hook.uninstall()
            except Exception:
                pass
            hook.install()
            if caps_on:
                self._force_capslock_off()

    def on_activation(self):
        if self.is_transcribing_file:
            return

        recording_mode = ConfigManager.get_config_value('recording_options', 'recording_mode') or 'hold_to_record'

        if self.result_thread and self.result_thread.isRunning():
            if recording_mode == 'press_to_toggle':
                self.result_thread.stop_recording()
            elif recording_mode == 'continuous':
                self.stop_result_thread()
            return

        # Refuse to start a dictation while the mic is paused — the ring
        # buffer is frozen and start_recording() would capture silence.
        if getattr(self.audio_capture, 'is_paused', False):
            try:
                self.tray_icon.showMessage(
                    "Wiska", "Microphone is paused. Right-click the tray "
                    "icon and uncheck 'Pause microphone' to dictate.",
                    QSystemTrayIcon.Warning, msecs=3500)
            except Exception:
                pass
            return

        # Capture the target window BEFORE the status overlay shows
        self._target_hwnd = ctypes.windll.user32.GetForegroundWindow()

        # #80: context detection does Outlook COM / UIA reads that can block
        # for seconds when Outlook is busy — exactly when the user dictates
        # emails. It used to run HERE, ahead of recording start (and, worse,
        # inside the hook callback). Now it runs on a background worker and
        # ResultThread adopts the result AFTER recording ends, the earliest
        # moment it is actually needed. Mode auto-switch moves there too.
        self._context_result = None
        self._context_future = _detect_context_in_background(self._target_hwnd)

        # Start recording IMMEDIATELY (pre-roll captures earlier audio too)
        self.audio_capture.start_recording()
        self._set_mic_state("capturing")

        # Show recording indicator
        self.status_window.updateStatus('recording')
        self.start_result_thread()

    def on_edit_activation(self):
        """Shift+CapsLock: Smart Edit mode. Capture selected text, then record instruction."""
        if self.is_transcribing_file:
            return
        if self.result_thread and self.result_thread.isRunning():
            return

        # #80/#75: when Smart Edit is unavailable, skip the clipboard
        # round-trip (synthetic Ctrl+C + 150 ms sleep) for a feature that
        # would then no-op anyway. Smart Edit is live on the local provider.
        from result_thread import smart_edit_available
        if not smart_edit_available():
            try:
                self.tray_icon.showMessage(
                    "Wiska",
                    "Smart Edit needs Smart Cleanup enabled with the local provider.",
                    QSystemTrayIcon.Information, msecs=3000)
            except Exception:
                pass
            return

        self._target_hwnd = ctypes.windll.user32.GetForegroundWindow()

        # Copy selected text via Ctrl+C
        import pyperclip
        from pynput.keyboard import Controller, Key
        kb = Controller()
        old_clipboard = ""
        try:
            old_clipboard = pyperclip.paste()
        except Exception:
            pass
        kb.press(Key.ctrl)
        kb.press('c')
        kb.release('c')
        kb.release(Key.ctrl)
        import time
        time.sleep(0.15)
        try:
            self._edit_selected_text = pyperclip.paste()
        except Exception:
            self._edit_selected_text = ""

        if self._edit_selected_text == old_clipboard:
            self._edit_selected_text = ""

        # #75 safety regression: with no captured selection, proceeding would run
        # the NORMAL dictation branch and paste the spoken INSTRUCTION as
        # text. Abort before recording starts. (Capture fails when nothing
        # is selected, the app blocks Ctrl+C, or the selection happens to
        # equal the clipboard — the change-detection above cannot tell.)
        if not self._edit_selected_text.strip():
            try:
                self.tray_icon.showMessage(
                    "Wiska",
                    "Smart Edit: no text captured. Select text first, then "
                    "hold Shift+CapsLock and speak the instruction.",
                    QSystemTrayIcon.Warning, msecs=3500)
            except Exception:
                pass
            return

        if getattr(self.audio_capture, 'is_paused', False):
            try:
                self.tray_icon.showMessage(
                    "Wiska", "Microphone is paused. Right-click the tray "
                    "icon and uncheck 'Pause microphone' to dictate.",
                    QSystemTrayIcon.Warning, msecs=3500)
            except Exception:
                pass
            return

        self.audio_capture.start_recording()
        self._set_mic_state("capturing")
        self.status_window.updateStatus('recording')
        self.start_result_thread(edit_mode=True)

        ConfigManager.console_print(
            f'Smart Edit: captured {len(self._edit_selected_text)} chars of selected text'
        )

    def _on_key_release(self):
        """Called by KeyUpHook when the hotkey's main key is released."""
        if self.result_thread and self.result_thread.isRunning():
            self.result_thread.stop_recording()
        # Restore mic state to 'preroll' now that active capture ended
        # (unless the user also paused in the meantime — don't override that).
        if getattr(self, '_mic_state', None) == "capturing":
            self._set_mic_state("preroll")
        # Force CapsLock OFF after every recording release
        from PyQt5.QtCore import QTimer
        QTimer.singleShot(100, self._force_capslock_off)

    def start_result_thread(self, edit_mode=False):
        if self.result_thread and self.result_thread.isRunning():
            return

        mode = self.mode_manager.get_active()
        selected_text = getattr(self, '_edit_selected_text', '') if edit_mode else ''

        # Context normally arrives via the background future (#80); the
        # direct attributes remain as a fallback for paths that resolved
        # context synchronously.
        context_result = getattr(self, '_context_result', None)
        context_vocab = context_result.vocabulary_boost if context_result else ''
        context_nouns = context_result.proper_nouns if context_result else []

        self.result_thread = ResultThread(
            self.dictation_backend, audio_capture=self.audio_capture,
            mode=mode, edit_mode=edit_mode, selected_text=selected_text,
            context_vocabulary=context_vocab,
            context_proper_nouns=context_nouns,
            context_result=context_result,
            # Edit mode never had context detection — don't hand it the
            # previous dictation's stale future.
            context_future=None if edit_mode else getattr(self, '_context_future', None),
            mode_resolver=self.mode_manager.get_mode,
        )
        self.result_thread.statusSignal.connect(self.status_window.updateStatus)
        self.status_window.closeSignal.connect(self.stop_result_thread)
        self.result_thread.partialResultSignal.connect(self.on_partial_transcription)
        self.result_thread.resultSignal.connect(self.on_transcription_complete)
        self.result_thread.audioQualitySignal.connect(self.on_audio_quality_warning)
        self.result_thread.captureIssueSignal.connect(self.on_capture_issue)
        self.result_thread.cleanupHealthSignal.connect(self.on_cleanup_health)
        self.result_thread.start()

    def on_cleanup_health(self, event: str, detail: str):
        """#96: user-visible Smart Cleanup health. 'verified' = first accepted
        cleanup of the session (positive proof the model ran); 'failing' =
        repeated silent failures while enabled (text pasting raw). Each shows
        at most once per app run."""
        try:
            if event == "verified":
                self.tray_icon.showMessage(
                    "Wiska — Smart Cleanup verified",
                    f"The cleanup model is running ({detail}).",
                    QSystemTrayIcon.Information, msecs=4000)
            elif event == "failing":
                self.tray_icon.showMessage(
                    "Wiska — Smart Cleanup NOT working",
                    f"Cleanup is enabled but the model is not responding "
                    f"({detail}). Dictations are pasting raw. "
                    f"Check Settings → AI processing.",
                    QSystemTrayIcon.Warning, msecs=8000)
        except Exception:
            pass

    def on_capture_issue(self, issues_csv: str):
        """Tray balloon when per-dictation integrity check finds problems.

        Fires when: audio file too small, Outlook context empty (monitor
        probably detached and just reattached), etc. Event-driven replacement
        for the old 60-second polling loop.
        """
        try:
            if 'audio_not_written' in issues_csv or 'audio_tiny' in issues_csv:
                # Most severe: the raw recording didn't survive. Corpus is
                # useless without it. Surface as Critical.
                msg = f"Dictation audio missing or truncated: {issues_csv}. Check logs."
                self.tray_icon.showMessage("Wiska", msg,
                                           QSystemTrayIcon.Critical, msecs=6000)
            elif 'sidecar_not_written' in issues_csv or 'sidecar_tiny' in issues_csv:
                # Audio survived, metadata sidecar didn't. The WAV is still
                # playable but we lost transcription/context/quality metrics
                # for this dictation — can't benchmark it later.
                msg = (f"Dictation audio saved, but metadata sidecar failed: "
                       f"{issues_csv}. Audio file is recoverable; metadata for "
                       f"this dictation is lost. Check the configured corpus "
                       f"folder and free disk space.")
                self.tray_icon.showMessage("Wiska", msg,
                                           QSystemTrayIcon.Critical, msecs=6000)
            elif 'outlook_context_empty' in issues_csv:
                msg = ("Dictation saved, but no Outlook email context was captured. "
                       "The send monitor has been reattached — next dictation should work.")
                self.tray_icon.showMessage("Wiska", msg,
                                           QSystemTrayIcon.Warning, msecs=5000)
        except Exception:
            pass

    def on_audio_quality_warning(self, quality: str, rms_dbfs: float):
        """Warn only when the classifier reports a very-quiet recording.

        The less severe ``quiet`` state remains available to diagnostics and
        the optional sidecar without interrupting the user. ``very_quiet`` is
        the configured user-visible warning boundary.
        """
        if quality != 'very_quiet':
            return  # 'quiet' is sidecar-only, no balloon
        title = "Wiska — mic too quiet"
        msg = (f"Last dictation: {rms_dbfs:.1f} dBFS (very quiet). "
               "The input level may be too low for reliable transcription. "
               "Boost mic gain in Windows Sound settings, or switch input device.")
        try:
            self.tray_icon.showMessage(title, msg, QSystemTrayIcon.Warning, msecs=5000)
        except Exception:
            pass

    def on_partial_transcription(self, partial_text):
        if partial_text:
            if getattr(self, '_target_hwnd', None):
                ctypes.windll.user32.SetForegroundWindow(self._target_hwnd)
                import time
                time.sleep(0.05)
            self.input_simulator.typewrite(partial_text)

    def stop_result_thread(self):
        if self.result_thread and self.result_thread.isRunning():
            self.result_thread.stop()

    def on_transcription_complete(self, result):
        # Shell command trigger (from active mode)
        if result:
            self._run_shell_command(result)

        if ConfigManager.get_config_value('misc', 'noise_on_completion'):
            AudioPlayer(os.path.join('assets', 'beep.wav')).play(block=True)

        if ConfigManager.get_config_value('recording_options', 'recording_mode') == 'continuous':
            self.start_result_thread()

    def _run_shell_command(self, text: str):
        # #80: prefer the mode the ResultThread actually transcribed with
        # (late-adopted from background context) — the tray's active mode is
        # no longer auto-switched on the hotkey path.
        mode = getattr(self.result_thread, 'mode', None) or self.mode_manager.get_active()
        if mode and mode.shell_command:
            # #93: never interpolate dictated text into a shell string —
            # spoken metacharacters must not execute commands. Structured
            # argv only; see build_shell_argv for the template contract.
            try:
                argv = build_shell_argv(mode.shell_command, text, mode.name)
                subprocess.Popen(argv, shell=False)
            except Exception as e:
                logger.error("Shell command failed: %s", e)

    # ---- File transcription ----

    def on_transcribe_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            None, "Select Audio File", "",
            "Audio Files (*.mp3 *.wav *.m4a *.ogg *.flac *.webm *.wma *.aac);;All Files (*)",
        )
        if not file_path:
            return
        if self.is_transcribing_file:
            QMessageBox.information(None, "Wiska", "A file transcription is already in progress.")
            return
        self.is_transcribing_file = True
        self._run_file_transcription(file_path)

    def _run_file_transcription(self, file_path):
        t_config = {
            'backend': 'whisper',
            # #82: WhisperBackend.load_model reads 'model_size' while the
            # markdown header reads 'model' — the old config only set 'model',
            # so file transcription silently loaded whisper-base and the
            # header reported a model that was never used. Provide both keys.
            'model': ConfigManager.get_config_value('model_options', 'local', 'model'),
            'model_size': ConfigManager.get_config_value('model_options', 'local', 'model'),
            'device': ConfigManager.get_config_value('model_options', 'local', 'device'),
            'compute_type': ConfigManager.get_config_value('model_options', 'local', 'compute_type'),
        }
        d_config = {
            'enabled': ConfigManager.get_config_value('diarization_options', 'enabled'),
            'backend': ConfigManager.get_config_value('diarization_options', 'backend') or 'pyannote',
            'model_path': ConfigManager.get_config_value('diarization_options', 'model_path'),
            'hf_token': ConfigManager.get_config_value('diarization_options', 'hf_token'),
            'min_speakers': ConfigManager.get_config_value('diarization_options', 'min_speakers'),
            'max_speakers': ConfigManager.get_config_value('diarization_options', 'max_speakers'),
        }
        f_config = {
            'voice_commands': False,
            'remove_fillers': ConfigManager.get_config_value('formatting_options', 'remove_fillers'),
            'auto_capitalize': ConfigManager.get_config_value('formatting_options', 'auto_capitalize'),
        }
        self.file_thread = FileTranscriptionThread(file_path, t_config, d_config, f_config)
        self.file_thread.progress.connect(self._on_file_progress)
        self.file_thread.finished_signal.connect(self._on_file_complete)
        self.file_thread.error_signal.connect(self._on_file_error)
        self.file_thread.start()

    def _on_file_progress(self, fraction, message):
        filename = os.path.basename(self.file_thread.file_path) if self.file_thread else ""
        self.tray_icon.setToolTip(f"Transcribing: {fraction*100:.0f}% ({filename})")

    def _on_file_complete(self, output_path):
        self.is_transcribing_file = False
        self.tray_icon.setToolTip("Wiska")
        self.tray_icon.showMessage("Wiska", f"Transcription saved to {output_path}")

    def _on_file_error(self, error_msg):
        self.is_transcribing_file = False
        self.tray_icon.setToolTip("Wiska")
        self.tray_icon.showMessage("Wiska", f"Error: {error_msg}", QSystemTrayIcon.Critical)

    def _record_version_provenance(self):
        """Background: log branch/SHA and refresh the corpus machine entry (#113).

        Everything here is deliberately off the main thread: it costs a second
        git subprocess, imports corpus_logger (which pulls psutil/onnxruntime
        via _gather_machine_info), and touches a user-configured corpus path.
        None of that may delay the tray icon. Use the same daemon-thread
        pattern as the corpus retention purge above.
        """
        try:
            from version_info import get_version, get_git_branch, get_git_sha
            logger.info("Wiska %s on %s (%s)", get_version(), get_git_branch(),
                        (get_git_sha() or "unknown")[:7])
        except Exception as e:
            logger.debug("version provenance log failed (non-fatal): %s", e)

        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if not corpus_cfg.get('enabled', False):
                return
            corpus_path = corpus_cfg.get('path', '~/wiska-corpus')
            # register_machine() refuses to create the root — an absent path
            # means the default is wrong for this machine, not that a corpus
            # should be conjured there.
            from corpus_logger import register_machine
            register_machine(corpus_path)
        except Exception as e:
            logger.debug("corpus: machine registration skipped: %s", e)

    def run(self):
        # Refresh this machine's version provenance in the corpus (#113) so an
        # idle machine still advertises the code it is actually running.
        try:
            threading.Thread(target=self._record_version_provenance,
                             name="version_provenance", daemon=True).start()
        except Exception as e:
            logger.debug("corpus: version provenance thread not started: %s", e)

        # Start Outlook send-event monitor for corpus telemetry (non-fatal if fails)
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if corpus_cfg.get('enabled', False) and corpus_cfg.get('capture_sent_emails', False):
                from outlook_send_monitor import start_monitor, set_state_change_callback
                corpus_path = corpus_cfg.get('path', '~/wiska-corpus')
                start_monitor(corpus_path)
                # Surface monitor state changes as tray balloons (#39 follow-up)
                set_state_change_callback(self._on_outlook_state_change)
                logger.info("corpus: Outlook send monitor started")
        except Exception as e:
            logger.info("corpus: send monitor not started: %s", e)

        sys.exit(self.app.exec_())

    def _on_outlook_state_change(self, attached: bool):
        """Tray balloon when Outlook monitor flips attached/detached.

        Fires from the monitor's background thread; we marshal to the GUI
        thread via QTimer.singleShot so showMessage runs on the main thread.
        """
        def _show():
            try:
                if attached:
                    self.tray_icon.showMessage(
                        "Wiska",
                        "Outlook send monitor reattached — sent emails will be captured again.",
                        QSystemTrayIcon.Information, msecs=4000)
                else:
                    self.tray_icon.showMessage(
                        "Wiska",
                        "Outlook send monitor detached (Outlook closed?). Auto-reconnect every 60s. "
                        "Right-click tray to force reconnect.",
                        QSystemTrayIcon.Warning, msecs=5000)
            except Exception:
                pass
        QTimer.singleShot(0, _show)


def _acquire_single_instance_lock():
    """Prevent multiple Wiska instances from running simultaneously.

    Binds a TCP socket to 127.0.0.1:17459. If that port is already bound,
    another Wiska is already running — show a tray balloon via a
    minimal QApplication (so the user SEES the refusal) and exit.

    The socket is OS-managed: it's released automatically when this process
    ends (even on crash/kill), so there's nothing to clean up.

    We attach the socket to a module-level global so it isn't garbage-
    collected and closed early. Do not remove this reference.
    """
    import socket
    global _SINGLE_INSTANCE_SOCK
    _SINGLE_INSTANCE_SOCK = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # SO_REUSEADDR is deliberately NOT set — we WANT a second bind to fail.
        _SINGLE_INSTANCE_SOCK.bind(('127.0.0.1', 17459))
        _SINGLE_INSTANCE_SOCK.listen(1)
        return True
    except OSError:
        # Another Wiska is already running.
        try:
            from PyQt5.QtWidgets import QApplication, QSystemTrayIcon
            from PyQt5.QtGui import QIcon
            _app = QApplication.instance() or QApplication(sys.argv)
            tray = QSystemTrayIcon(QIcon(_WISKA_ICON))
            tray.show()
            tray.showMessage(
                "Wiska already running",
                "Another Wiska instance is active. Click its tray icon "
                "(↑ in the tray area) to access it. This process will now exit.",
                QSystemTrayIcon.Warning, 6000,
            )
            # Keep the balloon visible briefly, then exit.
            from PyQt5.QtCore import QTimer
            QTimer.singleShot(6500, _app.quit)
            _app.exec_()
        except Exception:
            print("Wiska is already running (port 17459 busy). Exiting.",
                  file=sys.stderr)
        sys.exit(0)


if __name__ == '__main__':
    _acquire_single_instance_lock()
    app = WiskaApp()
    app.run()
