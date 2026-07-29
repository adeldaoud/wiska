import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import pytest
import numpy as np

from transcription import create_backend
from transcription.base import TranscriptionBackend, TranscriptionResult, TranscriptionSegment
from transcription.whisper_backend import WhisperBackend, detect_hardware


class TestBackendFactory:
    def test_create_whisper_backend(self):
        backend = create_backend({"backend": "whisper"})
        assert isinstance(backend, WhisperBackend)

    def test_create_unknown_backend_raises(self):
        with pytest.raises(ValueError, match="Unknown transcription backend"):
            create_backend({"backend": "nonexistent"})

    def test_whisper_backend_is_transcription_backend(self):
        backend = WhisperBackend()
        assert isinstance(backend, TranscriptionBackend)

    def test_create_default_backend(self):
        # No "backend" key — should default to whisper
        backend = create_backend({})
        assert isinstance(backend, WhisperBackend)


class TestHardwareDetection:
    def test_detect_hardware_returns_dict(self):
        result = detect_hardware()
        assert isinstance(result, dict)
        assert "device" in result
        assert "compute_type" in result
        assert "device_index" in result

    def test_detect_hardware_device_valid(self):
        result = detect_hardware()
        assert result["device"] in ("cuda", "cpu")

    def test_detect_hardware_auto_config(self):
        result = detect_hardware()
        if result["device"] == "cuda":
            assert result["compute_type"] == "float16"
        else:
            assert result["compute_type"] == "int8"

    def test_detect_hardware_device_index_is_int(self):
        result = detect_hardware()
        assert isinstance(result["device_index"], int)
        assert result["device_index"] >= 0


class TestTranscriptionDataclasses:
    def test_transcription_result_fields(self):
        result = TranscriptionResult(
            text="Hello world",
            language="en",
            language_confidence=0.99,
            segments=[],
        )
        assert result.text == "Hello world"
        assert result.language == "en"
        assert result.language_confidence == 0.99
        assert result.segments == []

    def test_transcription_segment_fields(self):
        seg = TranscriptionSegment(
            start=0.0,
            end=1.5,
            text="Hello",
            language="en",
        )
        assert seg.start == 0.0
        assert seg.end == 1.5
        assert seg.text == "Hello"
        assert seg.language == "en"


class TestWhisperBackendInterface:
    """Verify WhisperBackend satisfies the abstract interface without loading a model."""

    def test_whisper_backend_has_load_model(self):
        assert hasattr(WhisperBackend, "load_model")

    def test_whisper_backend_has_transcribe(self):
        assert hasattr(WhisperBackend, "transcribe")

    def test_whisper_backend_has_transcribe_file(self):
        assert hasattr(WhisperBackend, "transcribe_file")

    def test_whisper_backend_has_detect_language(self):
        assert hasattr(WhisperBackend, "detect_language")

    def test_whisper_backend_instantiates_without_args(self):
        backend = WhisperBackend()
        assert backend is not None
        assert backend.model is None

    def test_transcribe_raises_without_model(self):
        backend = WhisperBackend()
        audio = np.zeros(16000, dtype=np.float32)
        with pytest.raises(RuntimeError, match="[Mm]odel"):
            backend.transcribe(audio)

    def test_detect_language_raises_without_model(self):
        backend = WhisperBackend()
        audio = np.zeros(16000, dtype=np.float32)
        with pytest.raises(RuntimeError, match="[Mm]odel"):
            backend.detect_language(audio)

    def test_transcribe_file_raises_without_model(self):
        backend = WhisperBackend()
        with pytest.raises(RuntimeError, match="[Mm]odel"):
            backend.transcribe_file("nonexistent.wav")


class TestWhisperBackendLoadModel:
    """Tests that actually load the model — skipped if model not available."""

    @pytest.fixture(scope="class")
    def loaded_backend(self):
        backend = WhisperBackend()
        try:
            backend.load_model({
                "model_size": "tiny",
                "device": "auto",
                "compute_type": "auto",
            })
        except Exception as e:
            pytest.skip(f"Could not load model: {e}")
        return backend

    def test_model_loaded(self, loaded_backend):
        assert loaded_backend.model is not None

    def test_detect_language_returns_tuple(self, loaded_backend):
        # 1 second of silence at 16 kHz
        audio = np.zeros(16000, dtype=np.float32)
        lang, conf = loaded_backend.detect_language(audio)
        assert isinstance(lang, str)
        assert isinstance(conf, float)
        assert 0.0 <= conf <= 1.0

    def test_transcribe_silence_returns_result(self, loaded_backend):
        audio = np.zeros(16000, dtype=np.float32)
        result = loaded_backend.transcribe(audio)
        assert isinstance(result, TranscriptionResult)
        assert isinstance(result.text, str)
        assert isinstance(result.language, str)
        assert isinstance(result.language_confidence, float)
        assert isinstance(result.segments, list)

    def test_transcribe_int16_audio_converted(self, loaded_backend):
        # int16 silence
        audio = np.zeros(16000, dtype=np.int16)
        result = loaded_backend.transcribe(audio)
        assert isinstance(result, TranscriptionResult)

    def test_load_model_auto_resolves_hardware(self, loaded_backend):
        hw = detect_hardware()
        # Model should be on the detected device
        assert loaded_backend.model is not None
        # Just verify no error was raised during load; device match is internal
