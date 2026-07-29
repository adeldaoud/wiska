# ASR Benchmarking Testbed

ASR benchmarking testbed for Wiska.

## What it does

Runs one or more ASR backends against a manifest of test clips and reports:
- **WER** — Word Error Rate (standard)
- **PNR** — Proper-Noun Recall (our custom metric: of the names in the reference, how many appear verbatim in the hypothesis?)
- **Language fidelity** — did the output stay in the expected language? (catches the Gemma-translates-Swedish bug)
- **Latency** and **RTF** (Real-Time Factor)

## Quickstart

```bash
# 1. Install the one extra dependency we need
pip install jiwer langdetect

# 2. Populate fixtures/audio/ with WAV files (interactive helper):
python tests/benchmark/import_from_logs.py --n 10

# 3. Run the benchmark (smoke mode = 3 clips per language, fast)
python -m tests.benchmark run --smoke

# 4. Or run a targeted subset
python -m tests.benchmark run --adapter parakeet+fuzzy --lang sv
```

Reports land in `tests/benchmark/cache/report-YYYYMMDD-HHMMSS.md` with the aggregate table also printed to stdout.

## Layout

```
tests/benchmark/
  adapters/              # one file per backend; all inherit adapters/base.Adapter
    base.py              # abstract Adapter + Hypothesis dataclass
    parakeet.py          # NVIDIA Parakeet TDT v3 via onnx-asr (current production)
  metrics/
    wer.py               # jiwer wrapper + shared text normalizer
    pnr.py               # Proper-Noun Recall
    langid.py            # language detection via langdetect
  fixtures/
    manifests/
    audio/               # gitignored — drop WAV files here
  cache/                 # gitignored — results + reports go here
  unit_tests/
    test_metrics.py              # WER, PNR, lang-fidelity math
    test_corpus_logger.py        # sidecar writes, per-machine files, user_id separation
    test_trailing_space.py       # clipboard-paste trailing-space handling
    test_outlook_parse.py        # quoted-reply body parsing (EN + SV formats)
    test_vocabulary_matcher.py   # fuzzy + phonetic custom-vocab matching
    test_smart_cleanup_safety.py # Gemma cleanup safety wrapper
    test_audio_quality.py        # loudness thresholds
    test_outlook_monitor.py      # send monitor liveness + #38 outcome classification
    test_capture_integrity.py    # per-dictation integrity check (audio + sidecar + outlook context)
    test_context_agent.py        # #13 language + style detection from email/app context
  manifest.py            # JSONL loader
  runner.py              # iterates adapters × clips, computes metrics
  report.py              # markdown report generator
  cli.py                 # argparse entry point
  import_from_logs.py    # helper: pull WAVs from logs/audio into fixtures
```

## Manifest format

One JSON object per line (JSONL):

```json
{"audio": "../audio/sv001.wav", "lang": "sv", "reference": "Luna Bar på Sundsgatan", "proper_nouns": ["Luna Bar", "Sundsgatan"], "tags": ["restaurant", "easy"]}
```

- `audio` is relative to the manifest file's directory
- `proper_nouns` is optional — auto-extracted from `reference` if omitted
- `context` is optional — either inline text or a filename in `fixtures/contexts/`
- `tags` enables per-category metrics (catch overfitting)

## Adding a new adapter

1. Create `adapters/my_backend.py` inheriting `Adapter`
2. Implement `load()` and `transcribe(audio_path, language_hint, context, hotwords) -> Hypothesis`
3. Register it in `adapters/__init__.py::get_adapter()`
4. Run: `python -m tests.benchmark run --adapter my_backend`

## Running the unit tests (no audio needed)

Pure-logic tests, no audio fixtures, no model downloads. The whole suite run in ~10 seconds locally.

```bash
# Run a single file
python tests/benchmark/unit_tests/test_metrics.py

# Run them all (bash / git-bash)
for f in tests/benchmark/unit_tests/test_*.py; do python -X utf8 "$f" || exit 1; done

# Or with pytest
pip install pytest && pytest tests/benchmark/unit_tests/
```

The suite includes a **regression test for the Swedish → English translation bug**: `test_lang_fidelity_swedish_translated_to_english`. If this ever fails, the cleanup layer is doing something it shouldn't.

CI runs the suite automatically on every push; see `.github/workflows/tests.yml`.

## Roadmap

- **Phase 1 (this):** WER + PNR + lang fidelity, Parakeet adapter only
- **Phase 2:** add faster-whisper adapter + Common Voice dataset download script
- **Phase 3:** cleanup-safety metric (measures whether Smart Cleanup preserves meaning)
- **Phase 4:** sherpa-onnx adapter with hotwords
- **Phase 5:** KB-Whisper adapter (Swedish-specialized)
- **Phase 6:** ✅ CI smoke test on every push (`.github/workflows/tests.yml`, shipped 2026-04-15)
