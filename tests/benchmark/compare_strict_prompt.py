"""Compare E2B vs E4B with the NEW strict cleanup prompt.

Tests whether the stricter prompt ("do NOT replace words") fixes E2B's
word-substitution issue, or if it's purely a model-size problem.

Usage: python tests/benchmark/compare_strict_prompt.py
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

CORPUS = Path(os.path.expanduser("~/wiska-corpus"))

STRICT_PROMPT = (
    "You are a speech-to-text post-processor. The user gives you a "
    "raw transcription. Output ONLY the cleaned text — nothing else.\n\n"
    "Rules (follow strictly):\n"
    "1. Remove filler words: um, uh, like, you know, I mean\n"
    "2. Fix punctuation and capitalization\n"
    "3. Remove repeated/stuttered words (e.g. 'the the' -> 'the')\n"
    "4. Do NOT replace words with different words\n"
    "5. Do NOT rephrase or restructure sentences\n"
    "6. Do NOT add words that were not in the input\n"
    "7. Do NOT respond conversationally\n"
    "8. Keep contractions as-is (I'm, don't, we'll — do NOT expand)\n"
    "9. If the text is already clean, return it exactly unchanged\n\n"
    "The output must use the SAME words as the input, minus fillers."
)

MODELS = [
    ("E2B Q8", "ggml-org/gemma-4-E2B-it-GGUF", "gemma-4-E2B-it-Q8_0.gguf"),
    ("E4B Q4", "ggml-org/gemma-4-E4B-it-GGUF", "gemma-4-E4B-it-Q4_K_M.gguf"),
]

FILLERS = {"um", "uh", "um,", "uh,", "like", "like,", "you", "know",
           "know,", "i", "mean", "mean,", ",", ".", "!", "?"}


def load_samples(min_chars=80, max_samples=15):
    entries = []
    for p in sorted((CORPUS / "audio").rglob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            raw = d.get("pipeline_outputs", {}).get("parakeet_raw", "")
            if raw and len(raw) >= min_chars:
                lang = d.get("languages", {}).get("dictation_expected", "en")
                entries.append({"raw": raw, "file": p.name, "lang": lang, "chars": len(raw)})
        except Exception:
            pass
    entries.sort(key=lambda e: -len(e["raw"]))
    return entries[:max_samples]


def run_model(label, repo, filename, samples):
    from llama_cpp import Llama
    print(f"\n{'='*60}")
    print(f"  {label} + STRICT PROMPT")
    print(f"{'='*60}")
    t0 = time.time()
    llm = Llama.from_pretrained(
        repo_id=repo, filename=filename,
        n_ctx=4096, n_threads=4, verbose=False,
    )
    print(f"  Loaded in {time.time()-t0:.1f}s")

    results = []
    for i, s in enumerate(samples):
        text = s["raw"]
        lang_name = "Swedish" if s["lang"] == "sv" else "English"
        prompt = STRICT_PROMPT + f"\n\nIMPORTANT: This text is in {lang_name}. Output MUST be in {lang_name}."

        estimated_tokens = max(len(text) // 3, len(text.split()) * 2)
        max_tokens = min(max(estimated_tokens + 64, 256), 2048)

        t0 = time.time()
        try:
            r = llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": text},
                ],
                max_tokens=max_tokens, temperature=0.1,
            )
            out = r["choices"][0]["message"]["content"].strip()
        except Exception as e:
            out = f"[ERROR: {e}]"
        elapsed = time.time() - t0

        raw_words = set(text.lower().split())
        out_words = set(out.lower().split())
        hallucinated = out_words - raw_words - FILLERS
        contraction_expanded = any(
            w in out.lower() for w in ["i am", "do not", "we will", "i will", "it is", "we are"]
            if w.replace(" ", "'") not in out.lower()  # only count if the contraction was expanded
        )

        results.append({
            "file": s["file"],
            "chars": len(text),
            "output": out,
            "time_s": round(elapsed, 2),
            "hallucinated": sorted(hallucinated)[:5],
            "n_hallucinated": len(hallucinated),
            "contraction_expanded": contraction_expanded,
            "truncated": len(out) < len(text) * 0.85,
        })

        status = []
        if results[-1]["n_hallucinated"] > 0:
            status.append("SWAP")
        if results[-1]["contraction_expanded"]:
            status.append("EXPAND")
        if results[-1]["truncated"]:
            status.append("TRUNC")
        tag = ",".join(status) if status else "CLEAN"

        print(f"  [{i+1:2d}] {s['file']} ({len(text):3d}ch {elapsed:.1f}s) [{tag}]", end="")
        if results[-1]["n_hallucinated"] > 0:
            print(f"  swaps={results[-1]['hallucinated']}", end="")
        print()

    del llm
    return results


def main():
    samples = load_samples()
    if not samples:
        print("No samples found")
        return 1
    print(f"Loaded {len(samples)} samples ({samples[0]['chars']}-{samples[-1]['chars']} chars)")

    all_results = {}
    for label, repo, filename in MODELS:
        all_results[label] = run_model(label, repo, filename, samples)

    # Summary
    print(f"\n{'='*60}")
    print("  SUMMARY — STRICT PROMPT")
    print(f"{'='*60}\n")

    print(f"{'Model':<12} {'Clean':>5} {'Swaps':>5} {'Expand':>6} {'Trunc':>5} {'Avg time':>8}")
    print("-" * 50)
    for label in all_results:
        r = all_results[label]
        clean = sum(1 for x in r if x["n_hallucinated"] == 0 and not x["contraction_expanded"] and not x["truncated"])
        swaps = sum(1 for x in r if x["n_hallucinated"] > 0)
        expand = sum(1 for x in r if x["contraction_expanded"])
        trunc = sum(1 for x in r if x["truncated"])
        avg_t = sum(x["time_s"] for x in r) / len(r)
        print(f"{label:<12} {clean:>5} {swaps:>5} {expand:>6} {trunc:>5} {avg_t:>7.1f}s")

    print()
    e2b = all_results.get("E2B Q8", [])
    e4b = all_results.get("E4B Q4", [])
    e2b_swaps = sum(1 for x in e2b if x["n_hallucinated"] > 0)
    e4b_swaps = sum(1 for x in e4b if x["n_hallucinated"] > 0)
    if e2b_swaps == 0:
        print("VERDICT: Strict prompt FIXED E2B word swaps! E2B is usable on laptop.")
    elif e4b_swaps < e2b_swaps:
        print(f"VERDICT: E4B still better ({e4b_swaps} vs {e2b_swaps} swaps). Strict prompt helped but didn't fully fix E2B.")
    else:
        print(f"VERDICT: Both models similar ({e2b_swaps} vs {e4b_swaps} swaps).")

    return 0


if __name__ == "__main__":
    sys.exit(main())
