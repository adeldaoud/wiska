import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from file_transcriber.markdown_writer import MarkdownWriter
from transcription.base import TranscriptionSegment

class TestMarkdownWriter:
    def test_basic_output(self):
        segments = [
            TranscriptionSegment(start=0.0, end=5.0, text="Hello world.", language="en"),
            TranscriptionSegment(start=5.5, end=10.0, text="How are you?", language="en"),
        ]
        result = MarkdownWriter.generate(
            filename="test.mp3", duration_seconds=10.0, segments=segments,
            speaker_labels=None, language="English", model="whisper-large-v3-turbo",
        )
        assert "# Transcription: test.mp3" in result
        assert "**Duration:** 00:00:10" in result
        assert "**Language:** English" in result
        assert "**Model:** whisper-large-v3-turbo" in result
        assert "[00:00:00]" in result
        assert "Hello world." in result
        assert "[00:00:05]" in result

    def test_with_speakers(self):
        segments = [
            TranscriptionSegment(start=0.0, end=5.0, text="Hello.", language="en"),
            TranscriptionSegment(start=5.5, end=10.0, text="Hi there.", language="en"),
        ]
        speaker_labels = {0: "Speaker 1", 1: "Speaker 2"}
        result = MarkdownWriter.generate(
            filename="meeting.mp3", duration_seconds=10.0, segments=segments,
            speaker_labels=speaker_labels, language="English", model="whisper-large-v3-turbo",
        )
        assert "**Speakers:** 2 detected" in result
        assert "**[00:00:00] Speaker 1:**" in result
        assert "**[00:00:05] Speaker 2:**" in result

    def test_timestamp_formatting(self):
        assert MarkdownWriter.format_timestamp(0.0) == "00:00:00"
        assert MarkdownWriter.format_timestamp(65.5) == "00:01:05"
        assert MarkdownWriter.format_timestamp(3723.0) == "01:02:03"

    def test_duration_formatting(self):
        segments = [TranscriptionSegment(start=0.0, end=5.0, text="Test.", language="en")]
        result = MarkdownWriter.generate(
            filename="long.mp3", duration_seconds=2843.0,
            segments=segments, speaker_labels=None, language="English", model="whisper-large-v3-turbo",
        )
        assert "**Duration:** 00:47:23" in result

    def test_incomplete_marker(self):
        segments = [TranscriptionSegment(start=0.0, end=5.0, text="Partial.", language="en")]
        result = MarkdownWriter.generate(
            filename="test.mp3", duration_seconds=3600.0,
            segments=segments, speaker_labels=None, language="English",
            model="whisper-large-v3-turbo", incomplete=True,
        )
        assert "[TRANSCRIPTION INCOMPLETE]" in result
