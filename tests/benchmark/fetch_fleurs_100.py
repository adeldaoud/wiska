"""Rebuild FLEURS fixtures at 100 clips per language for tighter statistical
significance (issue #42, two-track benchmark strategy).

Reads FLEURS cached tars (sv_se, en_us) from the HuggingFace hub cache, picks
ONE clip per unique sentence ID (so we get 100 *linguistically distinct*
utterances rather than 100 recordings of ~33 sentences), converts 32-bit float
WAV to 16 kHz int16 PCM, and writes manifests.

Run: python tests/benchmark/fetch_fleurs_100.py
"""

import csv
import gzip
import io
import json
import shutil
import tarfile
from pathlib import Path

import numpy as np
import soundfile as sf

_REPO = Path(__file__).resolve().parents[2]
_SNAPSHOT = Path.home() / ".cache" / "huggingface" / "hub" / "datasets--google--fleurs" / "snapshots" / "d7c758a6dceecd54a98cac43404d3d576e721f07"
_FIXTURES_AUDIO = _REPO / "tests" / "benchmark" / "fixtures" / "audio" / "fleurs"
_FIXTURES_MANIFEST = _REPO / "tests" / "benchmark" / "fixtures" / "manifests"

LANGS = {
    "sv": "sv_se",
    "en": "en_us",
}
CLIPS_PER_LANG = 100


def _read_tsv(tsv_path: Path) -> list[dict]:
    """FLEURS test.tsv is 7 columns, no header:
    sentence_id, filename, raw_sentence, normalized_sentence, phones, duration_ms, gender."""
    rows = []
    with open(tsv_path, encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 4:
                continue
            rows.append({
                "sentence_id": parts[0],
                "filename": parts[1],
                "raw": parts[2],
                "normalized": parts[3],
            })
    return rows


def _pick_one_per_sentence(rows: list[dict], limit: int) -> list[dict]:
    """Return the first row for each unique sentence_id, up to `limit` rows."""
    seen = set()
    out = []
    for r in rows:
        sid = r["sentence_id"]
        if sid in seen:
            continue
        seen.add(sid)
        out.append(r)
        if len(out) >= limit:
            break
    return out


def _extract_and_convert(tar_path: Path, wanted: set[str], out_dir: Path) -> dict[str, Path]:
    """Extract only the wanted wav filenames from the tar and save as 16k int16 PCM.
    Returns {filename: output_path}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, Path] = {}
    with tarfile.open(tar_path, mode="r:gz") as tf:
        for member in tf:
            if not member.isfile():
                continue
            name = Path(member.name).name
            if name not in wanted:
                continue
            f = tf.extractfile(member)
            if f is None:
                continue
            raw = f.read()
            data, sr = sf.read(io.BytesIO(raw), always_2d=False)
            # Mono, int16, 16 kHz
            if data.ndim > 1:
                data = data.mean(axis=1)
            if sr != 16000:
                # FLEURS is already 16k; defensive fallback using simple resample.
                ratio = 16000 / sr
                new_len = int(round(len(data) * ratio))
                data = np.interp(
                    np.linspace(0, len(data), new_len, endpoint=False),
                    np.arange(len(data)), data,
                )
                sr = 16000
            if data.dtype != np.int16:
                peak = max(1e-9, float(np.max(np.abs(data))))
                scaled = np.clip(data / peak, -1.0, 1.0)
                data = (scaled * 32767.0).astype(np.int16)
            out_path = out_dir / name
            sf.write(str(out_path), data, sr, subtype="PCM_16")
            results[name] = out_path
    return results


def main() -> int:
    _FIXTURES_MANIFEST.mkdir(parents=True, exist_ok=True)
    for lang_code, fleurs_lang in LANGS.items():
        lang_dir = _SNAPSHOT / "data" / fleurs_lang
        tsv_path = lang_dir / "test.tsv"
        tar_path = lang_dir / "audio" / "test.tar.gz"
        if not tsv_path.exists() or not tar_path.exists():
            print(f"[{lang_code}] MISSING: {tsv_path} or {tar_path}")
            return 1

        rows = _read_tsv(tsv_path)
        chosen = _pick_one_per_sentence(rows, CLIPS_PER_LANG)
        print(f"[{lang_code}] chose {len(chosen)} clips from {len(rows)} rows "
              f"({len({r['sentence_id'] for r in rows})} unique sentences)")

        wanted = {r["filename"] for r in chosen}
        out_audio_dir = _FIXTURES_AUDIO / lang_code
        # Wipe old clips so the fixture state matches the new manifest.
        if out_audio_dir.exists():
            shutil.rmtree(out_audio_dir)
        extracted = _extract_and_convert(tar_path, wanted, out_audio_dir)
        print(f"[{lang_code}] extracted {len(extracted)} WAVs to {out_audio_dir}")

        manifest_path = _FIXTURES_MANIFEST / f"fleurs-{lang_code}.jsonl"
        with open(manifest_path, "w", encoding="utf-8") as f:
            for r in chosen:
                if r["filename"] not in extracted:
                    continue
                entry = {
                    "audio": f"../audio/fleurs/{lang_code}/{r['filename']}",
                    "lang": lang_code,
                    "reference": r["normalized"],
                    "proper_nouns": [],
                    "tags": ["fleurs", f"fleurs-{lang_code}"],
                    "notes": f"FLEURS test clip id={r['sentence_id']}",
                }
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"[{lang_code}] wrote manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
