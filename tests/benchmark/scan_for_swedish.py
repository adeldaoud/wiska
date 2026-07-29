"""One-off: scan ALL recordings, find Swedish ones, build a manifest subset.

Iterates every recording in logs/audio/, transcribes with Parakeet, keeps
only Swedish (detected by å/ä/ö or Swedish common words), writes manifest.
"""

import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))


def is_swedish(text: str) -> bool:
    if any(c in text for c in "åäöÅÄÖ"):
        return True
    sv_words = {"och", "att", "det", "är", "för", "med", "inte", "har", "jag",
                "klockan", "borde", "också", "skulle", "mycket", "kommer"}
    words = set(text.casefold().split())
    return len(words & sv_words) >= 2


def extract_proper_nouns(text: str) -> list[str]:
    words = re.findall(r"\b[A-ZÀ-Ý][a-zà-ÿ]{2,}\b", text)
    common = {"The", "This", "That", "Hi", "Hello", "Dear", "From", "To",
              "Jag", "Vi", "Du", "Ni", "Det", "Den", "Men", "Vilken", "Nej", "Ja"}
    seen = set()
    out = []
    for w in words:
        if w in common or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out


def main():
    max_clips = int(sys.argv[1]) if len(sys.argv) > 1 else 10

    src_dir = REPO_ROOT / "logs" / "audio"
    dest_dir = HERE / "fixtures" / "audio"
    manifest_path = HERE / "fixtures" / "manifests" / "swedish.jsonl"

    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    # Older to newer (so s001 is earliest)
    all_wavs = sorted(src_dir.glob("recording_*.wav"), key=os.path.getmtime)
    all_wavs = [w for w in all_wavs if w.stat().st_size / 1024 >= 20]
    print(f"Scanning {len(all_wavs)} recordings for Swedish content...\n", flush=True)

    print("Loading Parakeet...", flush=True)
    import onnx_asr
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization=None)
    print("Loaded.\n", flush=True)

    swedish_clips = []
    for i, wav in enumerate(all_wavs, 1):
        try:
            result = model.recognize(str(wav))
            text = result.text.strip() if hasattr(result, "text") else str(result).strip()
        except Exception as e:
            print(f"[{i}/{len(all_wavs)}] {wav.name}: ERROR {e}")
            continue

        if not text or len(text.split()) < 3:
            continue

        if is_swedish(text):
            swedish_clips.append((wav, text))
            safe = text.encode("ascii", errors="replace").decode("ascii")
            print(f"[{i}/{len(all_wavs)}] SV  {wav.name}: {safe[:80]}")
            if len(swedish_clips) >= max_clips:
                break
        else:
            if i % 10 == 0:
                print(f"[{i}/{len(all_wavs)}] (searching...)")

    print(f"\nFound {len(swedish_clips)} Swedish clips")

    import json
    manifest_lines = []
    for idx, (wav, text) in enumerate(swedish_clips, 1):
        new_name = f"sv{idx:03d}.wav"
        new_path = dest_dir / new_name
        shutil.copy2(wav, new_path)
        entry = {
            "audio": f"../audio/{new_name}",
            "lang": "sv",
            "reference": text,
            "proper_nouns": extract_proper_nouns(text),
            "tags": ["bootstrap-swedish"],
            "notes": f"from {wav.name} — ref auto-generated, verify before trusting WER",
        }
        manifest_lines.append(json.dumps(entry, ensure_ascii=False))

    if manifest_lines:
        manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
        print(f"\nWrote manifest: {manifest_path}")


if __name__ == "__main__":
    main()
