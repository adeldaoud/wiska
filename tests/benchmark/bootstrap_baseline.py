"""One-shot helper: seed fixtures with recent recordings + Parakeet-derived references.

This produces a bootstrap manifest where references come from the current production
transcription pipeline itself. WER against this reference is 0% by definition — but
latency, RTF, PNR, and language-fidelity are all real measurements, and the manifest
can be hand-edited afterwards to correct any transcription errors.

Usage:
    python tests/benchmark/bootstrap_baseline.py --n 10

Output: fixtures/audio/bXXX.wav + fixtures/manifests/bootstrap.jsonl
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))


def extract_proper_nouns(text: str) -> list[str]:
    """Capitalized words not in the common-words allowlist."""
    words = re.findall(r"\b[A-ZÀ-Ý][a-zà-ÿ]{2,}\b", text)
    common = {
        "The", "This", "That", "These", "Those", "Hi", "Hello", "Dear", "From", "To",
        "Jag", "Vi", "Du", "Ni", "Det", "Den", "Vilken", "Nej", "Ja",
    }
    seen = set()
    out = []
    for w in words:
        if w in common or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out


def detect_lang(text: str) -> str:
    """Swedish / English detection. Same heuristic as result_thread.py."""
    if any(c in text for c in "åäöÅÄÖ"):
        return "sv"
    swedish_words = {
        "och", "att", "det", "är", "för", "med", "inte", "har", "som", "kan",
        "jag", "den", "ett", "var", "på", "vi", "ska", "till", "om", "men",
        "klockan", "borde", "också",
    }
    words = set(text.casefold().split())
    if len(words & swedish_words) >= 2:
        return "sv"
    return "en"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10, help="Number of recent recordings")
    ap.add_argument("--min-size-kb", type=float, default=20.0,
                    help="Skip recordings smaller than this (likely silent/aborted)")
    args = ap.parse_args()

    src_dir = REPO_ROOT / "logs" / "audio"
    dest_dir = HERE / "fixtures" / "audio"
    manifest_path = HERE / "fixtures" / "manifests" / "bootstrap.jsonl"

    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    wavs = sorted(src_dir.glob("recording_*.wav"), key=os.path.getmtime, reverse=True)
    wavs = [w for w in wavs if w.stat().st_size / 1024 >= args.min_size_kb]
    wavs = wavs[: args.n]

    if not wavs:
        print(f"No recordings ≥{args.min_size_kb}KB in {src_dir}")
        return 1

    print(f"Loading Parakeet TDT v3 (fp32)...", flush=True)
    import onnx_asr
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization=None)
    print(f"Loaded.\n", flush=True)

    manifest_lines = []
    counter = {"sv": 0, "en": 0}

    for i, wav in enumerate(wavs, 1):
        size_kb = wav.stat().st_size / 1024
        print(f"[{i}/{len(wavs)}] {wav.name} ({size_kb:.0f} KB)", flush=True)

        t0 = time.perf_counter()
        result = model.recognize(str(wav))
        elapsed = time.perf_counter() - t0
        text = result.text.strip() if hasattr(result, "text") else str(result).strip()

        if not text:
            print(f"  (empty transcription — skipped)")
            continue

        lang = detect_lang(text)
        counter[lang] += 1
        new_name = f"{lang}{counter[lang]:03d}.wav"
        new_path = dest_dir / new_name
        shutil.copy2(wav, new_path)

        nouns = extract_proper_nouns(text)

        safe = text.encode("ascii", errors="replace").decode("ascii")
        print(f"  [{lang}, {elapsed:.2f}s] {safe[:90]}")
        if nouns:
            safe_n = ", ".join(nouns[:5]).encode("ascii", errors="replace").decode("ascii")
            print(f"  nouns: {safe_n}")

        entry = {
            "audio": f"../audio/{new_name}",
            "lang": lang,
            "reference": text,
            "proper_nouns": nouns,
            "tags": ["bootstrap", f"{lang}-bootstrap"],
            "notes": f"reference auto-generated from Parakeet — verify before trusting WER",
        }
        manifest_lines.append(json.dumps(entry, ensure_ascii=False))

    if manifest_lines:
        manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
        print(f"\nWrote {len(manifest_lines)} entries to {manifest_path}")
        print(f"\nRun the baseline with:")
        print(f"  python -m tests.benchmark run --manifest {manifest_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
