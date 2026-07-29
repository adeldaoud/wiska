import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from file_transcriber.cli import parse_args

class TestCLIArgs:
    def test_basic_transcribe(self):
        args = parse_args(["transcribe", "meeting.mp3"])
        assert args.command == "transcribe"
        assert args.file == "meeting.mp3"
        assert args.output is None
        assert args.no_diarize is False
    def test_with_output(self):
        args = parse_args(["transcribe", "meeting.mp3", "--output", "./notes/"])
        assert args.output == "./notes/"
    def test_no_diarize(self):
        args = parse_args(["transcribe", "meeting.mp3", "--no-diarize"])
        assert args.no_diarize is True
    def test_language(self):
        args = parse_args(["transcribe", "meeting.mp3", "--language", "sv"])
        assert args.language == "sv"
    def test_speakers_exact(self):
        args = parse_args(["transcribe", "meeting.mp3", "--speakers", "3"])
        assert args.speakers == 3
    def test_min_max_speakers(self):
        args = parse_args(["transcribe", "meeting.mp3", "--min-speakers", "2", "--max-speakers", "5"])
        assert args.min_speakers == 2
        assert args.max_speakers == 5
