# Cleanup Benchmark

Standalone benchmark for LocalWisper text cleanup providers. These scripts do not import app modules, so they avoid Qt and the live recording pipeline.

## Prepare Samples

```powershell
python scripts\bench_cleanup\prepare_samples.py `
  --corpus %USERPROFILE%\wiska-corpus `
  --per-bucket 8
```

The preparer reads sidecars under `audio/<hostname>/*.json` and uses `pipeline_outputs.parakeet_raw` as the raw cleanup input. It writes `scripts/bench_cleanup/samples.json`, stratified as `en/sv x short/medium/long`.

If `samples.json` is missing, `bench.py` uses 12 built-in realistic samples.

## Desktop GPU Run

Place a GGUF cleanup model here:

```text
models/cleanup/gemma-4-E4B-it-Q4_K_M.gguf
```

Or pass it explicitly:

```powershell
python scripts\bench_cleanup\bench.py `
  --providers identity,local,ollama,claude-cli `
  --local-model-path C:\models\gemma-4-E4B-it-Q4_K_M.gguf `
  --n-gpu-layers 999 `
  --deadline-ms 1500
```

For Ollama GPU runs, start Ollama first and pin the model:

```powershell
ollama pull gemma3:1b
python scripts\bench_cleanup\bench.py --providers identity,ollama --ollama-model gemma3:1b
```

## Laptop CPU Run

Use fewer threads and no GPU layers:

```powershell
python scripts\bench_cleanup\bench.py `
  --providers identity,local `
  --local-model-path C:\models\gemma-4-E4B-it-Q4_K_M.gguf `
  --n-gpu-layers 0 `
  --n-threads 4 `
  --deadline-ms 2500
```

For a quick no-model smoke test:

```powershell
python scripts\bench_cleanup\bench.py --providers identity --limit 12
```

## Providers

- `identity`: no-op baseline.
- `local`: `llama_cpp` with a local GGUF. Skips if `llama_cpp` or the model file is missing.
- `ollama`: local Ollama HTTP API via `urllib`. Skips if the server/model is unavailable.
- `anthropic`: Anthropic SDK. Skips if the package or `ANTHROPIC_API_KEY` is missing.
- `claude-cli`: persistent Claude CLI stream-json session. Skips if `claude` is not on `PATH`.

Model loading is timed separately as `cold_start_s`. Warm latency excludes that loading time. The first measured call per language/length class is reported as `cold_first_call_ms`.

## Outputs

The benchmark writes:

```text
scripts/bench_cleanup/results-<hostname>.json
scripts/bench_cleanup/results-<hostname>.md
```

The JSON records pinned model metadata per provider: model name, version, API header, and provider-specific details. The Markdown includes a `DECISION` section template.

## Metrics

Per provider and class:

- warm median and p95 latency
- cold model load seconds
- first-call latency after loading
- percent within `--deadline-ms`
- word-swap rate versus input
- unchanged rate
- language preserved rate
- proper-noun swap count based on capitalized-token changes

## Tests Needing Updates After Patch

List only, not modified by this drop:

- `tests/benchmark/unit_tests/test_vocabulary_matcher.py`: add correction-log naming expectation `[before, after, confidence]`, case+plural guard, and non-proper replacement filtering.
- `tests/benchmark/unit_tests/test_contact_aware_extraction.py`: add `science -> Sciences` and leaked title-word replacement regressions.
- `tests/benchmark/unit_tests/test_trailing_space.py`: confirm stricter vocabulary filtering still preserves trailing-space behavior.
- `tests/test_pipeline.py`: update fuzzy expectations if lowercase contact names are intentionally no longer capitalized unless passed as proper-noun candidates.
