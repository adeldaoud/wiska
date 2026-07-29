"""ASR backend adapters.

Each adapter wraps one speech-recognition system behind a uniform
interface so the runner can treat them interchangeably.
"""

from .base import Adapter, Hypothesis
from .parakeet import ParakeetAdapter
from .parakeet_cleanup import ParakeetWithCleanupAdapter
from .whisper import WhisperAdapter
from .canary import CanaryAdapter

__all__ = [
    "Adapter", "Hypothesis", "ParakeetAdapter",
    "ParakeetWithCleanupAdapter", "WhisperAdapter", "CanaryAdapter",
]


def get_adapter(name: str) -> Adapter:
    """Factory — map a short name to an adapter instance."""
    name = name.lower()
    # Parakeet family
    if name in ("parakeet", "parakeet-fuzzy", "parakeet+fuzzy"):
        return ParakeetAdapter(use_fuzzy=True)
    if name == "parakeet-raw":
        return ParakeetAdapter(use_fuzzy=False)
    if name in ("parakeet+fuzzy+cleanup", "parakeet-cleanup", "parakeet+cleanup"):
        return ParakeetWithCleanupAdapter()
    if name in ("parakeet+fuzzy+cleanup-explicit_names", "parakeet+cleanup-b",
                "parakeet+fuzzy+cleanup-b"):
        return ParakeetWithCleanupAdapter(prompt_variant="explicit_names")
    # Canary
    if name in ("canary", "canary+fuzzy", "canary-1b", "canary-1b-v2"):
        return CanaryAdapter(use_fuzzy=True)
    if name == "canary-raw":
        return CanaryAdapter(use_fuzzy=False)
    # Whisper family — accept "whisper-<size>", "whisper-<size>-noprompt",
    # "whisper-<size>+fuzzy" (post-hoc fuzzy correction on top of Whisper)
    if name.startswith("whisper-"):
        rest = name[len("whisper-"):]
        use_fuzzy = False
        if "+fuzzy" in rest:
            rest = rest.replace("+fuzzy", "")
            use_fuzzy = True
        if rest.endswith("-noprompt"):
            size = rest[:-len("-noprompt")]
            return WhisperAdapter(model_size=size, use_initial_prompt=False, use_fuzzy=use_fuzzy)
        return WhisperAdapter(model_size=rest, use_initial_prompt=True, use_fuzzy=use_fuzzy)
    # KB-Whisper shortcuts (Swedish-specialized fine-tunes of Whisper)
    if name in ("kb-whisper-small", "kbwhisper-small"):
        return WhisperAdapter(model_size="KBLab/kb-whisper-small", use_initial_prompt=True)
    if name in ("kb-whisper-small+fuzzy", "kbwhisper-small+fuzzy"):
        return WhisperAdapter(model_size="KBLab/kb-whisper-small", use_initial_prompt=True, use_fuzzy=True)
    if name in ("kb-whisper-large", "kbwhisper-large"):
        return WhisperAdapter(model_size="KBLab/kb-whisper-large", use_initial_prompt=True)
    raise ValueError(f"unknown adapter: {name}")
