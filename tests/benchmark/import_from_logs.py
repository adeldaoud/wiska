"""Helper: copy recent debug recordings from logs/audio into fixtures/audio.

Usage:
    python tests/benchmark/import_from_logs.py [--n 10]

Copies the N most recent .wav files from logs/audio/ into
tests/benchmark/fixtures/audio/ with sanitized numeric names
(sv001.wav, en001.wav, ...) assuming you tell it the language of each.

This is interactive — it prints each filename and asks for a language
code + reference transcription. Press Ctrl-C to stop at any point.

Alternatively, just copy WAVs manually and edit the sample manifest by hand.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10, help="How many recent clips to import")
    ap.add_argument("--source", default="logs/audio",
                    help="Source dir (relative to repo root)")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parent.parent.parent
    src_dir = repo_root / args.source
    dest_dir = Path(__file__).resolve().parent / "fixtures" / "audio"
    manifest_path = Path(__file__).resolve().parent / "fixtures" / "manifests" / "imported.jsonl"

    if not src_dir.exists():
        print(f"ERROR: source dir not found: {src_dir}")
        return 1

    wavs = sorted(src_dir.glob("*.wav"), key=os.path.getmtime, reverse=True)[: args.n]
    if not wavs:
        print(f"No .wav files in {src_dir}")
        return 1

    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"\nFound {len(wavs)} recent recording(s) in {src_dir}")
    print(f"Will copy into {dest_dir}")
    print(f"Manifest will be written to {manifest_path}")
    print("\nFor each clip, enter: language code (en/sv/ar), then the reference text.")
    print("Empty language = skip this clip. Ctrl-C aborts.\n")

    counter_by_lang = {}
    manifest_lines = []

    try:
        for wav in wavs:
            size_kb = wav.stat().st_size / 1024
            print(f"--- {wav.name} ({size_kb:.0f} KB) ---")
            lang = input("  Language (en/sv/ar, blank=skip): ").strip().lower()
            if not lang:
                print("  skipped")
                continue
            ref = input("  Reference text: ").strip()
            if not ref:
                print("  no reference — skipped")
                continue

            n = counter_by_lang.get(lang, 0) + 1
            counter_by_lang[lang] = n
            new_name = f"{lang}{n:03d}.wav"
            new_path = dest_dir / new_name
            shutil.copy2(wav, new_path)
            print(f"  -> {new_name}")

            manifest_lines.append(
                f'{{"audio": "../audio/{new_name}", "lang": "{lang}", '
                f'"reference": {_json_str(ref)}, "tags": ["imported"]}}'
            )
    except KeyboardInterrupt:
        print("\n(stopped)")

    if manifest_lines:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        existing = ""
        if manifest_path.exists():
            existing = manifest_path.read_text(encoding="utf-8").rstrip() + "\n"
        manifest_path.write_text(existing + "\n".join(manifest_lines) + "\n", encoding="utf-8")
        print(f"\nWrote {len(manifest_lines)} manifest entries to {manifest_path}")
        print(f"Run: python -m tests.benchmark run --manifest {manifest_path}")

    return 0


def _json_str(s: str) -> str:
    import json
    return json.dumps(s, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())
