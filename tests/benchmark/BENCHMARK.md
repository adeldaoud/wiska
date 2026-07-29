# LocalWisper ASR Benchmark — Reproducing Cross-Backend Tests

This doc is the how-to for running cross-backend ASR benchmarks on any machine that has the LocalWisper repo cloned. Audio fixtures are fetched from the public FLEURS dataset (`fetch_fleurs_100.py`); the testbed is in the repo.

## What the benchmark measures

Every run produces these per-clip metrics (and aggregates across all clips):

| Metric | Direction | Meaning |
|---|---|---|
| **WER** (Word Error Rate) | ↓ lower better | 0% = perfect, 100% = every word wrong |
| **PNR** (Proper Noun Recall) | ↑ higher better | of the names in the reference, what fraction appear in the hypothesis (case-folded substring match) |
| **Lang fidelity** | ↑ higher better | did the output stay in the expected language (`langdetect`)? |
| **Latency** | ↓ lower better | wall-clock time per clip, milliseconds (includes model decode, not load) |
| **RTF** (Real-Time Factor) | ↓ lower better | latency / audio duration. <1 = faster than realtime, >1 = slower |

Per-clip metadata is saved to `tests/benchmark/cache/results-<timestamp>.jsonl`; aggregate reports to `cache/report-<timestamp>.md`.

## Available adapters

| Name | Backend | Context mechanism | Notes |
|---|---|---|---|
| `parakeet+fuzzy` | NVIDIA Parakeet TDT 0.6B v3 (onnx-asr) | Post-hoc fuzzy match | Current production default |
| `parakeet-raw` | Same | None | Baseline — Parakeet without any context |
| `parakeet+fuzzy+cleanup` | Parakeet + Gemma cleanup | Fuzzy + LLM | With safety wrapper |
| `parakeet+fuzzy+cleanup-b` | Parakeet + Gemma with explicit name preservation prompt | Fuzzy + LLM | Better than +cleanup on our data |
| `canary` | NVIDIA Canary 1B v2 (onnx-asr) | Post-hoc fuzzy | Has a language-hint bug — needs fix |
| `whisper-<size>` | faster-whisper, any HF model name | `initial_prompt` | e.g. `whisper-base`, `whisper-small`, `whisper-large-v3` |
| `whisper-<size>+fuzzy` | faster-whisper + post-hoc fuzzy | Both initial_prompt AND fuzzy | Belt-and-suspenders |
| `kb-whisper-small` | KBLab Swedish-specialized Whisper-small | `initial_prompt` | Best Swedish WER on independent corpus |
| `kb-whisper-small+fuzzy` | Same + post-hoc fuzzy | Both | Production-viable Swedish candidate |

## Running a benchmark

### Prerequisites

1. LocalWisper repo cloned and `pip install -r requirements-py312.txt` done
2. Testbed deps: `pip install jiwer langdetect jellyfish datasets faster-whisper`
3. (Optional) your own HuggingFace token in `.env` at the repo root, if a gated model requires it


### Fetch fixtures (first time on a new machine)

```bash
# From repo root, copy FLEURS fixtures to the testbed's expected location
python tests/benchmark/fetch_fleurs_100.py   # builds the fixtures from a local google/fleurs HuggingFace cache (first: load the dataset once with the datasets library; see the script header)

```

On Windows PowerShell:

```powershell
python tests/benchmark/fetch_fleurs_100.py   # builds the fixtures from a local google/fleurs HuggingFace cache (first: load the dataset once with the datasets library; see the script header)

```

### Run the cross-backend Swedish benchmark

```bash
python -m tests.benchmark run \
  --manifest tests/benchmark/fixtures/manifests/fleurs-sv.jsonl \
  --adapter parakeet+fuzzy \
  --adapter whisper-large-v3+fuzzy \
  --adapter kb-whisper-small+fuzzy
```

Runtime: ~10-12 minutes on CPU (whisper-large-v3 is the slow one).

### Run the cross-backend English benchmark

```bash
python -m tests.benchmark run \
  --manifest tests/benchmark/fixtures/manifests/fleurs-en.jsonl \
  --adapter parakeet+fuzzy \
  --adapter whisper-large-v3+fuzzy \
  --adapter whisper-small+fuzzy
```

Runtime: ~10 minutes on CPU.

### Fast iteration (single adapter)

```bash
python -m tests.benchmark run \
  --manifest tests/benchmark/fixtures/manifests/fleurs-sv.jsonl \
  --adapter parakeet+fuzzy
```

Runtime: ~30 seconds.

### Keeping results

After a run, generated files are in `tests/benchmark/cache/`:
- `results-<timestamp>.jsonl` — raw per-clip data (not committed to git by default)
- `report-<timestamp>.md` — human-readable aggregate

Copy any runs you want to keep to a location of your choice; the cache directory is
gitignored and safe to clear.

That script also copies any `experiments/<name>/samples.md` files you've curated.

## Reading the report

`cache/report-*.md` has three levels of detail:

1. **Aggregate table** — one row per adapter, means across all clips
2. **Per-language breakdown** — same but split by clip.lang
3. **Per-tag breakdown** — split by clip.tags (e.g. `hard-case`, `short`, `restaurant-name`)
4. **Per-clip detail** — every clip × adapter × hypothesis, only if run had ≤50 clips total

## Comparing against baselines

Baselines for meaningful version boundaries are saved in `tests/benchmark/cache/baselines/`:

```
v0.4.2-second-pc-fixes-swedish.jsonl     ← pre-Smart-Cleanup baseline
post-37-swedish.jsonl                    ← after fuzzy logging fix
post-35-swedish.jsonl                    ← after Metaphone phonetic fallback
post-smart-cleanup-swedish.jsonl         ← after Smart Cleanup re-enable
post-36-swedish.jsonl                    ← after too-quiet warning
```

To compare a fresh run against one of these baselines:

```python
import json

def load(p):
    return [json.loads(l) for l in open(p, encoding='utf-8') if l.strip()]

def mean_wer(rows, adapter):
    xs = [r['wer'] for r in rows if r['adapter'] == adapter]
    return sum(xs) / len(xs)

pre  = load('tests/benchmark/cache/baselines/post-36-swedish.jsonl')
post = load('tests/benchmark/cache/results-<new timestamp>.jsonl')

print(f"WER pre  {mean_wer(pre, 'parakeet+fuzzy')*100:.1f}%")
print(f"WER post {mean_wer(post, 'parakeet+fuzzy')*100:.1f}%")
```

Regression rule of thumb: WER > pre by more than 1 pp, or latency > pre by more than 10% = investigate before shipping.

## Corpus size

The FLEURS fixtures used by the benchmark are **100 clips per language** (Swedish and English), each a distinct FLEURS test sentence chosen to maximise linguistic variety (one speaker per sentence, so 100 unique utterances rather than 100 re-recordings of the same ~33 lines). The audio itself is not committed to git (only the text manifests are); build it locally with:

```bash
python tests/benchmark/fetch_fleurs_100.py
```

This reads the FLEURS tars already cached by HuggingFace (`~/.cache/huggingface/hub/datasets--google--fleurs/...`) and writes both the audio and the manifests. If the cache is missing, authenticate with `huggingface-cli login` first and pull the dataset. 100 clips gives each adapter-vs-adapter comparison a useful signal-to-noise ratio without pushing per-run benchmark time over 10 minutes on CPU.

## Interpreting results — example

On our 2026-04-15 FLEURS Swedish run (20-clip subset):

```
Adapter                              WER ↓   PNR ↑   Lang ↑   Latency ↓
parakeet+fuzzy (current production)  14.4%   n/a     100%      1080 ms
kb-whisper-small+ip+fuzzy             7.5%   n/a     100%      4285 ms
whisper-large-v3+ip+fuzzy             6.1%   n/a     100%     19111 ms
```

Reading this:
- **Lower WER is better** — KB-Whisper almost halved our WER on independent Swedish data
- **Latency 4x higher for KB-Whisper** — trades 3 sec of latency per dictation for better accuracy
- **Whisper-large-v3 is best quality** but 18x slower — only viable for batch/file transcription, not live
- **PNR is n/a** because FLEURS sentences don't have many proper nouns in the reference

## What runs in CI vs what doesn't

GitHub Actions (`.github/workflows/tests.yml`) runs only the **unit tests** in `tests/benchmark/unit_tests/` — pure-logic tests, no audio, no model downloads, finishes in ~1 minute.

The full ASR benchmarks described in this document are **not** run in CI — they need the audio fixtures (67 MB of FLEURS WAVs, gitignored) and download several GB of model weights from HuggingFace. Run them manually after fetching the fixtures with `fetch_fleurs_100.py`.

Rule of thumb: CI catches regressions in the testbed itself and in the code it depends on (metrics, formatting, fuzzy matching, Outlook send monitor). The benchmarks catch regressions in ASR quality.

## See also

- `tests/benchmark/README.md` — testbed architecture (adapters, metrics, manifests)

- `issue #41` — the overfitting concern that motivated independent-corpus testing
- `cache/experiments/*/samples.md` — qualitative results with full transcriptions for key runs
