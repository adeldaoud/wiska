"""Empirical cleanup-speed test for issue #74 — runs the same A/B on any host.

Two complementary measurements:

(1) OBSERVATIONAL — scan the corpus sidecars for THIS hostname, report
    cleanup latency by date. Descriptive history of the host. On a host
    where the Fix A patch was deployed mid-dataset, the patch shows as a
    step-down in median latency.

(2) CONTROLLED A/B — replay recent parakeet_raw texts through the live
    `_ClaudeCliSession` twice each: once with the new (no-vocab) prompt,
    once with a synthetic 4.5 KB vocabulary appended (the old prompt).
    Same persistent session, randomised order per sample, paired-sample
    delta. Isolates prompt-bloat from dictation content. The CONTROLLED
    A/B numbers are what you should compare across machines — they don't
    depend on whether the live app's patch is applied.

------------------------------------------------------------------------
HOW TO RUN (any machine)
------------------------------------------------------------------------

Prereqs:
  - LocalWisper repo cloned (this script lives in tests/benchmark/)
  - `claude` CLI installed and logged in (npm i -g @anthropic-ai/claude-code,
    then `claude` once and authorise)
  - At least a few past dictations in the Dropbox-synced corpus for
    THIS hostname (so the A/B has parakeet_raw texts to replay)

Run:

  cd <LocalWisper repo root>
  python tests/benchmark/issue_74_speed_test.py

Takes ~5 minutes (10 samples × 2 prompts × ~2-5s each + 1 warm-up).

------------------------------------------------------------------------
HOW TO COMPARE TWO MACHINES
------------------------------------------------------------------------

Run this script on each machine. Compare the four numbers it prints at
the end of the A/B section:

  bootstrap          — one-time CLI/auth/Node startup cost
  median no-vocab    — steady-state cleanup latency with the Fix A prompt
  median with-vocab  — steady-state cleanup latency with the old prompt
  median speedup     — with_vocab / no_vocab

The "median no-vocab" is the number that matters for the user-perceived
speed of dictation today. Differences across machines on this number
isolate hardware/network/CLI overhead from prompt-bloat.

Per-run results are saved to tests/benchmark/issue_74_results.json so
you can keep both machines' outputs side-by-side.
"""

from __future__ import annotations

import json
import os
import random
import statistics
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

def _resolve_corpus_root() -> Path:
    """Return the corpus root by reading config.yaml (text scan — yaml dep optional)."""
    import re
    cfg = SRC / "config.yaml"
    if cfg.exists():
        try:
            text = cfg.read_text(encoding="utf-8")
            m = re.search(r"^\s*path:\s*(\S+)\s*$", text, flags=re.MULTILINE)
            if m:
                return Path(os.path.expanduser(m.group(1).strip().strip("'\"")))
        except Exception:
            pass
    # Fallbacks: prefer D: drive on this user's machines
    for cand in [r"~/wiska-corpus",
                 os.path.expanduser("~/wiska-corpus")]:
        if Path(cand).exists():
            return Path(cand)
    return Path(os.path.expanduser("~/wiska-corpus"))

CORPUS = _resolve_corpus_root()
HOSTNAME = os.environ.get("COMPUTERNAME") or os.uname().nodename  # type: ignore[attr-defined]
HOST_DIR = CORPUS / "audio" / HOSTNAME

# Patch deployment cutoff — dictations at-or-after this timestamp ran the
# vocab-disabled prompt. Adjust if the patch lands at a different time.
PATCH_CUTOFF_ISO = "2026-04-28T07:00:00+00:00"

# A 4.5 KB synthetic vocabulary that matches the prompt-bloat described in
# issue #74. Built from realistic proper-noun shapes so token counts on the
# Haiku tokenizer are representative.
_FIRST = ("Alven Birka Cindra Dovel Elna Frevi Goran Hilve Iska Jorun Kelve "
          "Lova Malven Norra Orvid Pella Quinne Runa Silve Tova Ulven Vilja Ylve "
          "Zindra Aksel Bente Carin Dagny Eivar Finna Grels Hedda Ilmar Jessa Kuno "
          "Livra Merten Nella Oskar Prya Rikke Sanna Toril Ulla Viveka Wendel Yrsa "
          "Zella Arvid").split()
_LAST = ("Alderholm Bjorkdal Cedarvik Daggsten Ekervall Fjordlund Granmark Hedsjo "
         "Isenvik Jarlby Kallgren Linderyd Myrstrom Nordell Osterhed Prytzdal "
         "Qvistmark Renvik Sjoheden Tallback Ulvmark Vinterdal Warglund Yttervik "
         "Zetterdal Asplund Brannvik Cederhall Djurmark Ekliden Frostvik Gullstrand "
         "Haverdal Ivarlund Juneborg Kvarnhed Ljusmark Mossvik Norrby Orndal "
         "Poppelvik Ravnmark Solryd Tjernvall Uddmark Vassdal Westerhed Yngervik "
         "Zornlund Angervik Bjornhed").split()

def _make_vocab(n: int = 280) -> str:
    rng = random.Random(0)
    names = [f"{rng.choice(_FIRST)} {rng.choice(_LAST)}" for _ in range(n)]
    return ", ".join(names)

VOCAB_280 = _make_vocab(280)  # ~4.5 KB, matches the desktop's onboarded contacts


# ----------------------------------------------------------------------
# Stage 1 — observational sidecar scan
# ----------------------------------------------------------------------

def scan_sidecars():
    """Collect (timestamp, chars, t_cleanup_ms, num_proper_nouns) per dictation."""
    rows = []
    if not HOST_DIR.exists():
        print(f"[scan] no host dir: {HOST_DIR}")
        return rows
    for p in sorted(HOST_DIR.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        ts = d.get("timestamp", "")
        cleanup = (d.get("smart_cleanup") or {})
        if not cleanup.get("enabled"):
            continue
        if cleanup.get("outcome") not in ("accepted", "rejected_length_explosion",
                                          "rejected_language_flip",
                                          "rejected_lost_proper_noun"):
            # outcome may be empty when skip-cleanup heuristic fired
            continue
        timing = d.get("timing_ms") or {}
        t_cleanup = timing.get("cleanup")
        if t_cleanup is None or t_cleanup <= 0:
            continue
        raw = (d.get("pipeline_outputs") or {}).get("parakeet_raw", "")
        rows.append({
            "timestamp": ts,
            "date": ts[:10],
            "chars": len(raw),
            "t_cleanup_ms": float(t_cleanup),
            "num_proper_nouns": (d.get("context") or {}).get("num_proper_nouns", 0),
            "session": (d.get("session") or {}).get("session_id", ""),
            "after_patch": ts >= PATCH_CUTOFF_ISO,
        })
    return rows


def summarise_by_window(rows):
    before = [r for r in rows if not r["after_patch"]]
    after = [r for r in rows if r["after_patch"]]
    return {
        "before_patch": _stats(before),
        "after_patch": _stats(after),
    }


def _stats(rows):
    if not rows:
        return {"n": 0}
    times = [r["t_cleanup_ms"] for r in rows]
    times_sorted = sorted(times)
    n = len(times)
    return {
        "n": n,
        "median_ms": round(statistics.median(times), 1),
        "mean_ms": round(statistics.mean(times), 1),
        "p90_ms": round(times_sorted[max(0, int(n * 0.9) - 1)], 1),
        "p95_ms": round(times_sorted[max(0, int(n * 0.95) - 1)], 1),
        "max_ms": round(max(times), 1),
        "min_ms": round(min(times), 1),
        "median_chars": int(statistics.median(r["chars"] for r in rows)),
    }


def summarise_by_date(rows):
    by_date = {}
    for r in rows:
        by_date.setdefault(r["date"], []).append(r["t_cleanup_ms"])
    out = []
    for d in sorted(by_date):
        ts = sorted(by_date[d])
        n = len(ts)
        out.append({
            "date": d,
            "n": n,
            "median_ms": round(statistics.median(ts), 1),
            "p95_ms": round(ts[max(0, int(n * 0.95) - 1)], 1),
        })
    return out


# ----------------------------------------------------------------------
# Stage 2 — controlled A/B replay
# ----------------------------------------------------------------------

CLEANUP_PROMPT_BASE = (
    "You are a speech-to-text post-processor. The user gives you a "
    "raw transcription. Output ONLY the cleaned text - nothing else.\n\n"
    "Rules (follow strictly):\n"
    "1. Remove filler words: um, uh, like, you know, I mean\n"
    "2. Fix punctuation and capitalization\n"
    "3. Remove repeated/stuttered words (e.g. 'the the' -> 'the')\n"
    "4. Do NOT replace words with different words\n"
    "5. Do NOT rephrase or restructure sentences\n"
    "6. Do NOT add words that were not in the input\n"
    "7. Do NOT respond conversationally\n"
    "8. Keep contractions as-is (I'm, don't, we'll - do NOT expand)\n"
    "9. If the text is already clean, return it exactly unchanged\n\n"
    "The output must use the SAME words as the input, minus fillers."
)
LANG_LOCK = "\n\nIMPORTANT: This text is in English. Your output MUST be in English."
VOCAB_TAIL = (
    f"\nCorrect spellings from context: {VOCAB_280}. "
    f"Fix any misspellings of these names/terms."
)


def pick_replay_samples(rows, n=10, min_chars=40):
    """Pick n recent sidecars whose parakeet_raw is meaty enough to feel cleanup."""
    candidates = []
    for r in rows[::-1]:  # most recent first
        if r["chars"] >= min_chars:
            candidates.append(r)
        if len(candidates) >= n * 3:
            break
    rng = random.Random(0)
    rng.shuffle(candidates)
    return candidates[:n]


def load_parakeet_raw(timestamp: str) -> str:
    fname = timestamp.replace(":", "-").replace("+00-00", "")[:19] + ".json"
    # timestamps in sidecars look like 2026-04-28T07:29:41.681715+00:00
    # filenames look like 2026-04-28T07-29-41.json
    path = HOST_DIR / fname
    if not path.exists():
        # try fuzzy match by minute
        prefix = timestamp[:16].replace(":", "-")
        for p in HOST_DIR.glob(f"{prefix}*.json"):
            path = p
            break
    if not path.exists():
        return ""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return (d.get("pipeline_outputs") or {}).get("parakeet_raw", "") or ""
    except Exception:
        return ""


def run_ab_replay(samples):
    """Run each sample through the persistent claude_cli session twice.

    Order is randomised per sample so warming/caching doesn't bias one prompt.
    Returns per-sample {chars, t_no_vocab_ms, t_with_vocab_ms}.
    """
    from postprocessing.ai_processor import _ClaudeCliSession

    print(f"\n[ab] spawning persistent claude_cli session (model=haiku)...", flush=True)
    session = _ClaudeCliSession.get(model="haiku")

    # Warm-up: one throwaway call to pay the bootstrap cost outside measurement
    print("[ab] warm-up call (eats bootstrap)...", flush=True)
    t0 = time.perf_counter()
    _ = session.send("Hello.", timeout=60.0)
    bootstrap_ms = (time.perf_counter() - t0) * 1000
    print(f"[ab] warm-up: {bootstrap_ms:.0f} ms", flush=True)

    results = []
    for i, s in enumerate(samples):
        text = load_parakeet_raw(s["timestamp"])
        if not text:
            print(f"[ab] {i}: could not load raw for {s['timestamp']}, skip")
            continue

        no_vocab_prompt = CLEANUP_PROMPT_BASE + LANG_LOCK
        with_vocab_prompt = CLEANUP_PROMPT_BASE + LANG_LOCK + VOCAB_TAIL

        # Randomise order so any session-state effect averages out
        order = ["no_vocab", "with_vocab"]
        random.Random(i).shuffle(order)

        timings = {}
        for kind in order:
            prompt = no_vocab_prompt if kind == "no_vocab" else with_vocab_prompt
            full = f"{prompt}\n\nText to clean:\n{text}"
            t0 = time.perf_counter()
            out = session.send(full, timeout=60.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            timings[kind] = elapsed_ms
            print(f"[ab] {i:2d} chars={len(text):3d} {kind:>9}: "
                  f"{elapsed_ms:6.0f} ms  out={(out or '')[:50]!r}", flush=True)

        results.append({
            "i": i,
            "chars": len(text),
            "t_no_vocab_ms": round(timings["no_vocab"], 1),
            "t_with_vocab_ms": round(timings["with_vocab"], 1),
            "delta_ms": round(timings["with_vocab"] - timings["no_vocab"], 1),
            "speedup_x": round(timings["with_vocab"] / max(timings["no_vocab"], 1.0), 2),
            "order": order,
            "timestamp": s["timestamp"],
        })

    return {
        "bootstrap_ms": round(bootstrap_ms, 1),
        "samples": results,
        "no_vocab_median_ms": _med(results, "t_no_vocab_ms"),
        "with_vocab_median_ms": _med(results, "t_with_vocab_ms"),
        "median_speedup_x": round(
            _med(results, "t_with_vocab_ms") / max(_med(results, "t_no_vocab_ms"), 1.0),
            2,
        ),
    }


def _med(rows, key):
    vals = [r[key] for r in rows]
    return round(statistics.median(vals), 1) if vals else 0.0


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------

def main():
    print(f"Host:    {HOSTNAME}")
    print(f"Corpus:  {HOST_DIR}")
    print(f"Patch cutoff: {PATCH_CUTOFF_ISO}")

    rows = scan_sidecars()
    print(f"Sidecars with cleanup timing: {len(rows)}")

    by_window = summarise_by_window(rows)
    by_date = summarise_by_date(rows)

    print("\n=== OBSERVATIONAL — by patch window ===")
    for k, v in by_window.items():
        print(f"  {k}: {v}")

    print("\n=== OBSERVATIONAL — by date ===")
    print(f"  {'date':<12} {'n':>4} {'median_ms':>10} {'p95_ms':>10}")
    for r in by_date:
        print(f"  {r['date']:<12} {r['n']:>4} {r['median_ms']:>10.0f} {r['p95_ms']:>10.0f}")

    samples = pick_replay_samples(rows, n=10, min_chars=40)
    print(f"\n=== A/B REPLAY — {len(samples)} samples ===")
    if not samples:
        print("  (no eligible samples)")
        ab = None
    else:
        ab = run_ab_replay(samples)
        print(f"\n  bootstrap: {ab['bootstrap_ms']:.0f} ms")
        print(f"  median no-vocab:   {ab['no_vocab_median_ms']:.0f} ms")
        print(f"  median with-vocab: {ab['with_vocab_median_ms']:.0f} ms")
        print(f"  median speedup:    {ab['median_speedup_x']}x")

    out = {
        "host": HOSTNAME,
        "patch_cutoff": PATCH_CUTOFF_ISO,
        "n_sidecars": len(rows),
        "by_window": by_window,
        "by_date": by_date,
        "ab_replay": ab,
        "vocab_chars": len(VOCAB_280),
    }
    out_path = Path(__file__).parent / "issue_74_results.json"
    out_path.write_text(json.dumps(out, indent=2))
    print(f"\nWrote {out_path}")


if __name__ == "__main__":
    main()
