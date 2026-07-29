"""Command-line interface for the benchmark.

Usage:
    python -m tests.benchmark run [--manifest PATH] [--adapter NAME] [--smoke]
    python -m tests.benchmark report [--results PATH]

Examples:
    # Full run with default adapter (parakeet+fuzzy)
    python -m tests.benchmark run

    # Fast smoke test (3 clips per language)
    python -m tests.benchmark run --smoke

    # Specific adapter + language filter
    python -m tests.benchmark run --adapter parakeet-raw --lang sv

    # Regenerate report from existing results
    python -m tests.benchmark report --results tests/benchmark/cache/results.jsonl
"""

import argparse
import sys
import time
from pathlib import Path

from .adapters import get_adapter
from .manifest import load_manifest, validate_manifest
from .report import generate_report
from .runner import run_all


HERE = Path(__file__).parent
DEFAULT_MANIFEST = HERE / "fixtures" / "manifests" / "sample.jsonl"
DEFAULT_CACHE = HERE / "cache"


def cmd_run(args):
    manifest_path = Path(args.manifest or DEFAULT_MANIFEST)
    if not manifest_path.exists():
        print(f"ERROR: manifest not found: {manifest_path}", file=sys.stderr)
        print(f"\nSample manifest template: {DEFAULT_MANIFEST}", file=sys.stderr)
        return 2

    clips = load_manifest(str(manifest_path))
    if args.lang:
        clips = [c for c in clips if c.lang == args.lang]

    problems = validate_manifest(clips)
    if problems:
        print("Manifest problems:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        if not args.skip_missing:
            return 2
        clips = [c for c in clips if Path(c.audio).exists()]
        print(f"  Proceeding with {len(clips)} valid clips...", file=sys.stderr)

    if not clips:
        print("ERROR: no clips to run. Add audio + manifest entries.", file=sys.stderr)
        print(f"Manifest: {manifest_path}", file=sys.stderr)
        return 2

    adapter_names = args.adapter or ["parakeet+fuzzy"]
    adapters = [get_adapter(n) for n in adapter_names]

    ts = time.strftime("%Y%m%d-%H%M%S")
    results_path = DEFAULT_CACHE / f"results-{ts}.jsonl"
    report_path = DEFAULT_CACHE / f"report-{ts}.md"

    print(f"Running {len(adapters)} adapter(s) on {len(clips)} clip(s)")
    print(f"Manifest: {manifest_path}")

    run_all(adapters, clips, output_path=str(results_path), smoke=args.smoke)
    report = generate_report(str(results_path), output_path=str(report_path))

    print(f"\nReport -> {report_path}")
    print("\n" + "=" * 70)
    # Print aggregate section to stdout for quick glance
    in_aggregate = False
    for line in report.splitlines():
        if line.startswith("## Aggregate"):
            in_aggregate = True
        elif line.startswith("## ") and in_aggregate:
            break
        if in_aggregate:
            print(line)
    return 0


def cmd_report(args):
    results_path = args.results
    if not results_path:
        # Find most recent results.jsonl in cache
        cache_files = sorted(DEFAULT_CACHE.glob("results-*.jsonl"))
        if not cache_files:
            print("ERROR: no results files found in cache/", file=sys.stderr)
            return 2
        results_path = str(cache_files[-1])
        print(f"Using most recent: {results_path}")

    ts = time.strftime("%Y%m%d-%H%M%S")
    report_path = DEFAULT_CACHE / f"report-regenerated-{ts}.md"
    generate_report(results_path, output_path=str(report_path))
    print(f"Report -> {report_path}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tests.benchmark")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run the benchmark")
    p_run.add_argument("--manifest", help="Path to JSONL manifest")
    p_run.add_argument("--adapter", action="append",
                       help="Adapter name (repeatable). Default: parakeet+fuzzy")
    p_run.add_argument("--lang", help="Filter clips by language (e.g. sv)")
    p_run.add_argument("--smoke", action="store_true",
                       help="Smoke mode — 3 clips per language for fast iteration")
    p_run.add_argument("--skip-missing", action="store_true",
                       help="Skip clips whose audio is missing rather than erroring")
    p_run.set_defaults(func=cmd_run)

    p_report = sub.add_parser("report", help="Regenerate markdown report from results")
    p_report.add_argument("--results", help="Path to results.jsonl")
    p_report.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
