"""Source-checkout CLI wrapper used by the Explorer context menu."""

from pathlib import Path
import sys


SRC_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

from file_transcriber.cli import run_cli  # noqa: E402


if __name__ == "__main__":
    run_cli()
