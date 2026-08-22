"""Persistent microphone capture with a pre-roll ring buffer.

The mic stays open at all times so there is zero latency when the user
presses the hotkey. A ring buffer retains the last N seconds of audio,
which is prepended to each recording as "pre-roll" — capturing speech
that started before the key was pressed.
"""

import logging
import queue
import threading
from collections import deque

import numpy as np
import sounddevice as sd

logger = logging.getLogger("wiska")

PREROLL_SECONDS = 0.5
FRAME_DURATION_MS = 30


class AudioCapture:
    def __init__(self, sample_rate=16000, device=None):
        self.sample_rate = sample_rate
        self.frame_size = int(sample_rate * FRAME_DURATION_MS / 1000)
        preroll_samples = int(PREROLL_SECONDS * sample_rate)
        self._ring = deque(maxlen=preroll_samples)
        self._recording: list[int] = []
        self._last_recording: np.ndarray | None = None
        self._is_recording = False
        self._lock = threading.Lock()
        self.frame_queue: queue.Queue[np.ndarray] = queue.Queue()

        self._current_level = 0.0
        self._waveform = deque(maxlen=80)  # last 80 level samples for waveform display

        self._stream = sd.InputStream(
            samplerate=sample_rate,
            channels=1,
            dtype='int16',
            blocksize=self.frame_size,
            device=device,
            callback=self._callback,
        )
        self._stream.start()
        logger.info("Microphone opened (always-on, %.1fs pre-roll)", PREROLL_SECONDS)

    def _callback(self, indata, frames, time_info, status):
        samples = indata[:, 0]
        with self._lock:
            self._ring.extend(samples)
            if self._is_recording:
                self._recording.extend(samples)
                try:
                    self.frame_queue.put_nowait(samples.copy())
                except queue.Full:
                    pass
        # Track audio level for visual feedback
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
        self._current_level = min(rms / 800.0, 1.0)  # more sensitive
        self._waveform.append(self._current_level)

    def start_recording(self):
        with self._lock:
            preroll = list(self._ring)
            self._recording = preroll
            self._is_recording = True
            while not self.frame_queue.empty():
                try:
                    self.frame_queue.get_nowait()
                except queue.Empty:
                    break
        logger.info("AudioCapture.start_recording (pre-roll: %d samples, is_recording=%s)", len(preroll), self._is_recording)

    def stop_recording(self) -> np.ndarray:
        with self._lock:
            was_recording = self._is_recording
            self._is_recording = False
            data = np.array(self._recording, dtype=np.int16)
            self._last_recording = data
            self._recording = []
        logger.info("AudioCapture.stop_recording (was_recording=%s, saved %d samples, %.2fs)", was_recording, len(data), len(data) / self.sample_rate)
        return data

    def get_last_recording(self) -> np.ndarray | None:
        """Retrieve the most recent recording (set by stop_recording)."""
        size = len(self._last_recording) if self._last_recording is not None else 0
        logger.info("AudioCapture.get_last_recording -> %d samples", size)
        return self._last_recording

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    @property
    def audio_level(self) -> float:
        """Current audio level 0.0-1.0 for visual feedback."""
        return self._current_level

    @property
    def waveform(self) -> list:
        """Recent audio levels for waveform display."""
        return list(self._waveform)

    def pause(self) -> bool:
        """Release the audio stream so the OS mic-in-use indicator turns off.

        Used by the tray-menu 'Pause mic' item. While paused the ring buffer
        is frozen at whatever it last held (it'll be stale if resumed), and
        start_recording() would capture nothing. Callers should refuse to
        start a dictation while paused. Safe to call repeatedly.
        Returns True if the stream was active and got paused.
        """
        if self._stream is None:
            return False
        try:
            self._stream.stop()
            self._stream.close()
            self._stream = None
            # Clear the ring so no stale audio leaks across a pause/resume.
            with self._lock:
                self._ring.clear()
                self._is_recording = False
            logger.info("Microphone paused (stream released)")
            return True
        except Exception as e:
            logger.warning("pause failed: %s", e)
            return False

    def resume(self) -> bool:
        """Reopen the audio stream after pause(). Returns True on success."""
        if self._stream is not None:
            return True  # already running
        try:
            self._stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype='int16',
                blocksize=self.frame_size,
                callback=self._callback,
            )
            self._stream.start()
            logger.info("Microphone resumed")
            return True
        except Exception as e:
            logger.error("resume failed: %s", e)
            self._stream = None
            return False

    @property
    def is_paused(self) -> bool:
        return self._stream is None

    def close(self):
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        logger.info("Microphone closed")
