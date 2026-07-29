"""Markdown report generator — aggregates results.jsonl into tables."""

import json
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def _mean(vals):
    vals = [v for v in vals if v is not None]
    return statistics.mean(vals) if vals else None


def _fmt_pct(x):
    return f"{x*100:.1f}%" if x is not None else "n/a"


def _fmt_ms(x):
    return f"{x*1000:.0f}ms" if x is not None else "n/a"


def generate_report(results_path: str, output_path: str | None = None) -> str:
    """Read results.jsonl, write markdown report, return report text.

    Produces:
      - Per-adapter aggregate (across all clips)
      - Per-adapter × per-language breakdown
      - Per-adapter × per-tag breakdown
      - Per-clip detail (if run was small enough)
    """
    results = []
    with open(results_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                results.append(json.loads(line))

    if not results:
        raise ValueError(f"no results in {results_path}")

    adapters = sorted({r["adapter"] for r in results})
    langs = sorted({r["lang"] for r in results})
    tags = sorted({t for r in results for t in r["tags"]})

    lines = []
    lines.append(f"# Benchmark report — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("")
    lines.append(f"- Adapters: {len(adapters)} ({', '.join(adapters)})")
    lines.append(f"- Languages: {len(langs)} ({', '.join(langs)})")
    lines.append(f"- Clips per adapter: {len(results) // len(adapters)}")
    lines.append(f"- Source: `{results_path}`")
    lines.append("")

    # --- Aggregate table ---
    lines.append("## Aggregate (all clips)")
    lines.append("")
    lines.append("| Adapter | WER | PNR | Lang fidelity | Mean latency | Mean RTF |")
    lines.append("|---|---|---|---|---|---|")
    for adapter in adapters:
        rows = [r for r in results if r["adapter"] == adapter]
        wer = _mean([r["wer"] for r in rows])
        pnr = _mean([r["pnr"] for r in rows])
        lf = _mean([r["lang_fidelity"] for r in rows])
        lat = _mean([r["latency_s"] for r in rows])
        rtf = _mean([r["rtf"] for r in rows])
        lines.append(
            f"| `{adapter}` | {_fmt_pct(wer)} | {_fmt_pct(pnr)} | "
            f"{_fmt_pct(lf)} | {_fmt_ms(lat)} | {rtf:.2f} |"
        )
    lines.append("")

    # --- Per-language breakdown ---
    if len(langs) > 1:
        lines.append("## Per-language")
        lines.append("")
        for lang in langs:
            lines.append(f"### {lang}")
            lines.append("")
            lines.append("| Adapter | WER | PNR | Lang fidelity | Clips |")
            lines.append("|---|---|---|---|---|")
            for adapter in adapters:
                rows = [r for r in results if r["adapter"] == adapter and r["lang"] == lang]
                if not rows:
                    continue
                wer = _mean([r["wer"] for r in rows])
                pnr = _mean([r["pnr"] for r in rows])
                lf = _mean([r["lang_fidelity"] for r in rows])
                lines.append(
                    f"| `{adapter}` | {_fmt_pct(wer)} | {_fmt_pct(pnr)} | "
                    f"{_fmt_pct(lf)} | {len(rows)} |"
                )
            lines.append("")

    # --- Per-tag breakdown (catches overfitting to one category) ---
    if tags:
        lines.append("## Per-tag")
        lines.append("")
        for tag in tags:
            lines.append(f"### `{tag}`")
            lines.append("")
            lines.append("| Adapter | WER | PNR | Clips |")
            lines.append("|---|---|---|---|")
            for adapter in adapters:
                rows = [r for r in results if r["adapter"] == adapter and tag in r["tags"]]
                if not rows:
                    continue
                wer = _mean([r["wer"] for r in rows])
                pnr = _mean([r["pnr"] for r in rows])
                lines.append(f"| `{adapter}` | {_fmt_pct(wer)} | {_fmt_pct(pnr)} | {len(rows)} |")
            lines.append("")

    # --- Per-clip detail (if small enough) ---
    if len(results) <= 50:
        lines.append("## Per-clip detail")
        lines.append("")
        for adapter in adapters:
            lines.append(f"### `{adapter}`")
            lines.append("")
            lines.append("| Clip | Lang | WER | PNR | Reference | Hypothesis | Missed |")
            lines.append("|---|---|---|---|---|---|---|")
            rows = [r for r in results if r["adapter"] == adapter]
            for r in rows:
                ref = r["reference"][:50].replace("|", "\\|")
                hyp = r["hypothesis"][:50].replace("|", "\\|")
                missed = ", ".join(r["missed_nouns"][:3]).replace("|", "\\|")
                lines.append(
                    f"| {r['clip_id']} | {r['lang']} | "
                    f"{_fmt_pct(r['wer'])} | {_fmt_pct(r['pnr'])} | "
                    f"{ref} | {hyp} | {missed} |"
                )
            lines.append("")

    report = "\n".join(lines)

    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text(report, encoding="utf-8")

    return report
