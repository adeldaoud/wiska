import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
import pytest
from diarization import create_backend
from diarization.base import DiarizationBackend, SpeakerSegment
from diarization.pyannote_backend import PyannoteDiarizationBackend

class TestDiarizationFactory:
    def test_create_pyannote_backend(self):
        backend = create_backend({"backend": "pyannote"})
        assert isinstance(backend, PyannoteDiarizationBackend)
    def test_create_unknown_backend_raises(self):
        with pytest.raises(ValueError, match="Unknown diarization backend"):
            create_backend({"backend": "nonexistent"})
    def test_pyannote_backend_is_diarization_backend(self):
        backend = PyannoteDiarizationBackend()
        assert isinstance(backend, DiarizationBackend)

from transcription.base import TranscriptionSegment
from file_transcriber.transcriber import _align_speakers

class TestAlignSpeakers:
    def test_basic_alignment(self):
        t_segments = [
            TranscriptionSegment(start=0.0, end=5.0, text="Hello.", language="en"),
            TranscriptionSegment(start=5.5, end=10.0, text="Hi.", language="en"),
        ]
        s_segments = [
            SpeakerSegment(start=0.0, end=5.0, speaker="Speaker 1"),
            SpeakerSegment(start=5.0, end=10.0, speaker="Speaker 2"),
        ]
        result = _align_speakers(t_segments, s_segments)
        assert result[0] == "Speaker 1"
        assert result[1] == "Speaker 2"

    def test_overlapping_speakers(self):
        t_segments = [TranscriptionSegment(start=0.0, end=10.0, text="Long.", language="en")]
        s_segments = [
            SpeakerSegment(start=0.0, end=3.0, speaker="Speaker 1"),
            SpeakerSegment(start=3.0, end=10.0, speaker="Speaker 2"),
        ]
        result = _align_speakers(t_segments, s_segments)
        assert result[0] == "Speaker 2"

    def test_empty_segments(self):
        assert _align_speakers([], []) == {}

    def test_no_matching_speakers(self):
        t_segments = [TranscriptionSegment(start=100.0, end=105.0, text="Late.", language="en")]
        s_segments = [SpeakerSegment(start=0.0, end=5.0, speaker="Speaker 1")]
        result = _align_speakers(t_segments, s_segments)
        assert 0 not in result
