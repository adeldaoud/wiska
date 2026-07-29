import re
import time
import traceback
import logging
import queue
import numpy as np
import webrtcvad
from PyQt5.QtCore import QThread, QMutex, pyqtSignal

from formatting.processor import FormattingProcessor
from utils import ConfigManager

logger = logging.getLogger("localwisper")


# Smart Edit feature flag — paused while #75 is open. Flip to True to
# re-enable once a separate claude_cli session for editor mode is wired up.
_SMART_EDIT_ENABLED = False


# Integrity-check thresholds. Tuned for 16 kHz mono int16 WAV (~32 KB/sec)
# and sidecar JSONs that are typically 2-6 KB.
_MIN_AUDIO_BYTES    = 1024     # <1 KB means the WAV header barely exists
_MIN_SIDECAR_BYTES  = 200      # <200 bytes means JSON body is almost certainly empty


def _collect_capture_integrity_issues(audio_path, process_name, email_meta) -> list[str]:
    """Pure helper — returns a list of issue tags for a post-dictation check.

    Separated from the QThread method so it can be unit-tested without
    PyQt / COM / Outlook. The QThread wrapper handles side effects
    (logging, signal emit, monitor reattach).

    Checks in order:
      1. audio_not_written    — no WAV at audio_path
      2. audio_tiny           — WAV under _MIN_AUDIO_BYTES (broken header?)
      3. sidecar_not_written  — no JSON next to the WAV (corpus logger failed)
      4. sidecar_tiny         — JSON under _MIN_SIDECAR_BYTES (truncated write?)
      5. outlook_context_empty — dictation was in Outlook but no subject/sender

    Each tag is human-readable CSV-safe. Empty list = everything OK.
    """
    import os
    issues: list[str] = []

    # 1-2. Audio WAV on disk
    if not audio_path or not os.path.exists(audio_path):
        issues.append("audio_not_written")
    else:
        audio_size = os.path.getsize(audio_path)
        if audio_size < _MIN_AUDIO_BYTES:
            issues.append(f"audio_tiny ({audio_size} bytes)")

        # 3-4. Sidecar JSON — derive path from WAV path (same stem, .json ext)
        # We only check when the WAV exists, because if the WAV failed to
        # write, save_dictation aborted before touching the sidecar.
        try:
            sidecar_path = os.path.splitext(audio_path)[0] + ".json"
            if not os.path.exists(sidecar_path):
                issues.append("sidecar_not_written")
            else:
                sidecar_size = os.path.getsize(sidecar_path)
                if sidecar_size < _MIN_SIDECAR_BYTES:
                    issues.append(f"sidecar_tiny ({sidecar_size} bytes)")
        except Exception:
            # If path manipulation itself fails, don't mask the other issues.
            pass

    # 5. Outlook context
    is_outlook = (process_name or '').upper() == 'OUTLOOK.EXE'
    if is_outlook:
        em = email_meta or {}
        got_subject = bool(em.get('subject'))
        got_sender  = bool(em.get('sender_name'))
        if not (got_subject or got_sender):
            issues.append("outlook_context_empty")

    return issues


def _validate_cleanup(raw_text: str, cleanup_text: str,
                      expected_lang: str | None,
                      proper_nouns: list[str] | None,
                      max_length_growth_ratio: float = 1.30,
                      t_cleanup_ms: float | None = None,
                      ) -> tuple[str, bool, str]:
    """Validate Gemma's cleanup output before accepting it.

    Returns (text_to_use, accepted, reason).

    - text_to_use is cleanup_text if accepted, raw_text otherwise.
    - accepted is True if cleanup is safe to use.
    - reason is a short tag for logging/sidecar (e.g. "accepted",
      "rejected_language_flip", "rejected_length_explosion", etc.)

    The point of this wrapper is to prevent the historical Gemma-translates-
    Swedish-to-English bug from ever silently corrupting a transcription again.
    Better to ship the raw text than a "polished" version in the wrong language.
    """
    if not cleanup_text or not cleanup_text.strip():
        return raw_text, False, "rejected_empty_output"

    raw_clean = (raw_text or "").strip()
    cleanup_clean = cleanup_text.strip()

    # KEEP shortcut (#75): when the system prompt's "If already clean, output
    # exactly: KEEP" branch fires, the model returns the literal token "KEEP"
    # instead of echoing the full input back. Substitute the raw text and
    # report success — we got the (no-op) cleanup decision in 1 token instead
    # of N. Saves 200-1500 ms of generation per clean dictation.
    if cleanup_clean == "KEEP":
        return raw_text, True, "accepted_keep_shortcut"

    # Silent-failure detection (#66): if the AI processor caught an exception
    # internally (claude CLI not found, local model unloaded, session crashed)
    # it returns the input text unchanged. The other validator checks can't
    # catch this because identical-to-input passes all of them. The tell is
    # timing — real cleanup never returns this fast (Haiku TTFT alone is
    # ~500ms; local Gemma ~200ms+). Sub-50ms with byte-identical output is
    # almost certainly a silent failure. Caused 11 days of broken laptop
    # cleanup before we noticed.
    if (t_cleanup_ms is not None
            and t_cleanup_ms < 50
            and cleanup_clean == raw_clean
            and raw_clean):
        return raw_text, False, "rejected_silent_failure_suspected"

    # Length sanity — cleanup should NOT grow text materially. Tightening
    # (filler removal) is fine; padding/expansion is suspicious.
    # Allow a small absolute slack (10 chars) for short inputs where adding
    # a period or capitalizing a word naturally extends length.
    growth = len(cleanup_clean) - len(raw_clean)
    if (raw_clean
            and growth > 10
            and len(cleanup_clean) > len(raw_clean) * max_length_growth_ratio):
        return raw_text, False, "rejected_length_explosion"

    # Language fidelity — the regression test that would have caught the
    # original Swedish-to-English bug
    if expected_lang and len(cleanup_clean.split()) >= 3:
        try:
            from langdetect import detect, DetectorFactory
            DetectorFactory.seed = 0
            detected = detect(cleanup_clean)
            if detected != expected_lang:
                return raw_text, False, "rejected_language_flip"
        except Exception:
            # langdetect not available or unsure — don't block on detector failure
            pass

    # Content-drift detection: if the cleanup output shares almost no content
    # tokens with the input, the model probably refused, hallucinated, or
    # went off-topic. Real cleanup keeps every word; we only need ~30% token
    # overlap for any legitimate filler-removal pass to clear the bar.
    # Discovered 2026-05-18 when Haiku started responding to dictations
    # phrased as instructions ('Can you...', 'I want us to...') with a
    # role-refusal ("Not a dictation cleaning task. I clean speech-to-text
    # only.") that passed every other validator check. \w is Unicode-aware,
    # so Swedish (å/ä/ö) and Arabic tokens are handled the same as English.
    raw_tokens = {t for t in re.findall(r"\w+", raw_clean.casefold()) if len(t) >= 2}
    if len(raw_tokens) >= 4:
        cleanup_tokens = {t for t in re.findall(r"\w+", cleanup_clean.casefold()) if len(t) >= 2}
        overlap_ratio = len(raw_tokens & cleanup_tokens) / len(raw_tokens)
        if overlap_ratio < 0.30:
            return raw_text, False, "rejected_content_drift"

    # Proper-noun preservation — anything that was in the input AND was a
    # known context proper noun should still be in the output (case-insensitive
    # substring match)
    if proper_nouns:
        raw_lower = raw_clean.casefold()
        cleanup_lower = cleanup_clean.casefold()
        for pn in proper_nouns:
            pn_lower = pn.casefold()
            if pn_lower in raw_lower and pn_lower not in cleanup_lower:
                return raw_text, False, "rejected_lost_proper_noun"

    return cleanup_text, True, "accepted"


_CTX_LAST_TIMED_OUT = False  # #80: sticky until a detection completes again


def _resolve_context_future(future, timeout: float = 2.0):
    """Resolve the background context-detection future (#80).

    Returns a ContextResult or None. By the time this runs the recording has
    already ended, so the bounded wait is off the keystroke path entirely;
    if Outlook COM is still blocked past the timeout we proceed contextless
    rather than stall the paste.

    After one timeout, later resolves only adopt ALREADY-completed futures
    (zero wait) until a detection succeeds again — a persistently busy
    Outlook must not keep adding per-paste latency (design review).
    """
    global _CTX_LAST_TIMED_OUT
    if future is None:
        return None
    effective = 0.0 if (_CTX_LAST_TIMED_OUT and not future.done()) else timeout
    try:
        result, _vocab_future = future.result(timeout=effective)
        _CTX_LAST_TIMED_OUT = False
        return result
    except TimeoutError:
        _CTX_LAST_TIMED_OUT = True
        logger.info("context not adopted (timeout) — proceeding without context")
        return None
    except Exception as e:
        logger.info("context not adopted (%s) — proceeding without context",
                    type(e).__name__)
        return None


class ResultThread(QThread):
    """Record -> transcribe -> optionally AI-process -> paste.

    Uses an always-on AudioCapture (passed in) so the microphone is already
    open when the hotkey fires. The pre-roll ring buffer captures speech
    from before the key was pressed — no more lost first words.
    """

    statusSignal = pyqtSignal(str)
    resultSignal = pyqtSignal(str)
    partialResultSignal = pyqtSignal(str)
    audioQualitySignal = pyqtSignal(str, float)  # (quality_label, rms_dbfs) — for tray notification
    captureIssueSignal = pyqtSignal(str)          # (issue_tags_csv) — tray balloon on capture problems

    def __init__(self, transcription_backend=None, audio_capture=None, mode=None,
                 edit_mode=False, selected_text='', context_vocabulary='',
                 context_proper_nouns=None, context_result=None,
                 context_future=None, mode_resolver=None):
        super().__init__()
        self.backend = transcription_backend
        self.audio = audio_capture
        self.mode = mode
        self.edit_mode = edit_mode
        self.selected_text = selected_text
        self.context_vocabulary = context_vocabulary
        self.context_proper_nouns = context_proper_nouns or []
        self.context_result = context_result  # ContextResult from context_agent — for corpus logging
        self.context_future = context_future  # #80: background context detection, adopted post-recording
        self.mode_resolver = mode_resolver    # #80: name -> Mode, for late auto-switch
        self.is_running = True
        self.sample_rate = None
        self.mutex = QMutex()

    def stop_recording(self):
        """Signal the recording loop to stop (called from key-up hook)."""
        if self.audio:
            self.audio.stop_recording()

    def stop(self):
        self.mutex.lock()
        self.is_running = False
        self.mutex.unlock()
        if self.audio and self.audio.is_recording:
            self.audio.stop_recording()
        self.statusSignal.emit('idle')
        self.wait()

    def _build_initial_prompt(self) -> str | None:
        parts = []
        cfg_prompt = ConfigManager.get_config_value('model_options', 'common', 'initial_prompt')
        if cfg_prompt:
            parts.append(cfg_prompt)
        vocab = ConfigManager.get_config_value('model_options', 'common', 'vocabulary')
        if vocab:
            parts.append(vocab)
        if self.mode and self.mode.vocabulary:
            parts.append(self.mode.vocabulary)
        if self.context_vocabulary:
            parts.append(self.context_vocabulary)
        return '. '.join(parts) if parts else None

    def _get_language(self) -> str:
        """Determine dictation language. Priority:
        1. Mode override (if mode explicitly sets a language)
        2. Context-detected language (#13 — from email/document text)
        3. Config primary language (fallback)
        """
        if self.mode and self.mode.language:
            return self.mode.language
        # #13 — use the language detected from the email/document context
        ctx = getattr(self, 'context_result', None)
        if ctx and ctx.suggested_language:
            logger.info("Using context-detected language: %s", ctx.suggested_language)
            return ctx.suggested_language
        return ConfigManager.get_config_value('language_options', 'primary') or 'en'

    # Default cleanup prompt — kept terse so Haiku spends less time on prefill
    # and is less likely to "think" beyond the narrow task. The strict-mode
    # checks (#47, #74) live in _validate_cleanup, not in the prompt itself,
    # so we can keep the instructions minimal here.
    _DEFAULT_CLEANUP_PROMPT = (
        "Clean speech-to-text. Output only the cleaned text — no preamble, "
        "no commentary. Fix punctuation and capitalization. Remove fillers "
        "(um, uh, like, you know). Keep every word, same language. "
        "If already clean, return unchanged."
    )

    @staticmethod
    def _should_skip_cleanup(text: str, mode_name: str = "dictation") -> bool:
        """Return True if the text is likely clean enough to skip the LLM call.

        Controlled by config ai_processing.always_clean (default: true).
        When true, every non-empty dictation runs through the LLM — best
        for machines where AI processing is fast (~1-2s).

        When false (or unset), uses mode-aware heuristic:
        - Email mode: never skip (quality matters for human readers)
        - Other modes: skip short (<40) and well-formed medium (40-200) text
        """
        text = text.strip()
        if not text:
            return True
        # Config override: always_clean = true → never skip
        try:
            from utils import ConfigManager
            always_clean = ConfigManager.get_config_value('ai_processing', 'always_clean')
            if always_clean:
                return False
        except Exception:
            pass
        # Email mode: always clean — quality matters for human readers
        if mode_name == "email":
            return False
        if len(text) < 40:
            return True
        if len(text) > 200:
            return False  # long text always benefits from cleanup
        # Medium text (40-200): skip if well-formed (no fillers + proper punctuation)
        fillers = {'um', 'uh', 'eh', 'like', 'you know', 'i mean',
                   'typ', 'liksom', 'alltsa', 'ba', 'assa'}
        text_lower = text.lower()
        if any(f' {f} ' in f' {text_lower} ' for f in fillers):
            return False  # has fillers — run cleanup
        ends_well = text.rstrip().endswith(('.', '?', '!', ':', ','))
        if ends_well:
            return True  # well-punctuated, no fillers — skip
        return False  # no punctuation — might need cleanup

    def _get_ai_prompt(self) -> str:
        if self.mode and self.mode.ai_prompt:
            return self.mode.ai_prompt
        return (ConfigManager.get_config_value('ai_processing', 'system_prompt')
                or self._DEFAULT_CLEANUP_PROMPT)

    def run(self):
        try:
            if not self.is_running:
                return

            # Event-driven pre-warm: fire a non-blocking ping to the cleanup
            # provider while audio is being recorded. By the time the user
            # releases the hotkey and we want to send cleanup, the session
            # is warm. Replaces the old 180s periodic keep-warm timer.
            self._prewarm_cleanup_provider()

            self.statusSignal.emit('recording')
            ConfigManager.console_print('Recording...')

            self.sample_rate = self.audio.sample_rate
            audio_data = self._record_audio()

            if not self.is_running:
                return
            if audio_data is None:
                self.statusSignal.emit('idle')
                return

            duration = len(audio_data) / self.sample_rate
            logger.info('Recording: %.2fs (%d samples)', duration, len(audio_data))

            # #80: adopt the background context detection now — recording is
            # over, so waiting here never delays a keystroke. Includes the
            # mode auto-switch that used to happen on the hotkey path (the
            # tray checkmark is deliberately not flipped; cosmetic only).
            if self.context_future is not None:
                ctx = _resolve_context_future(self.context_future)
                self.context_future = None
                if ctx is not None:
                    self.context_result = ctx
                    self.context_proper_nouns = ctx.proper_nouns or []
                    self.context_vocabulary = ctx.vocabulary_boost or ''
                    if self.mode_resolver and ctx.mode and not self.edit_mode:
                        detected = self.mode_resolver(ctx.mode)
                        if detected:
                            self.mode = detected

            # Save debug audio if enabled
            debug_audio = ConfigManager.get_config_value('logging_options', 'save_audio')
            if debug_audio:
                self._save_debug_audio(audio_data)

            self.statusSignal.emit('transcribing')
            start_time = time.time()

            language = self._get_language()
            initial_prompt = self._build_initial_prompt()

            t_transcribe_start = time.perf_counter()
            result = self.backend.transcribe(
                audio_data, language=language, beam_size=1,
                initial_prompt=initial_prompt,
            )
            t_transcribe_ms = (time.perf_counter() - t_transcribe_start) * 1000
            text = result.text.strip() if result.text else ""
            parakeet_raw_text = text  # preserve for corpus
            text = self._format(text)

            whisper_time = time.time() - start_time
            safe_text = text.encode('ascii', errors='replace').decode('ascii')
            logger.debug('Parakeet raw (%0.2fs, %d chars): %s', whisper_time, len(text), safe_text[:300])

            # Fuzzy proper noun correction from context (<1ms)
            fuzzy_before = text
            fuzzy_corrections_log = []
            t_fuzzy_start = time.perf_counter()
            if self.context_proper_nouns and text:
                from vocabulary_matcher import correct_proper_nouns
                text, fuzzy_corrections_log = correct_proper_nouns(text, self.context_proper_nouns)
            t_fuzzy_ms = (time.perf_counter() - t_fuzzy_start) * 1000
            fuzzy_corrected_text = text  # preserve for corpus
            self._last_fuzzy_corrections = fuzzy_corrections_log  # for sidecar

            # Smart Edit mode: the transcribed text is an INSTRUCTION, not content.
            # PAUSED (#75): claude_cli moved to spawn-time --system-prompt for the
            # cleanup pipeline, which means per-call system-prompt overrides are
            # no longer threaded through. Until #75 is resolved (separate session
            # for editor-mode), Smart Edit calls are a no-op so they don't paste
            # the spoken instruction over the user's selection.
            if self.edit_mode and self.selected_text and not _SMART_EDIT_ENABLED:
                ConfigManager.console_print(
                    'Smart Edit is paused (see issue #75). Selection left unchanged.'
                )
                self.statusSignal.emit('idle')
                self.resultSignal.emit('')
                return
            if self.edit_mode and self.selected_text:
                self.statusSignal.emit('processing')
                ConfigManager.console_print(f'Smart Edit: instruction="{text}", selected={len(self.selected_text)} chars')
                text = self._smart_edit(self.selected_text, text)
            else:
                ai_config = ConfigManager.get_config_section('ai_processing') or {}
                mode_name = self.mode.name if self.mode and hasattr(self.mode, 'name') else "dictation"
                skip = self._should_skip_cleanup(text, mode_name) if text else True
                if skip and text:
                    safe = text[:60].encode('ascii', errors='replace').decode('ascii')
                    logger.debug("Smart Cleanup skipped (mode=%s, %d chars): %s", mode_name, len(text), safe)
                if ai_config.get('enabled') and text and not skip:
                    self.statusSignal.emit('processing')
                    is_en = self._is_english(text)
                    lang = 'English' if is_en else 'Swedish'
                    expected_lang_code = 'en' if is_en else 'sv'
                    safe = text.encode('ascii', errors='replace').decode('ascii')
                    logger.debug('Lang=%s | Before Gemma: %s', lang, safe[:80])

                    # Build context-aware prompt with language lock + vocabulary + style
                    extra = f"\n\nIMPORTANT: This text is in {lang}. Your output MUST be in {lang}."
                    # #74 TEMP TEST 2026-04-28: vocabulary disabled to measure prompt-bloat impact.
                    # Fuzzy already runs proper-noun correction before this point.
                    # if self.context_vocabulary:
                    #     extra += f"\nCorrect spellings from context: {self.context_vocabulary}. Fix any misspellings of these names/terms."
                    # #13 — style hint from context detection
                    ctx = getattr(self, 'context_result', None)
                    ctx_style = ctx.style if ctx else 'neutral'
                    if ctx_style == 'formal':
                        extra += "\nTone: keep the language formal and professional."
                    elif ctx_style == 'casual':
                        extra += "\nTone: keep the language casual and conversational."
                    override_prompt = (self._get_ai_prompt() or '') + extra

                    raw_before_cleanup = text
                    t_cleanup_start = time.perf_counter()
                    cleanup_attempt = self._ai_process(text, ai_config, prompt_override=override_prompt)
                    self._last_cleanup_ms = (time.perf_counter() - t_cleanup_start) * 1000

                    # Safety wrapper — discard if cleanup would corrupt the transcription
                    text, accepted, reason = _validate_cleanup(
                        raw_text=raw_before_cleanup,
                        cleanup_text=cleanup_attempt,
                        expected_lang=expected_lang_code,
                        proper_nouns=self.context_proper_nouns,
                        t_cleanup_ms=self._last_cleanup_ms,
                    )
                    self._last_cleanup_outcome = reason
                    self._last_cleanup_attempt = cleanup_attempt if accepted else None
                    if not accepted:
                        # Content-free at WARNING; the rejected text itself
                        # only appears at DEBUG so default logs carry no
                        # transcript content.
                        logger.warning('Smart Cleanup discarded (%s) — falling back to raw.', reason)
                        logger.debug('Discarded cleanup attempt: %r',
                                     cleanup_attempt[:120].encode('ascii', errors='replace').decode('ascii'))
                    else:
                        safe_out = text.encode('ascii', errors='replace').decode('ascii')
                        logger.debug('Smart Cleanup accepted: %s', safe_out[:80])

            if not self.is_running:
                return

            elapsed = time.time() - start_time
            safe_final = text.encode('ascii', errors='replace').decode('ascii')
            ai_cfg = ConfigManager.get_config_section('ai_processing') or {}
            provider_label = ai_cfg.get('provider', 'local')
            logger.debug('After cleanup [%s] (%0.2fs): %s', provider_label, elapsed, safe_final)

            # Ensure trailing space survives regardless of which stage ran —
            # fuzzy matcher's split/join and Gemma's .strip() both drop trailing
            # whitespace. User wants consistent "space ready for next dictation".
            if text and ConfigManager.get_config_value('post_processing', 'add_trailing_space'):
                if not text.endswith(' '):
                    text = text + ' '

            if text:
                self.partialResultSignal.emit(text)

            self.statusSignal.emit('idle')
            self.resultSignal.emit(text)

            # Audio-quality warning — surface to tray if the recording was unusually
            # quiet. Helps the user notice mic problems while they can still fix them.
            try:
                import math
                a = audio_data.astype('float64')
                if abs(a).max() > 1.0:
                    a = a / 32768.0
                rms = float((a ** 2).mean() ** 0.5)
                rms_dbfs = 20 * math.log10(rms) if rms > 0 else -120.0
                from corpus_logger import classify_audio_quality
                quality = classify_audio_quality(rms_dbfs)
                if quality in ('quiet', 'very_quiet'):
                    self.audioQualitySignal.emit(quality, rms_dbfs)
                    logger.warning('Audio quality: %s (RMS %.1f dBFS) — mic may be too quiet',
                                   quality, rms_dbfs)
            except Exception as e:
                logger.debug('audio quality check failed (non-fatal): %s', e)

            # Corpus logging — strictly additive, never breaks dictation
            self._save_to_corpus(
                audio_data=audio_data,
                duration_s=duration,
                parakeet_raw=parakeet_raw_text,
                fuzzy_corrected=fuzzy_corrected_text,
                pipeline_final=text,
                t_transcribe_ms=t_transcribe_ms,
                t_fuzzy_ms=t_fuzzy_ms,
                t_end_to_end_ms=(time.time() - start_time) * 1000,
                language=language,
            )

        except Exception as e:
            traceback.print_exc()
            self.statusSignal.emit('error')
            self.resultSignal.emit('')

    def _record_audio(self) -> np.ndarray | None:
        recording_options = ConfigManager.get_config_section('recording_options')
        recording_mode = recording_options.get('recording_mode') or 'hold_to_record'
        min_duration_ms = recording_options.get('min_duration') or 100
        frame_size = self.audio.frame_size

        if recording_mode == 'hold_to_record':
            while self.is_running and self.audio.is_recording:
                time.sleep(0.03)
        else:
            silence_duration_ms = recording_options.get('silence_duration') or 500
            silence_frames = int(silence_duration_ms / (frame_size / self.sample_rate * 1000))
            vad = webrtcvad.Vad(2)
            speech_detected = False
            silent_frame_count = 0

            while self.is_running and self.audio.is_recording:
                try:
                    frame_data = self.audio.frame_queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                if len(frame_data) != frame_size:
                    continue
                frame = frame_data.astype(np.int16)
                if vad.is_speech(frame.tobytes(), self.sample_rate):
                    silent_frame_count = 0
                    if not speech_detected:
                        ConfigManager.console_print("Speech detected.")
                        speech_detected = True
                else:
                    silent_frame_count += 1
                if speech_detected and silent_frame_count > silence_frames:
                    self.audio.stop_recording()
                    break

        audio_data = self.audio.get_last_recording()
        if audio_data is None or len(audio_data) == 0:
            logger.warning('No audio captured (empty recording)')
            return None

        duration = len(audio_data) / self.sample_rate

        if (duration * 1000) < min_duration_ms:
            logger.warning('Discarded — too short: %.2fs', duration)
            return None
        return audio_data

    def _format(self, text: str) -> str:
        formatting_enabled = ConfigManager.get_config_value('formatting_options', 'enabled')
        if formatting_enabled is None or formatting_enabled:
            formatter = FormattingProcessor(
                voice_commands=ConfigManager.get_config_value('formatting_options', 'voice_commands') or True,
                remove_fillers=ConfigManager.get_config_value('formatting_options', 'remove_fillers') or True,
                auto_capitalize=ConfigManager.get_config_value('formatting_options', 'auto_capitalize') or True,
            )
            text = formatter.process(text)

        post = ConfigManager.get_config_section('post_processing') or {}
        text = text.strip()
        if post.get('remove_trailing_period') and text.endswith('.'):
            text = text[:-1]
        if post.get('add_trailing_space'):
            text += ' '
        if post.get('remove_capitalization'):
            text = text.lower()
        return text

    def _save_debug_audio(self, audio_data):
        """Save recording as WAV for debugging (compare audio vs transcription)."""
        try:
            import wave, os, datetime
            debug_dir = os.path.join(os.path.dirname(__file__), '..', 'logs', 'audio')
            os.makedirs(debug_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            path = os.path.join(debug_dir, f'recording_{ts}.wav')
            with wave.open(path, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(audio_data.tobytes())
            logger.info('Debug audio saved: %s', path)
        except Exception as e:
            logger.error('Failed to save debug audio: %s', e)

    @staticmethod
    def _is_english(text: str) -> bool:
        """Quick heuristic: detect if text is likely English vs Swedish/Arabic."""
        swedish_chars = set('åäöÅÄÖ')
        if any(c in swedish_chars for c in text):
            return False
        arabic_range = any('\u0600' <= c <= '\u06FF' for c in text)
        if arabic_range:
            return False
        swedish_words = {'och', 'att', 'det', 'är', 'för', 'med', 'inte', 'har', 'som', 'kan',
                         'jag', 'den', 'ett', 'var', 'på', 'vi', 'ska', 'till', 'om', 'men'}
        words = set(text.lower().split())
        if len(words & swedish_words) >= 2:
            return False
        return True

    def _smart_edit(self, selected_text: str, instruction: str) -> str:
        """Send selected text + spoken instruction to Gemma 4 for editing."""
        ai_config = ConfigManager.get_config_section('ai_processing') or {}
        ai_config = {**ai_config, 'enabled': True}
        try:
            from postprocessing.ai_processor import AIProcessor
            processor = AIProcessor(ai_config)
            edit_prompt = (
                "You are a text editor. The user has selected some text and given you "
                "a spoken instruction. Apply the instruction to the selected text. "
                "Output ONLY the edited text, nothing else. No explanations, no quotes, "
                "no markdown formatting — just the revised text."
            )
            user_msg = f"Selected text:\n{selected_text}\n\nInstruction: {instruction}"
            result = processor.process(user_msg, system_prompt=edit_prompt)
            ConfigManager.console_print(f'Smart Edit result: {result[:80]}')
            return result
        except Exception as e:
            logger.error("Smart Edit failed: %s", e)
            return selected_text

    def _prewarm_cleanup_provider(self):
        """Fire a non-blocking pre-warm ping to the cleanup provider.

        Called the moment recording starts so the warm-up overlaps with
        audio capture and is invisible to the user. Self-deduping in
        _ClaudeCliSession.prewarm() — calling it on every dictation is
        cheap if the session is already warm.

        Only relevant for the claude_cli provider; other providers either
        have no idle penalty (local Gemma) or aren't supported here.
        """
        try:
            ai_config = ConfigManager.get_config_section('ai_processing') or {}
            if not ai_config.get('enabled'):
                return
            if ai_config.get('provider') != 'claude_cli':
                return
            from postprocessing.ai_processor import _ClaudeCliSession
            cli_model = ai_config.get('claude_cli_model') or 'haiku'
            _ClaudeCliSession.get(model=cli_model).prewarm()
        except Exception as e:
            logger.debug("prewarm cleanup provider failed (non-fatal): %s", e)

    def _ai_process(self, text: str, ai_config: dict, prompt_override: str = None) -> str:
        try:
            from postprocessing.ai_processor import AIProcessor
            processor = AIProcessor(ai_config)
            ai_prompt = prompt_override or self._get_ai_prompt()
            return processor.process(text, system_prompt=ai_prompt)
        except Exception as e:
            logger.error("AI processing failed: %s", e)
            return text

    def _save_to_corpus(self, audio_data, duration_s, parakeet_raw, fuzzy_corrected,
                        pipeline_final, t_transcribe_ms, t_fuzzy_ms, t_end_to_end_ms,
                        language):
        """Write audio + full sidecar JSON to the Dropbox-synced corpus folder.

        Strictly additive — any failure is caught and logged. Never disrupts dictation.
        """
        try:
            corpus_cfg = ConfigManager.get_config_section('corpus_options') or {}
            if not corpus_cfg.get('enabled', True):
                return

            corpus_root = corpus_cfg.get('path', '~/wiska-corpus')

            from corpus_logger import DictationRecord, save_dictation, GIT_COMMIT
            from outlook_send_monitor import record_paste

            ai_config = ConfigManager.get_config_section('ai_processing') or {}
            cfg_common = ConfigManager.get_config_value('model_options', 'common') or {}

            ctx = self.context_result

            # Unpack context fields defensively — may be absent on non-Outlook apps
            process_name = getattr(ctx, 'process_name', '') if ctx else ''
            window_title = getattr(ctx, 'window_title', '') if ctx else ''
            nearby_text = getattr(ctx, 'nearby_text', '') if ctx else ''
            mode_name = getattr(ctx, 'mode', '') if ctx else ''
            ctx_source = "outlook_com" if process_name.upper() == 'OUTLOOK.EXE' and nearby_text \
                else ("ui_automation" if nearby_text else "none")

            # Email metadata pulled opportunistically from context — best-effort
            email_meta = self._pull_email_metadata() if process_name.upper() == 'OUTLOOK.EXE' else {}

            record = DictationRecord(
                audio=audio_data,
                sample_rate=self.sample_rate or 16000,
                duration_s=duration_s,
                user_id=corpus_cfg.get('user_id', 'unknown'),
                user_display_name=corpus_cfg.get('user_display_name', ''),
                hotkey="shift+capslock" if self.edit_mode else "capslock",
                edit_mode=self.edit_mode,
                selected_text=self.selected_text or "",
                backend_name="parakeet+fuzzy" if fuzzy_corrected != parakeet_raw else "parakeet-raw",
                backend_config={
                    "model": "nemo-parakeet-tdt-0.6b-v3",
                    "quantization": "fp32",
                    "beam_size": 1,
                },
                smart_cleanup_enabled=bool(ai_config.get('enabled')),
                smart_cleanup_output=getattr(self, '_last_cleanup_attempt', None),
                smart_cleanup_outcome=getattr(self, '_last_cleanup_outcome', ''),
                t_cleanup_ms=getattr(self, '_last_cleanup_ms', 0.0),
                microphone_device=getattr(self.audio, 'device_name', '') or '',
                native_sample_rate=self.sample_rate or 16000,
                was_resampled=False,
                mode=mode_name,
                process_name=process_name,
                window_title=window_title,
                context_source=ctx_source,
                context_text=nearby_text or "",
                context_proper_nouns=self.context_proper_nouns,
                mode_rule_applied=f"{process_name}->{mode_name}" if process_name and mode_name else "",
                email_sender_name=email_meta.get('sender_name', ''),
                email_sender_address=email_meta.get('sender_address', ''),
                email_subject=email_meta.get('subject', ''),
                email_recipients=email_meta.get('recipients', []),
                email_message_id=email_meta.get('message_id', ''),
                email_in_reply_to=email_meta.get('in_reply_to', ''),
                email_references=email_meta.get('references', []),
                email_conversation_id=email_meta.get('conversation_id', ''),
                email_conversation_topic=email_meta.get('conversation_topic', ''),
                email_is_reply_draft=email_meta.get('is_reply_draft', False),
                email_outlook_source=email_meta.get('outlook_source', ''),
                parakeet_raw=parakeet_raw,
                fuzzy_corrected=fuzzy_corrected,
                pipeline_final=pipeline_final,
                fuzzy_corrections=getattr(self, '_last_fuzzy_corrections', []),
                dictation_expected_lang=language or '',
                dictation_context_lang=getattr(self.context_result, 'suggested_language', '') if self.context_result else '',
                dictation_context_style=getattr(self.context_result, 'style', 'neutral') if self.context_result else 'neutral',
                t_transcription_ms=t_transcribe_ms,
                t_fuzzy_ms=t_fuzzy_ms,
                t_end_to_end_ms=t_end_to_end_ms,
            )

            audio_path = save_dictation(corpus_root, record, git_commit=GIT_COMMIT)

            # Register paste with the send monitor so ItemSend can correlate
            if audio_path:
                import socket, os
                hostname = socket.gethostname()
                ts_name = os.path.basename(audio_path).replace('.wav', '.json')
                sidecar_rel = f"audio/{hostname}/{ts_name}"
                from corpus_logger import _thread_id_from_subject
                thread_id = _thread_id_from_subject(email_meta.get('subject', ''))
                record_paste(thread_id, pipeline_final, sidecar_rel)

            # ---- Per-dictation integrity check (event-driven, replaces 60s polling) ----
            # Verify that the expected artifacts actually landed on disk.
            # If the user was in Outlook but we didn't capture email context,
            # the send monitor is probably detached — reattach NOW (before the
            # user sends an email we'd miss).
            self._verify_capture_integrity(
                audio_path=audio_path,
                process_name=process_name,
                email_meta=email_meta,
            )

        except Exception as e:
            logger.error("corpus: _save_to_corpus failed: %s", e, exc_info=True)

    def _verify_capture_integrity(self, audio_path, process_name, email_meta):
        """Post-dictation integrity check — catches silent capture failures.

        Wraps the pure helper _collect_capture_integrity_issues() and, on any
        issue, logs + emits captureIssueSignal for the tray. Also triggers an
        event-driven reattach of the Outlook send monitor if Outlook context
        came back empty.

        Replaces the old 60-second polling loop.
        """
        try:
            issues = _collect_capture_integrity_issues(
                audio_path=audio_path,
                process_name=process_name,
                email_meta=email_meta,
            )

            # If Outlook context was empty, proactively reattach the send
            # monitor. Done here (not in the pure helper) so the helper
            # stays testable without COM / Outlook.
            if "outlook_context_empty" in issues:
                try:
                    from outlook_send_monitor import ensure_attached_for_dictation
                    attached, reason = ensure_attached_for_dictation()
                    logger.info("corpus: event-driven reattach check — attached=%s (%s)", attached, reason)
                except Exception as e:
                    logger.debug("reattach check failed: %s", e)

            if issues:
                logger.warning("corpus: capture integrity issues: %s", ', '.join(issues))
                try:
                    self.captureIssueSignal.emit(', '.join(issues))
                except Exception:
                    pass
        except Exception as e:
            logger.debug("corpus: integrity check failed: %s", e)

    def _pull_email_metadata(self) -> dict:
        """Best-effort Outlook email metadata via COM.

        Prefers the open compose window (ActiveInspector) over the inbox
        selection — critical for reply drafts, where the inbox selection
        may be a different email than what the user is actually replying to.

        For reply drafts, the 'sender' is parsed from the quoted body
        (the ORIGINAL email's sender, who we're replying TO) rather than
        the draft's own SenderName (which is the current user).

        Never raises. Returns empty dict if Outlook is not accessible.
        """
        try:
            from context_agent import get_active_mail_item, parse_original_sender_from_body

            item, source = get_active_mail_item()
            if item is None:
                return {}

            subject = (item.Subject or "") if hasattr(item, 'Subject') else ""
            body = (item.Body or "") if hasattr(item, 'Body') else ""

            # Reply-draft detection — subject starts with RE:/Fwd:/SV:/VS:
            is_reply_draft = source == 'inspector' and subject.lower().startswith(
                ('re:', 'fwd:', 'fw:', 'sv:', 'vs:')
            )

            # Sender selection:
            # - Reply draft → parse original sender from quoted body
            # - Received email → item.SenderName/SenderEmailAddress
            if is_reply_draft:
                orig_name, orig_addr = parse_original_sender_from_body(body)
                sender_name = orig_name
                sender_address = orig_addr
            else:
                sender_name = (item.SenderName or "") if hasattr(item, 'SenderName') else ""
                sender_address = (item.SenderEmailAddress or "") if hasattr(item, 'SenderEmailAddress') else ""

            recipients = []
            try:
                for r in item.Recipients:
                    # Prefer SMTP-looking addresses over Exchange DNs
                    addr = r.Address or ""
                    name = r.Name or ""
                    recipients.append(addr or name or "")
            except Exception:
                pass

            message_id = ""
            in_reply_to = ""
            references = []
            try:
                pa = item.PropertyAccessor
                message_id = pa.GetProperty(
                    "http://schemas.microsoft.com/mapi/proptag/0x1035001E") or ""
            except Exception:
                pass
            try:
                in_reply_to = item.PropertyAccessor.GetProperty(
                    "http://schemas.microsoft.com/mapi/string/{00020386-0000-0000-C000-000000000046}/In-Reply-To") or ""
            except Exception:
                pass
            try:
                refs_raw = item.PropertyAccessor.GetProperty(
                    "http://schemas.microsoft.com/mapi/string/{00020386-0000-0000-C000-000000000046}/References") or ""
                references = [r for r in refs_raw.split() if r]
            except Exception:
                pass

            # Conversation identifiers — Outlook's native thread linkage
            conversation_id = ""
            conversation_topic = ""
            try:
                conversation_id = (item.ConversationID or "") if hasattr(item, 'ConversationID') else ""
            except Exception:
                pass
            try:
                conversation_topic = (item.ConversationTopic or "") if hasattr(item, 'ConversationTopic') else ""
            except Exception:
                pass

            return {
                "sender_name": sender_name,
                "sender_address": sender_address,
                "subject": subject,
                "recipients": recipients,
                "message_id": message_id,
                "in_reply_to": in_reply_to,
                "references": references,
                "conversation_id": conversation_id,
                "conversation_topic": conversation_topic,
                "is_reply_draft": is_reply_draft,
                "outlook_source": source,
            }
        except Exception as e:
            logger.debug("corpus: pull_email_metadata failed: %s", e)
            return {}
