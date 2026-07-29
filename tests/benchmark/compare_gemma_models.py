"""Compare Gemma E2B vs E4B on real corpus dictations.

Loads both models sequentially, runs Smart Cleanup on the same
parakeet_raw texts from the corpus, and compares outputs.

The E2B outputs are already in the sidecars (pipeline_final from before
the upgrade). E4B outputs are computed fresh by this script.

Usage: python tests/benchmark/compare_gemma_models.py
"""

import json
import os
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "src"))

CORPUS = Path(os.path.expanduser("~/wiska-corpus"))

E2B_REPO = "ggml-org/gemma-4-E2B-it-GGUF"
E2B_FILE = "gemma-4-E2B-it-Q8_0.gguf"
E4B_REPO = "ggml-org/gemma-4-E4B-it-GGUF"
E4B_FILE = "gemma-4-E4B-it-Q8_0.gguf"

CLEANUP_PROMPT = (
    "You are a dictation cleanup assistant. Remove filler words "
    "(um, uh, like, you know, I mean) and fix minor grammar issues. "
    "Do NOT change the meaning, rephrase sentences, or translate. "
    "Output ONLY the cleaned text, nothing else."
)


def load_corpus_samples(min_chars=80, max_samples=20):
    """Load the longest dictations from the corpus."""
    entries = []
    audio_dir = CORPUS / "audio"
    if not audio_dir.exists():
        print(f"ERROR: corpus not found at {CORPUS}")
        return []
    for json_path in sorted(audio_dir.rglob("*.json")):
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            po = data.get("pipeline_outputs", {})
            raw = po.get("parakeet_raw", "")
            final = po.get("pipeline_final", "")
            lang = data.get("languages", {}).get("dictation_expected", "en")
            if raw and len(raw) >= min_chars:
                entries.append({
                    "file": json_path.name,
                    "raw": raw,
                    "e2b_output": final,  # what E2B produced (already in sidecar)
                    "lang": lang,
                    "chars": len(raw),
                })
        except Exception:
            pass
    entries.sort(key=lambda e: -e["chars"])
    return entries[:max_samples]


def run_model(repo_id, filename, samples, label):
    """Load a Gemma model and run cleanup on all samples."""
    from llama_cpp import Llama
    print(f"\n{'='*60}")
    print(f"Loading {label} ({filename})...")
    t0 = time.time()
    llm = Llama.from_pretrained(
        repo_id=repo_id,
        filename=filename,
        n_ctx=4096,
        n_threads=4,
        verbose=False,
    )
    load_time = time.time() - t0
    print(f"Loaded in {load_time:.1f}s")

    results = []
    for i, sample in enumerate(samples):
        lang_name = "Swedish" if sample["lang"] == "sv" else "English"
        prompt = (
            f"{CLEANUP_PROMPT}\n\nIMPORTANT: This text is in {lang_name}. "
            f"Your output MUST be in {lang_name}."
        )
        text = sample["raw"]
        estimated_tokens = max(len(text) // 3, len(text.split()) * 2)
        max_tokens = min(max(estimated_tokens + 64, 256), 2048)

        t0 = time.time()
        try:
            response = llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": text},
                ],
                max_tokens=max_tokens,
                temperature=0.1,
            )
            output = response["choices"][0]["message"]["content"].strip()
        except Exception as e:
            output = f"[ERROR: {e}]"
        elapsed = time.time() - t0

        results.append({
            "file": sample["file"],
            "output": output,
            "time_s": round(elapsed, 2),
            "truncated": len(output) < len(text) * 0.85,
        })
        status = "TRUNC" if results[-1]["truncated"] else "ok"
        print(f"  [{i+1}/{len(samples)}] {sample['file']} "
              f"({sample['chars']} chars) -> {len(output)} chars "
              f"[{elapsed:.1f}s] {status}")

    # Cleanup model from memory
    del llm
    return results


def compare_outputs(samples, e2b_results, e4b_results):
    """Print side-by-side comparison."""
    print(f"\n{'='*60}")
    print("COMPARISON REPORT: Gemma E2B (2.7B) vs E4B (4B)")
    print(f"{'='*60}\n")

    e2b_better = 0
    e4b_better = 0
    same = 0
    e2b_truncated = 0
    e4b_truncated = 0

    for sample, e2b, e4b in zip(samples, e2b_results, e4b_results):
        raw = sample["raw"]
        e2b_out = e2b["output"]
        e4b_out = e4b["output"]
        e2b_sidecar = sample["e2b_output"]  # what was actually pasted

        if e2b["truncated"]:
            e2b_truncated += 1
        if e4b["truncated"]:
            e4b_truncated += 1

        # Compare: which is closer to raw (preserving words) while removing fillers?
        raw_words = set(raw.lower().split())
        e2b_words = set(e2b_out.lower().split())
        e4b_words = set(e4b_out.lower().split())

        # Words wrongly added (hallucinated)
        e2b_hallucinated = e2b_words - raw_words
        e4b_hallucinated = e4b_words - raw_words

        # Words wrongly removed (not fillers)
        fillers = {"um", "uh", "like", "you", "know", "i", "mean", "um,", "uh,",
                   "like,", ",", ".", "!", "?"}
        e2b_lost = (raw_words - e2b_words) - fillers
        e4b_lost = (raw_words - e4b_words) - fillers

        e2b_score = len(e2b_hallucinated) + len(e2b_lost)
        e4b_score = len(e4b_hallucinated) + len(e4b_lost)

        if e2b_score < e4b_score:
            e2b_better += 1
            winner = "E2B"
        elif e4b_score < e2b_score:
            e4b_better += 1
            winner = "E4B"
        else:
            same += 1
            winner = "TIE"

        if e2b_out != e4b_out:
            print(f"--- {sample['file']} ({sample['chars']} chars, {sample['lang']}) [{winner}] ---")
            print(f"  RAW:  {raw[:120]}...")
            if e2b_out != raw:
                print(f"  E2B:  {e2b_out[:120]}...")
                print(f"        hallucinated={list(e2b_hallucinated)[:5]}, lost={list(e2b_lost)[:5]}")
            else:
                print(f"  E2B:  (identical to raw)")
            if e4b_out != raw:
                print(f"  E4B:  {e4b_out[:120]}...")
                print(f"        hallucinated={list(e4b_hallucinated)[:5]}, lost={list(e4b_lost)[:5]}")
            else:
                print(f"  E4B:  (identical to raw)")
            print()

    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    print(f"Total samples:   {len(samples)}")
    print(f"E2B better:      {e2b_better}")
    print(f"E4B better:      {e4b_better}")
    print(f"Tied:            {same}")
    print(f"E2B truncated:   {e2b_truncated}")
    print(f"E4B truncated:   {e4b_truncated}")
    print(f"E2B avg time:    {sum(r['time_s'] for r in e2b_results)/len(e2b_results):.2f}s")
    print(f"E4B avg time:    {sum(r['time_s'] for r in e4b_results)/len(e4b_results):.2f}s")

    if e4b_better > e2b_better:
        print(f"\nVERDICT: E4B wins ({e4b_better} vs {e2b_better}). Upgrade justified.")
    elif e2b_better > e4b_better:
        print(f"\nVERDICT: E2B wins ({e2b_better} vs {e4b_better}). Upgrade not needed.")
    else:
        print(f"\nVERDICT: Tie. Check qualitative differences above.")


def main():
    print("Loading corpus samples...")
    samples = load_corpus_samples(min_chars=80, max_samples=20)
    if not samples:
        return 1
    print(f"Found {len(samples)} samples ({samples[0]['chars']}-{samples[-1]['chars']} chars)")

    # Run E2B
    e2b_results = run_model(E2B_REPO, E2B_FILE, samples, "Gemma E2B (2.7B)")

    # Run E4B
    e4b_results = run_model(E4B_REPO, E4B_FILE, samples, "Gemma E4B (4B)")

    # Compare
    compare_outputs(samples, e2b_results, e4b_results)

    # Save raw results
    out_dir = _REPO / "tests" / "benchmark" / "cache" / "gemma-comparison"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "samples": [s["file"] for s in samples],
        "e2b": e2b_results,
        "e4b": e4b_results,
    }
    out_path = out_dir / "e2b-vs-e4b.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRaw results saved to {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
