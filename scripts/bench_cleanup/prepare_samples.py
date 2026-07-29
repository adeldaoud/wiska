#!/usr/bin/env python3
"""Prepare stratified cleanup benchmark samples from LocalWisper corpus sidecars."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import socket
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_CORPUS = Path.home() / "wiska-corpus"
DEFAULT_OUT = HERE / "samples.json"

WORD_RE = re.compile(r"[A-Za-zÀ-ÿ0-9]+(?:['-][A-Za-zÀ-ÿ0-9]+)?")
SV_MARKERS = {
    "att", "och", "det", "den", "jag", "du", "vi", "ni", "ska", "kan",
    "inte", "för", "från", "till", "med", "på", "är", "har", "som",
}
EN_MARKERS = {
    "the", "and", "that", "this", "please", "meeting", "tomorrow", "today",
    "with", "from", "for", "can", "will", "should", "notes", "agenda",
}

# Verified in src/corpus_logger.py DictationRecord sidecar writer.
RAW_FIELD_CANDIDATES = (
    "pipeline_outputs.parakeet_raw",
    "pipeline_outputs.fuzzy_corrected",
    "pipeline_outputs.pipeline_final",
    "parakeet_raw",
)


def tokenize_words(text: str) -> list[str]:
    return WORD_RE.findall(text or "")


def normalize_text(text: str) -> str:
    return " ".join((text or "").lower().split())


def normalize_lang(lang: str | None) -> str:
    value = (lang or "").lower().strip()
    if value.startswith("sv") or value in {"se", "swe", "swedish"}:
        return "sv"
    if value.startswith("en") or value in {"eng", "english"}:
        return "en"
    return "unknown"


def detect_language(text: str) -> str:
    words = {w.lower() for w in tokenize_words(text)}
    sv_score = sum(1 for w in words if w in SV_MARKERS)
    en_score = sum(1 for w in words if w in EN_MARKERS)
    if re.search(r"[åäöÅÄÖ]", text or ""):
        sv_score += 2
    if sv_score > en_score and sv_score > 0:
        return "sv"
    if en_score > sv_score and en_score > 0:
        return "en"
    return "unknown"


def classify_length(text: str) -> str:
    wc = len(tokenize_words(text))
    if wc <= 12:
        return "short"
    if wc <= 35:
        return "medium"
    return "long"


def get_nested(data: dict[str, Any], dotted: str) -> Any:
    current: Any = data
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def first_text_field(data: dict[str, Any]) -> tuple[str, str]:
    for field in RAW_FIELD_CANDIDATES:
        value = get_nested(data, field)
        if isinstance(value, str) and value.strip():
            return value.strip(), field
    return "", ""


def sidecar_lang(data: dict[str, Any], text: str) -> str:
    langs = data.get("languages") or {}
    candidates = [
        langs.get("dictation_expected"),
        langs.get("dictation_detected"),
        langs.get("context_detected"),
        langs.get("email_language"),
        data.get("dictation_expected_lang"),
        data.get("dictation_detected_lang"),
    ]
    for candidate in candidates:
        normalized = normalize_lang(candidate)
        if normalized in {"en", "sv"}:
            return normalized
    return detect_language(text)


def sidecar_proper_nouns(data: dict[str, Any]) -> list[str]:
    candidates = [
        data.get("proper_nouns_expected"),
        data.get("context_proper_nouns"),
        get_nested(data, "context.proper_nouns"),
    ]
    for value in candidates:
        if isinstance(value, list):
            return [str(v) for v in value if str(v).strip()]
    return []


def iter_sidecars(corpus_root: Path, max_sidecars: int) -> list[Path]:
    audio_dir = corpus_root / "audio"
    if not audio_dir.is_dir():
        return []
    paths = sorted(audio_dir.rglob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return paths[:max_sidecars] if max_sidecars > 0 else paths


def sample_from_sidecar(path: Path, corpus_root: Path, min_words: int, max_words: int) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None

    text, raw_field = first_text_field(data)
    if not text:
        return None

    word_count = len(tokenize_words(text))
    if word_count < min_words or word_count > max_words:
        return None

    lang = sidecar_lang(data, text)
    if lang not in {"en", "sv"}:
        return None

    rel = path.relative_to(corpus_root).as_posix()
    timestamp = str(data.get("timestamp") or path.stem)
    sample_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{lang}-{classify_length(text)}-{path.parent.name}-{path.stem}")

    return {
        "id": sample_id,
        "text": text,
        "lang": lang,
        "length_class": classify_length(text),
        "word_count": word_count,
        "proper_nouns": sidecar_proper_nouns(data),
        "source": rel,
        "source_sidecar": rel,
        "raw_field": raw_field,
        "timestamp": timestamp,
        "pipeline_final": get_nested(data, "pipeline_outputs.pipeline_final") or "",
        "email_subject": get_nested(data, "email.subject") or "",
        "hostname": path.parent.name,
    }


def collect_candidates(args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    corpus_root = Path(args.corpus).expanduser()
    seen_text: set[str] = set()
    candidates: list[dict[str, Any]] = []
    scanned = 0
    skipped_duplicate = 0

    for path in iter_sidecars(corpus_root, args.max_sidecars):
        scanned += 1
        sample = sample_from_sidecar(path, corpus_root, args.min_words, args.max_words)
        if sample is None:
            continue
        key = normalize_text(sample["text"])
        if key in seen_text:
            skipped_duplicate += 1
            continue
        seen_text.add(key)
        candidates.append(sample)

    stats = {
        "corpus_root": str(corpus_root),
        "scanned_sidecars": scanned,
        "candidate_count": len(candidates),
        "skipped_duplicate": skipped_duplicate,
        "raw_field_priority": list(RAW_FIELD_CANDIDATES),
    }
    return candidates, stats


def select_stratified(
    candidates: list[dict[str, Any]],
    per_bucket: int,
    seed: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rng = random.Random(seed)
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {
        (lang, length): []
        for lang in ("en", "sv")
        for length in ("short", "medium", "long")
    }

    for sample in candidates:
        key = (sample["lang"], sample["length_class"])
        if key in buckets:
            buckets[key].append(sample)

    selected: list[dict[str, Any]] = []
    bucket_counts: dict[str, int] = {}
    selected_counts: dict[str, int] = {}

    for key, items in buckets.items():
        label = f"{key[0]}-{key[1]}"
        bucket_counts[label] = len(items)
        items = list(items)
        rng.shuffle(items)
        items.sort(key=lambda s: (0 if s.get("proper_nouns") else 1, s.get("word_count", 0)))
        take = items[:per_bucket]
        selected_counts[label] = len(take)
        selected.extend(take)

    selected.sort(key=lambda s: (s["lang"], s["length_class"], s["id"]))
    stats = {
        "bucket_counts": bucket_counts,
        "selected_counts": selected_counts,
        "selected_total": len(selected),
        "per_bucket": per_bucket,
        "seed": seed,
    }
    return selected, stats


def build_output(samples: list[dict[str, Any]], stats: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "created_by": socket.gethostname(),
        "description": "Stratified LocalWisper cleanup benchmark samples from corpus sidecars.",
        "raw_field": "pipeline_outputs.parakeet_raw",
        "stats": stats,
        "samples": samples,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build scripts/bench_cleanup/samples.json from corpus sidecars.")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS),
                        help="LocalWisper corpus root, default ~/wiska-corpus.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output samples.json path.")
    parser.add_argument("--per-bucket", type=int, default=8,
                        help="Samples per en/sv x short/medium/long bucket.")
    parser.add_argument("--max-sidecars", type=int, default=5000,
                        help="Newest sidecars to scan. Use 0 for all.")
    parser.add_argument("--min-words", type=int, default=3)
    parser.add_argument("--max-words", type=int, default=120)
    parser.add_argument("--seed", type=int, default=20260723)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    candidates, collect_stats = collect_candidates(args)
    selected, select_stats = select_stratified(candidates, args.per_bucket, args.seed)
    stats = {**collect_stats, **select_stats}
    output = build_output(selected, stats)

    out_path = Path(args.out).expanduser()
    if args.dry_run:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {out_path} with {len(selected)} samples")
    for bucket, count in sorted(select_stats["selected_counts"].items()):
        total = select_stats["bucket_counts"].get(bucket, 0)
        print(f"  {bucket}: {count}/{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())