"""Rebuild the corpus index files (machines.json, users.json) from per-machine sources.

Per-machine files under machines/<hostname>.json and users/<uid>-<hostname>.json
are the source of truth (one writer per file, no Dropbox races). This script
merges them and writes the legacy-format machines.json / users.json at the
corpus root — useful for tools and scripts that expect the merged format.

Safe to run from either machine at any time. Idempotent.

Usage:
    python tests/benchmark/rebuild_corpus_indexes.py
    python tests/benchmark/rebuild_corpus_indexes.py --root ~/wiska-corpus
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Import from src/
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent / "src"))

from corpus_logger import load_merged_machines, load_merged_users


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="~/wiska-corpus",
                    help="Corpus root directory (default ~/wiska-corpus)")
    args = ap.parse_args()

    root = Path(args.root).expanduser()
    if not root.is_dir():
        print(f"ERROR: corpus root not found: {root}", file=sys.stderr)
        return 1

    # Merge + write machines.json
    machines = load_merged_machines(root)
    (root / "machines.json").write_text(
        json.dumps(machines, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"machines.json: {len(machines)} hostnames")
    for h in sorted(machines.keys()):
        print(f"  {h}")

    # Merge + write users.json
    users = load_merged_users(root)
    (root / "users.json").write_text(
        json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print()
    print(f"users.json: {len(users)} users")
    for uid, info in users.items():
        print(f"  {uid} ({info.get('display_name', '?')})  hostnames: {info.get('hostnames', [])}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
