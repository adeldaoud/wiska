"""Manifest loader — JSONL format describing test clips.

Each line of a manifest file is one test clip:

    {"audio": "fixtures/audio/sv001.wav",
     "lang": "sv",
     "reference": "Luna Bar på Sundsgatan klockan fem",
     "proper_nouns": ["Luna Bar", "Sundsgatan"],
     "context": "sample_email",
     "tags": ["restaurant-name", "easy"]}

- `audio`: path relative to manifest file's directory
- `lang`: ISO 639-1 code (en, sv, ar)
- `reference`: ground-truth transcription
- `proper_nouns`: optional — if omitted, auto-extracted from reference
- `context`: optional key into fixtures/contexts/ (e.g. email body for biasing)
- `tags`: free-form labels for per-category reporting
"""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Clip:
    audio: str           # absolute path
    lang: str
    reference: str
    proper_nouns: list[str] = field(default_factory=list)
    context: str = ""    # context text (not context key — already resolved)
    context_id: str = ""  # original key for reporting
    tags: list[str] = field(default_factory=list)
    notes: str = ""

    @property
    def clip_id(self) -> str:
        return Path(self.audio).stem


def _auto_extract_proper_nouns(text: str) -> list[str]:
    """Regex fallback — capitalized words excluding common sentence starts.

    Mirrors the heuristic in src/vocabulary_matcher.py but simpler; the
    manifest's explicit `proper_nouns` field should be preferred whenever
    possible.
    """
    words = re.findall(
        r'\b[A-ZÀ-Ý][a-zà-ÿ]{2,}\b',
        text,
    )
    common = {
        'The', 'This', 'That', 'These', 'Those', 'Hi', 'Hello', 'Dear',
        'Jag', 'Vi', 'Du', 'Ni', 'Det', 'Den',
    }
    seen = set()
    out = []
    for w in words:
        if w in common or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out


def load_manifest(manifest_path: str, context_dir: str | None = None) -> list[Clip]:
    """Load a JSONL manifest and return Clip objects with resolved paths.

    Audio paths are resolved relative to the manifest file's directory.
    If `context` field is a filename, it's loaded from context_dir (defaults
    to ../contexts relative to manifest). If it's inline text, used as-is.
    """
    manifest_path = Path(manifest_path).resolve()
    base_dir = manifest_path.parent
    if context_dir is None:
        context_dir = base_dir.parent / "contexts"
    else:
        context_dir = Path(context_dir)

    clips = []
    with open(manifest_path, encoding="utf-8") as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"{manifest_path}:{line_num}: invalid JSON: {e}")

            audio = (base_dir / raw["audio"]).resolve()

            # Resolve context — either inline text or a filename in context_dir
            context_id = raw.get("context", "")
            context_text = ""
            if context_id:
                ctx_file = context_dir / f"{context_id}.txt"
                if ctx_file.exists():
                    context_text = ctx_file.read_text(encoding="utf-8")
                else:
                    # Treat the context field as inline text
                    context_text = context_id
                    context_id = "(inline)"

            # Auto-extract proper nouns if not provided
            nouns = raw.get("proper_nouns")
            if nouns is None:
                nouns = _auto_extract_proper_nouns(raw["reference"])

            clips.append(Clip(
                audio=str(audio),
                lang=raw["lang"],
                reference=raw["reference"],
                proper_nouns=nouns,
                context=context_text,
                context_id=context_id,
                tags=raw.get("tags", []),
                notes=raw.get("notes", ""),
            ))
    return clips


def validate_manifest(clips: list[Clip]) -> list[str]:
    """Return a list of problems (empty = valid)."""
    problems = []
    for i, c in enumerate(clips):
        if not os.path.exists(c.audio):
            problems.append(f"clip {i} ({c.clip_id}): audio file missing: {c.audio}")
        if not c.reference.strip():
            problems.append(f"clip {i} ({c.clip_id}): empty reference")
        if c.lang not in ("en", "sv", "ar", "de", "fr", "es", "it"):
            problems.append(f"clip {i} ({c.clip_id}): unsupported lang '{c.lang}'")
    return problems
