import logging, os
from .base import DiarizationBackend, SpeakerSegment

logger = logging.getLogger("wiska")

class PyannoteDiarizationBackend(DiarizationBackend):
    def __init__(self):
        self.pipeline = None

    def load_model(self, config: dict) -> None:
        from pyannote.audio import Pipeline
        hf_token = config.get("hf_token") or os.environ.get("HF_TOKEN")
        if not hf_token:
            raise RuntimeError(
                "HuggingFace token required for pyannote.audio. "
                "Set HF_TOKEN environment variable or diarization.hf_token in config."
            )
        cache_dir = config.get("model_path", "./models/pyannote")
        os.makedirs(cache_dir, exist_ok=True)
        logger.info("Loading pyannote speaker diarization pipeline...")
        self.pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1", token=hf_token, cache_dir=cache_dir,
        )
        try:
            import torch
            if torch.cuda.is_available():
                self.pipeline.to(torch.device("cuda"))
                logger.info("Diarization pipeline moved to GPU.")
        except Exception:
            logger.info("Diarization running on CPU.")
        logger.info("Diarization model loaded.")

    def diarize(self, audio_path, min_speakers=None, max_speakers=None):
        if self.pipeline is None:
            raise RuntimeError("Model not loaded. Call load_model() first.")
        kwargs = {}
        if min_speakers is not None: kwargs["min_speakers"] = min_speakers
        if max_speakers is not None: kwargs["max_speakers"] = max_speakers
        logger.info("Running diarization...")
        logger.debug("Diarization input path: %s", audio_path)
        diarization = self.pipeline(audio_path, **kwargs)
        segments = []
        speaker_map = {}
        speaker_count = 0
        for turn, _, speaker in diarization.itertracks(yield_label=True):
            if speaker not in speaker_map:
                speaker_count += 1
                speaker_map[speaker] = f"Speaker {speaker_count}"
            segments.append(SpeakerSegment(start=turn.start, end=turn.end, speaker=speaker_map[speaker]))
        logger.info(f"Diarization complete: {speaker_count} speakers detected.")
        return segments
