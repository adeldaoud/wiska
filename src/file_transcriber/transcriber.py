import logging, os, subprocess, tempfile
import soundfile as sf
from typing import Callable
from transcription import create_backend as create_transcription_backend
from transcription.base import TranscriptionSegment
from diarization import create_backend as create_diarization_backend
from diarization.base import SpeakerSegment
from file_transcriber.markdown_writer import MarkdownWriter
from file_transcriber.config import configured_model_name
from formatting.processor import FormattingProcessor

logger = logging.getLogger("wiska")

def _check_ffmpeg():
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=5)
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False

def _convert_to_wav(input_path: str) -> str:
    temp_file = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    temp_wav = temp_file.name
    temp_file.close()
    subprocess.run(
        ["ffmpeg", "-y", "-i", input_path, "-ar", "16000", "-ac", "1", temp_wav],
        capture_output=True, check=True,
    )
    return temp_wav

def _get_audio_duration(file_path: str) -> float:
    info = sf.info(file_path)
    return info.duration

def _align_speakers(transcription_segments, speaker_segments):
    """Align transcription segments with speaker labels.
    Returns dict mapping segment index to speaker name."""
    labels = {}
    for i, tseg in enumerate(transcription_segments):
        best_speaker = None
        best_overlap = 0
        for sseg in speaker_segments:
            overlap_start = max(tseg.start, sseg.start)
            overlap_end = min(tseg.end, sseg.end)
            overlap = max(0, overlap_end - overlap_start)
            if overlap > best_overlap:
                best_overlap = overlap
                best_speaker = sseg.speaker
        if best_speaker:
            labels[i] = best_speaker
    return labels

def transcribe_file(
    input_path, output_path=None, transcription_config=None, diarization_config=None,
    formatting_config=None, language=None, min_speakers=None, max_speakers=None,
    no_diarize=False, progress_callback=None,
) -> str:
    transcription_config = transcription_config or {}
    diarization_config = diarization_config or {}
    formatting_config = formatting_config or {}

    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Audio file not found: {input_path}")
    if not _check_ffmpeg():
        raise RuntimeError("ffmpeg not found on PATH. Install: https://ffmpeg.org/download.html")

    filename = os.path.basename(input_path)
    if output_path is None:
        base, _ = os.path.splitext(input_path)
        output_path = f"{base}_transcript.md"

    if progress_callback: progress_callback(0.0, "Converting audio...")

    temp_wav = None
    if not input_path.lower().endswith('.wav'):
        temp_wav = _convert_to_wav(input_path)
        audio_path = temp_wav
    else:
        audio_path = input_path

    try:
        duration = _get_audio_duration(audio_path)
        if progress_callback: progress_callback(0.1, "Loading transcription model...")

        t_backend = create_transcription_backend(transcription_config)
        t_backend.load_model(transcription_config)

        if progress_callback: progress_callback(0.2, "Transcribing...")
        segments = t_backend.transcribe_file(audio_path, language=language)
        detected_language = segments[0].language if segments else "en"
        if progress_callback: progress_callback(0.6, "Transcription complete.")

        speaker_labels = None
        do_diarize = (not no_diarize) and diarization_config.get("enabled", False)
        if do_diarize:
            if progress_callback: progress_callback(0.6, "Loading diarization model...")
            d_backend = create_diarization_backend(diarization_config)
            d_backend.load_model(diarization_config)
            if progress_callback: progress_callback(0.7, "Identifying speakers...")
            d_min = min_speakers or diarization_config.get("min_speakers")
            d_max = max_speakers or diarization_config.get("max_speakers")
            speaker_segments = d_backend.diarize(audio_path, min_speakers=d_min, max_speakers=d_max)
            speaker_labels = _align_speakers(segments, speaker_segments)
            if progress_callback: progress_callback(0.9, "Diarization complete.")

        formatter = FormattingProcessor(
            voice_commands=formatting_config.get("voice_commands", False),
            remove_fillers=formatting_config.get("remove_fillers", True),
            auto_capitalize=formatting_config.get("auto_capitalize", True),
        )
        for seg in segments:
            seg.text = formatter.process(seg.text)

        lang_names = {"en": "English", "sv": "Swedish"}
        lang_display = lang_names.get(detected_language, detected_language)
        model_name = configured_model_name(transcription_config)

        md_content = MarkdownWriter.generate(
            filename=filename, duration_seconds=duration, segments=segments,
            speaker_labels=speaker_labels, language=lang_display,
            model=f"whisper-{model_name}",
        )
        MarkdownWriter.write_to_file(md_content, output_path)
        if progress_callback: progress_callback(1.0, "Complete.")
        logger.info("Transcription saved")
        logger.debug("Transcription output path: %s", output_path)
        return output_path
    finally:
        if temp_wav and os.path.exists(temp_wav):
            os.remove(temp_wav)
