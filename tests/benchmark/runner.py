"""Benchmark runner — iterate manifest × adapters, compute metrics.

Writes results.jsonl (per-clip, per-adapter rows) suitable for downstream
aggregation by report.py.
"""

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .adapters.base import Adapter, Hypothesis
from .manifest import Clip
from .metrics import compute_wer, compute_pnr, compute_lang_fidelity

logger = logging.getLogger(__name__)


@dataclass
class Result:
    adapter: str
    clip_id: str
    lang: str
    tags: list[str]
    reference: str
    hypothesis: str
    wer: float
    pnr: float | None
    missed_nouns: list[str]
    lang_fidelity: int | None
    latency_s: float
    audio_duration_s: float
    rtf: float
    meta: dict = field(default_factory=dict)


def run_one(adapter: Adapter, clip: Clip) -> Result:
    """Run a single adapter on a single clip, compute all metrics."""
    try:
        hyp: Hypothesis = adapter.transcribe(
            audio_path=clip.audio,
            language_hint=clip.lang,
            context=clip.context or None,
            hotwords=clip.proper_nouns or None,
        )
        text = hyp.text
        latency_s = hyp.latency_s
        duration_s = hyp.audio_duration_s
        rtf = hyp.rtf
        meta = hyp.meta
    except Exception as e:
        logger.error("adapter %s failed on %s: %s", adapter.name, clip.clip_id, e)
        return Result(
            adapter=adapter.name,
            clip_id=clip.clip_id,
            lang=clip.lang,
            tags=clip.tags,
            reference=clip.reference,
            hypothesis=f"<ERROR: {e}>",
            wer=1.0,
            pnr=0.0 if clip.proper_nouns else None,
            missed_nouns=list(clip.proper_nouns),
            lang_fidelity=0,
            latency_s=0.0,
            audio_duration_s=0.0,
            rtf=0.0,
            meta={"error": str(e)},
        )

    wer = compute_wer(clip.reference, text)
    pnr, missed = compute_pnr(clip.reference, text, clip.proper_nouns)
    lang_fid = compute_lang_fidelity(text, clip.lang)

    return Result(
        adapter=adapter.name,
        clip_id=clip.clip_id,
        lang=clip.lang,
        tags=clip.tags,
        reference=clip.reference,
        hypothesis=text,
        wer=wer,
        pnr=pnr,
        missed_nouns=missed,
        lang_fidelity=lang_fid,
        latency_s=latency_s,
        audio_duration_s=duration_s,
        rtf=rtf,
        meta=meta,
    )


def run_all(
    adapters: list[Adapter],
    clips: list[Clip],
    output_path: str | None = None,
    smoke: bool = False,
) -> list[Result]:
    """Run each adapter on each clip. Returns all results.

    Loads each adapter once (heavy), then iterates clips (cheap-per-call).
    If smoke is True, limits to 3 clips per language for fast iteration.
    """
    if smoke:
        clips = _smoke_subset(clips)
        logger.info("SMOKE mode: %d clips selected", len(clips))

    results = []
    for adapter in adapters:
        print(f"\n=== {adapter.name} ===", flush=True)
        adapter.load()
        t_start = time.perf_counter()
        for i, clip in enumerate(clips, 1):
            print(f"  [{i}/{len(clips)}] {clip.clip_id} ({clip.lang})...", flush=True)
            r = run_one(adapter, clip)
            results.append(r)
            _print_row(r)
        total = time.perf_counter() - t_start
        print(f"  ({adapter.name}: {len(clips)} clips in {total:.1f}s)")

    if output_path:
        _write_jsonl(results, output_path)
        print(f"\nResults -> {output_path}")

    return results


def _smoke_subset(clips: list[Clip]) -> list[Clip]:
    """Return up to 3 clips per distinct language, for fast iteration."""
    by_lang: dict[str, list[Clip]] = {}
    for c in clips:
        by_lang.setdefault(c.lang, []).append(c)
    out = []
    for lang, cs in by_lang.items():
        out.extend(cs[:3])
    return out


def _print_row(r: Result):
    wer_s = f"WER={r.wer*100:5.1f}%"
    pnr_s = f"PNR={r.pnr*100:5.1f}%" if r.pnr is not None else "PNR= n/a"
    lf = {1: "OK", 0: "XX", None: "??"}[r.lang_fidelity]
    print(f"      {wer_s}  {pnr_s}  lang={lf}  {r.latency_s*1000:.0f}ms")
    if r.missed_nouns:
        safe = ", ".join(r.missed_nouns).encode("ascii", errors="replace").decode("ascii")
        print(f"      missed: {safe}")


def _write_jsonl(results: list[Result], path: str):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
