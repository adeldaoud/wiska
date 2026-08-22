import argparse, sys, os

def parse_args(args=None):
    parser = argparse.ArgumentParser(prog="wiska", description="Wiska - Local voice-to-text tool")
    subparsers = parser.add_subparsers(dest="command")
    tp = subparsers.add_parser("transcribe", help="Transcribe an audio file to Markdown")
    tp.add_argument("file", help="Path to audio file")
    tp.add_argument("--output", "-o", help="Output directory or file path")
    tp.add_argument("--no-diarize", action="store_true", help="Skip speaker diarization")
    tp.add_argument("--language", "-l", help="Force language (e.g., 'en', 'sv')")
    tp.add_argument("--speakers", type=int, help="Exact number of speakers")
    tp.add_argument("--min-speakers", type=int, help="Minimum number of speakers")
    tp.add_argument("--max-speakers", type=int, help="Maximum number of speakers")
    return parser.parse_args(args)

def run_cli(args=None):
    parsed = parse_args(args)
    if parsed.command == "transcribe":
        _run_transcribe(parsed)
    elif parsed.command is None:
        _run_gui()
    else:
        print(f"Unknown command: {parsed.command}", file=sys.stderr)
        sys.exit(1)


def run_transcribe_cli(args=None):
    """Installed convenience entry point: `wiska-transcribe FILE ...`."""
    cli_args = list(sys.argv[1:] if args is None else args)
    run_cli(["transcribe", *cli_args])

def _run_transcribe(args):
    from file_transcriber.transcriber import transcribe_file
    from utils import ConfigManager
    ConfigManager.initialize()
    config = ConfigManager
    min_speakers = args.min_speakers
    max_speakers = args.max_speakers
    if args.speakers:
        min_speakers = args.speakers
        max_speakers = args.speakers
    output_path = args.output
    if output_path and os.path.isdir(output_path):
        base = os.path.splitext(os.path.basename(args.file))[0]
        output_path = os.path.join(output_path, f"{base}_transcript.md")

    def progress(fraction, message):
        bar_len = 30
        filled = int(bar_len * fraction)
        bar = '█' * filled + '░' * (bar_len - filled)
        print(f"\r[{bar}] {fraction*100:5.1f}% {message}", end='', flush=True)
        if fraction >= 1.0: print()

    try:
        model_options = config.get_config_section("model_options") or {}
        local_options = model_options.get("local", {})
        transcription_config = {
            "backend": "whisper",
            "model_size": local_options.get("model", "large-v3-turbo"),
            "device": local_options.get("device", "auto"),
            "compute_type": local_options.get("compute_type", "auto"),
            "language": (model_options.get("common", {}) or {}).get("language"),
        }
        result_path = transcribe_file(
            input_path=args.file, output_path=output_path,
            transcription_config=transcription_config,
            diarization_config=config.get_config_section("diarization_options") or {},
            formatting_config=config.get_config_section("formatting_options") or {},
            language=args.language, min_speakers=min_speakers, max_speakers=max_speakers,
            no_diarize=args.no_diarize, progress_callback=progress,
        )
        print(f"Transcription saved to: {result_path}")
    except (FileNotFoundError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

def _run_gui():
    from main import WiskaApp
    app = WiskaApp()
    app.run()
