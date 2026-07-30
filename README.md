<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/wiska-logo-dark.svg">
  <img src="assets/wiska-logo.svg" alt="Wiska" width="96" height="96">
</picture>

# Wiska

Local-first voice dictation for Windows, from the Swedish *viska*, to whisper. Hold CapsLock, speak, release — the text appears in any app. Speech recognition runs entirely on your machine: no cloud, no account, no subscription.

Built on [NVIDIA Parakeet TDT](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) for transcription (~36x realtime on CPU) and [Gemma 4](https://deepmind.google/models/gemma/gemma-4/) for smart editing. Fork of [savbell/whisper-writer](https://github.com/savbell/whisper-writer).

## Features

- **Hold-to-record** — CapsLock as a dictation key (fully suppressed, no caps toggle)
- **Parakeet TDT 0.6B v3** — 10x faster than Whisper with equal or better accuracy
- **Always-on microphone** — 0.5s pre-roll buffer captures speech from before you press the key
- **Mode system** — dictation, email, notes, code — switchable via system tray
- **AI post-processing** — optional grammar cleanup via local Gemma 4 or Claude API
- **Custom vocabulary** — bias recognition toward your names, terms, abbreviations
- **File transcription** — drag-and-drop audio files for Markdown transcripts with timestamps
- **Multilingual** — English, Swedish, Arabic (voice commands + filler removal for all three)
- **System-wide** — works in any app (Outlook, Word, PowerShell, browsers, IDEs)
- **Visual feedback** — floating pill overlay with pulsing glow during recording

## Requirements

- **Windows 10/11** (64-bit)
- **Python 3.12** ([download](https://www.python.org/downloads/))
- **Git** ([download](https://git-scm.com/downloads))
- ~2 GB RAM for the dictation models (Parakeet ~600 MB; Whisper ~500 MB for file transcription); the optional local cleanup model (Gemma E4B Q4, ~5 GB download) wants 8 GB+ RAM
- ~6 GB disk for models (auto-downloaded on first use)
- A microphone

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/adeldaoud/wiska.git
cd Wiska
```

### 2. Create a virtual environment

**Important:** use Python 3.12, NOT 3.14 (several dependencies lack 3.14 wheels).

```bash
python -m venv C:\Users\YOUR_USERNAME\venvs\wiska
```

Put the venv **outside** the repo folder — a venv inside Dropbox/OneDrive thrashes sync with tens of thousands of small files.

### 3. Install dependencies

```bash
C:\Users\YOUR_USERNAME\venvs\wiska\Scripts\pip install -U pip setuptools wheel
C:\Users\YOUR_USERNAME\venvs\wiska\Scripts\pip install -r requirements-py312.txt
C:\Users\YOUR_USERNAME\venvs\wiska\Scripts\pip install "onnx-asr[hub]" llama-cpp-python
```

`llama-cpp-python` compiles from C++ source on first install (~5-10 minutes). This is normal.

### 4. Configure

Copy the example config or let the app create one on first launch:

```bash
# Option A: start the app — Settings window opens automatically
C:\Users\YOUR_USERNAME\venvs\wiska\Scripts\python run.py

# Option B: copy an existing config from another machine
copy path\to\old\src\config.yaml src\config.yaml
```

### 5. Create a launcher

Create a file called `Wiska.bat` on your Desktop:

```bat
@echo off
cd /d "C:\path\to\Wiska"
start "" "C:\Users\YOUR_USERNAME\venvs\wiska\Scripts\pythonw.exe" run.py
```

Double-click to launch. The app runs in the system tray.

### 6. (Optional) Autostart on boot

Press `Win+R` → type `shell:startup` → drop a copy of `Wiska.bat` into the folder.

## Usage

### Dictation (hold-to-record)

1. **Hold CapsLock** — red pill overlay appears, recording starts
2. **Speak** — say whatever you want
3. **Release CapsLock** — text is transcribed and pasted into the focused window

CapsLock is fully suppressed while the app is running — it will never toggle caps lock.

### Smart Edit (Shift+CapsLock)

> **Status: currently disabled.** Smart Edit is being rebuilt on a faster
> post-processing tier and is a no-op in this release (a tray notice appears if you
> try). The description below is the intended behavior when it returns.

Select text in any app, then hold **Shift+CapsLock** and speak an editing instruction:

- *"make this more concise"*
- *"translate to Swedish"*
- *"make this more formal"*
- *"turn this into bullet points"*
- *"fix the grammar"*
- *"rewrite as an email"*

Release the key — the selected text is replaced with Gemma 4's edited version (~3-5s).

Any natural language instruction works.

### File transcription

Right-click the tray icon → **Transcribe File...** → pick an audio file (.mp3, .wav, .m4a, etc.). A Markdown transcript with timestamps is saved next to the source file.

### Switching modes

Right-click the tray icon → **Mode** → pick from:
- **dictation** — general-purpose
- **email** — professional tone (when AI processing is enabled)
- **notes** — bullet-point formatting
- **code** — preserves technical terms

### Settings

Right-click the tray icon → **Settings**, or edit `src/config.yaml` directly and restart.

Key settings:

| Setting | Default | Description |
|---|---|---|
| `recording_options.activation_key` | `capslock` | Dictation hotkey |
| `recording_options.recording_mode` | `hold_to_record` | Hold key = record, release = transcribe |
| `recording_options.dictation_backend` | `parakeet` | Parakeet TDT for live dictation |
| `model_options.local.model` | `small` | Whisper model for file transcription |
| `model_options.common.vocabulary` | `""` | Comma-separated custom terms |
| `ai_processing.enabled` | `false` | Enable Smart Cleanup post-processing |
| `ai_processing.provider` | `local` | `claude_cli` (recommended), `local`, `ollama`, `anthropic` |
| `ai_processing.always_clean` | `true` | Always run cleanup (set `true` on fast machines) |
| `ai_processing.claude_cli_model` | `haiku` | Claude model: `haiku` (fast) or `sonnet` (smarter) |
| `language_options.primary` | `en` | Primary dictation language |

## Architecture

### Full dictation pipeline (one CapsLock press → release)

```
YOU PRESS CAPSLOCK
│
├─ 1. CONTEXT AGENT (instant, ~5ms, no model)
│     Reads: foreground app (Win32), Outlook email body (COM),
│            or any app's text (UI Automation)
│     Decides:
│       mode     = email / code / notes / dictation  (from APP_RULES)
│       language = en / sv                            (langdetect on email body)
│       style    = formal / casual / neutral          (heuristics on email tone)
│       vocab    = "Nils, Grenfell, Sundsgatan"       (regex from context text)
│
├─ 2. AUDIO CAPTURE (always-on mic, 0.5s pre-roll ring buffer)
│     CapsLock press marks "start saving from here" (+ 0.5s pre-roll)
│
YOU SPEAK
│
YOU RELEASE CAPSLOCK
│
├─ 3. PARAKEET TDT 0.6B v3  ← speech-to-text model
│     Input:  raw audio + language hint from step 1
│     Output: raw transcription
│     Speed:  ~0.14s for 5s of audio (36x realtime on CPU)
│
├─ 4. FUZZY MATCHER (no model, ~1ms)
│     Compares each word against context proper nouns (rapidfuzz + Metaphone)
│     Checks: 210+ static PROTECTED_WORDS
│             + learned vocabulary from the cross-machine corpus (opt-in)
│             + short-word threshold (90% for 4-letter words)
│
├─ 5. GEMMA E4B Q4 ← text cleanup model (optional, Smart Cleanup toggle)
│     Removes fillers, fixes grammar, applies detected style (formal/casual)
│     Safety wrapper rejects output if language flips or proper noun lost
│
├─ 6. FORMATTING (no model)
│     Voice commands ("new line" → \n), auto-capitalization
│
├─ 7. PASTE into focused app (Ctrl+V)
│
└─ 8. CORPUS LOGGING (background)
      Audio WAV + metadata sidecar → local corpus (opt-in, off by default)
      If Outlook send: outcome classification + learned vocabulary events
```

### Smart Edit (Shift+CapsLock)

```
  Shift+CapsLock press → Copies selected text (Ctrl+C)
                       → Starts recording spoken instruction
  Shift+CapsLock release → Parakeet transcribes instruction
                         → Gemma E4B Q4 processes (selected text + instruction)
                         → Pastes edited result, replacing selection
```

### Where each model sits

| Model | Pipeline step | What it does | Always on? |
|---|---|---|---|
| **Parakeet TDT 0.6B** | Step 3 | Sound → text | Yes — this IS the transcription |
| **Gemma E4B Q4** | Step 5 | Text → cleaner text | No — tray toggle "Smart Cleanup" |
| **Whisper small** | File transcription only | Longer audio files → timestamped transcript | Lazy-loaded on first use, not used for dictation |

### Key modules

| Module | Purpose |
|---|---|
| `src/main.py` | PyQt5 app, tray icon, Win32 hotkey, mode manager |
| `src/audio_capture.py` | Always-on mic with 0.5s ring buffer pre-roll |
| `src/result_thread.py` | Recording → transcription → paste pipeline |
| `src/transcription/parakeet_backend.py` | NVIDIA Parakeet TDT via onnx-asr |
| `src/transcription/whisper_backend.py` | faster-whisper for file transcription + Arabic |
| `src/postprocessing/ai_processor.py` | Gemma 4 / Claude / OpenAI-compatible LLM |
| `src/modes.py` | Mode system (dictation, email, notes, code) |
| `src/formatting/processor.py` | Voice commands, filler removal (EN/SV/AR) |
| `src/input_simulation.py` | Clipboard paste into focused window |
| `src/ui/status_window.py` | Floating pill overlay with animations |

## Models

| Model | Size | Use case | Speed (CPU) |
|---|---|---|---|
| **Parakeet TDT 0.6B v3** | ~600 MB | Live dictation | ~36x realtime |
| **Whisper small** | ~500 MB | File transcription, Arabic | ~2.4x realtime |
| **Whisper base** | ~140 MB | Fallback dictation | ~7x realtime |
| **Gemma E4B Q4** | ~5 GB | Smart edits, context reasoning (optional) | ~30-50 tok/s |

All models auto-download from HuggingFace on first use. Cache location: `~/.cache/huggingface/hub/`.

## Portability

**To install on a new machine**, you need:
1. This repo (`git clone`)
2. Python 3.12
3. `pip install -r requirements-py312.txt` + `onnx-asr[hub]` + `llama-cpp-python`
4. Your `src/config.yaml` (copy from old machine, or configure fresh)

Models re-download automatically. The venv must be recreated per machine.

## Privacy & Power

Wiska's mic is **always-on by design**, and the tray icon tells you exactly what the mic is doing at any moment. This section explains what that means in practice.

**What the always-on mic actually captures.** The microphone feeds a **0.5-second ring buffer** in RAM that's continuously overwritten. At any moment, the buffer holds only the last half-second of audio — everything older is discarded the instant a new frame arrives. This exists so the *first word* of your dictation isn't lost: when you press CapsLock, the ring buffer's last 0.5s is prepended to the recording, so speech that started slightly *before* the key press still lands in the transcript. Without this design, every dictation would eat its first ~200ms.

**What gets persisted.** By default: no audio and no transcript content. Audio is processed in memory and discarded. A rotating diagnostic log (`logs/`) records events and timings, but transcript text and email subjects appear in it only if you raise the log level to DEBUG yourself. Two explicit debug/measurement opt-ins exist and are both off by default: `logging_options.save_audio` (keeps recordings locally for troubleshooting) and the corpus feature described below. If you enable the optional corpus feature (`corpus_options.enabled`, default `false`), audio captured between press and release is written as WAV files with metadata sidecars (transcript, timestamps, quality metrics) to a local folder you configure (default `~/wiska-corpus`), so the app can measure its own accuracy for you. A second opt-in feature (`capture_sent_emails`, default `false`) additionally stores the text of emails you send from Outlook, to compare transcripts against what you actually sent — enable it only if you understand it stores your email text locally. There is no telemetry. Speech recognition never touches the network. One nuance for honesty's sake: the optional AI text-cleanup tier can be configured to use a cloud API (e.g. Claude), in which case transcript TEXT (never audio) is sent to that provider — this is off by default and clearly marked in settings.

**The three visible mic states.** The tray icon shows a colored dot indicating live capture state:

| Dot | State | What's happening |
|---|---|---|
| 🟢 Green | Pre-roll only | Mic is hot, ring buffer is cycling. **Nothing is being saved.** |
| 🔴 Red | Capturing | You're holding CapsLock (or Shift+CapsLock). Audio is being recorded to RAM for transcription. |
| ⚫ Gray | Paused | Mic stream released. Windows mic-in-use indicator turns off. No audio is reaching Wiska at all. |

Hover the tray icon for a tooltip confirming the current state.

**Pausing the mic.** Right-click the tray → **Pause microphone**. The audio stream is released, which means:
- Windows 11's mic-in-use privacy indicator **turns off** (visible confirmation that no app is reading the mic via Wiska)
- The ring buffer is cleared
- Dictation hotkeys are blocked with a tray balloon until you resume
- Other apps (Zoom, Teams) can take exclusive mic access if they want

Uncheck "Pause microphone" to resume. Takes ~200ms to re-open the stream.

**Coexistence with Zoom, Teams, Meet.** Windows shared-mode audio allows multiple apps to read the mic simultaneously. Wiska and Zoom can both be active at once with no conflict — each app gets its own copy of the audio stream. If a pro-audio app requests WASAPI exclusive mode (rare), Wiska silently loses the stream; pausing Wiska releases it cleanly.

**Power impact.** The ring buffer is ~16 KB of RAM rewritten 33× per second. Parakeet and Gemma stay loaded but idle between dictations (no GPU/CPU activity). Measured battery impact on a typical laptop: under 2% extra drain per hour when idle, negligible vs. a Zoom call or Chrome with 10 tabs. Pause the mic during long meetings if you want the privacy indicator off anyway.

## Testing & CI

![tests](https://github.com/adeldaoud/wiska/actions/workflows/tests.yml/badge.svg)

**Unit tests (fast, no audio, no Outlook needed).** The suite covers metrics, corpus logging, fuzzy matching, Outlook parsing, cleanup safety, audio quality, capture integrity, request correlation, and shell-command safety. Run it with:

```bash
pytest tests/benchmark/unit_tests/
```

**GitHub Actions CI.** Every push to `main` and every pull request triggers `.github/workflows/tests.yml`, which runs the same unit suite on a clean `windows-latest` VM with Python 3.12. Results appear at [github.com/adeldaoud/wiska/actions](https://github.com/adeldaoud/wiska/actions). Typical run: ~1–2 minutes.

CI does **not** run the full ASR benchmark — that requires audio fixtures and model downloads. See `tests/benchmark/BENCHMARK.md` for manual benchmark reproduction.

**Single-instance guard.** Wiska binds `127.0.0.1:17459` at startup. If the port is taken, a tray balloon appears and the second instance exits. This prevents hotkey conflicts and duplicate Outlook capture when `run.py` is launched more than once.

## Known issues

See [GitHub Issues](https://github.com/adeldaoud/wiska/issues) for the full tracker.

- `import torch` must come before `import PyQt5` on Windows — Qt DLLs shadow torch's c10.dll ([WinError 1114]). Already handled in `main.py`.
- `requirements.txt` (original) is UTF-16 encoded and unusable. Use `requirements-py312.txt`.
- CapsLock LED may stay in its previous state after the app exits. Toggle CapsLock once manually to reset.

## Roadmap

Development continues in a private working repository; this public mirror receives
audited releases. Current priorities, in rough order:

- Re-enable the AI cleanup tier and Smart Edit under a hard latency budget (the paste
  must never wait on a language model)
- Streaming transcription: recognize speech during the recording, so releasing the key
  feels instant even for long dictations
- Smart snippets, a custom-dictionary UI, and a visual overhaul

## Credits

Wiska exists because of the projects it stands on:

- [savbell/whisper-writer](https://github.com/savbell/whisper-writer) — the original project this is forked from (GPL-3.0); see [NOTICE](NOTICE)
- [NVIDIA Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) — the transcription model (CC-BY-4.0)
- [onnx-asr](https://github.com/istupakov/onnx-asr) — lightweight ONNX wrapper for Parakeet (Apache-2.0)
- [Google Gemma](https://deepmind.google/models/gemma/) — optional local LLM for smart editing (Gemma Terms of Use)
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) — Whisper backend for file transcription (MIT)
- [pyannote.audio](https://github.com/pyannote/pyannote-audio) — optional speaker diarization (MIT; gated models)
- [FLEURS](https://huggingface.co/datasets/google/fleurs) — benchmark fixture text (CC-BY-4.0, Conneau et al. 2022)

The complete library-by-library inventory with licenses is in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

This project is licensed under the GNU General Public License. See the [LICENSE](LICENSE) file for details.
