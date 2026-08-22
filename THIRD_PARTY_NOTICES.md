# Third-party notices

This application builds on the following projects, models, and datasets.
Nothing listed here is redistributed in this repository unless stated;
models are downloaded by the user at runtime from their original sources,
and their licenses apply to that use.

## Upstream project

- **WhisperWriter** — https://github.com/savbell/whisper-writer — GPL-3.0.
  This application is a derivative work; see NOTICE and LICENSE. The retained
  upstream assets are `assets/beep.wav`, `assets/microphone.png`, and
  `assets/pencil.png`. The Wiska logo files are original to this project.

## Speech and language models (downloaded at runtime, not redistributed)

- **NVIDIA Parakeet TDT 0.6B v3, ONNX conversion** (dictation engine) —
  Wiska downloads https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx,
  an ONNX conversion of https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3.
  Both model cards identify CC-BY-4.0. Attribution: NVIDIA and Igor Stupakov.
  The model runs locally via onnx-asr / ONNX Runtime.
- **OpenAI Whisper models via faster-whisper** (file transcription) —
  https://github.com/SYSTRAN/faster-whisper (MIT); Whisper models MIT
  (OpenAI).
- **KBLab KB-Whisper** (optional Swedish Whisper models) —
  https://huggingface.co/KBLab/kb-whisper-small — Apache-2.0.
  Attribution: National Library of Sweden / KBLab. The selected model is
  downloaded from KBLab's Hugging Face repositories at runtime.
- **Google Gemma 4 E4B, ggml-org GGUF builds** (optional local text cleanup) —
  https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF — Apache-2.0;
  upstream model card: https://ai.google.dev/gemma/docs/core/model_card_4.
  The user downloads weights directly from the published repository; this
  source repository ships no model weights.
- **Gemma 3 through Ollama** (optional local-server cleanup) — the preset
  `gemma3:*` models are downloaded by the user's Ollama installation and are
  governed by the [Gemma Terms of Use](https://ai.google.dev/gemma/terms).
  Wiska does not redistribute Ollama or those model weights, and users may
  select another Ollama model subject to that model's own license.
- **pyannote.audio** (optional speaker diarization) — library MIT
  (https://github.com/pyannote/pyannote-audio). The associated models are
  GATED on Hugging Face: using them requires accepting their conditions
  and sharing contact information with the model authors. Diarization is
  disabled by default.

## Datasets

- **FrequencyWords** (common-word lexicon: `src/data/common_words.txt`) —
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
  Attribution: Hermit Dave, "FrequencyWords"
  (https://github.com/hermitdave/FrequencyWords), `content/2018/en/en_50k.txt`
  and `content/2018/sv/sv_50k.txt`, derived from the OpenSubtitles 2018
  corpus. Wiska ships the top 10,000 entries of each list, merged,
  lowercased, and de-duplicated (17,977 words), as the guard that stops the
  deterministic name pass from respelling an ordinary word of either language.
  The derived file retains the CC BY-SA 4.0 attribution and share-alike terms.

## Libraries

Core dependencies are declared in `pyproject.toml` and mirrored in
`requirements-py312.txt`; optional feature dependencies are declared as
extras in `pyproject.toml`. Each package's own license is authoritative.

| Library | Role | License |
|---|---|---|
| [PyQt5](https://riverbankcomputing.com/software/pyqt/) | GUI, tray, threading | GPL-3.0 or Riverbank commercial license. The GPL PyQt5 binary wheels include the corresponding Qt runtime under the LGPL; see Riverbank's linked licensing description and Qt's [LGPL obligations](https://www.qt.io/licensing/open-source-lgpl-obligations). |
| [onnx-asr](https://github.com/istupakov/onnx-asr) | Parakeet ONNX wrapper | MIT |
| [onnxruntime](https://onnxruntime.ai/) | Model inference | MIT |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | File transcription | MIT |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2) | Whisper inference runtime and CUDA capability detection | MIT |
| [llama-cpp-python](https://github.com/abetlen/llama-cpp-python) | Optional local cleanup | MIT |
| [sounddevice](https://python-sounddevice.readthedocs.io/) | Microphone capture | MIT |
| [soundfile](https://github.com/bastibe/python-soundfile) | Audio file I/O | BSD-3-Clause |
| [NumPy](https://numpy.org/) | Audio buffers and math | BSD-3-Clause |
| [webrtcvad-wheels](https://github.com/daanzu/py-webrtcvad-wheels) | Voice-activity detection | MIT (WebRTC: BSD-3-Clause) |
| [rapidfuzz](https://github.com/rapidfuzz/RapidFuzz) | Fuzzy matching | MIT |
| [jellyfish](https://github.com/jamesturk/jellyfish) | Phonetic matching | MIT |
| [pynput](https://github.com/moses-palmer/pynput) | Keyboard input | LGPL-3.0 |
| [pyperclip](https://github.com/asweigart/pyperclip) | Clipboard transport | BSD-3-Clause |
| [pywin32](https://github.com/mhammond/pywin32) | Outlook COM and Win32 APIs | PSF |
| [uiautomation](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) | Focused-window text reading | Apache-2.0 |
| [langdetect](https://github.com/Mimino666/langdetect) | Language detection | Apache-2.0 |
| [PyYAML](https://pyyaml.org/) | Configuration | MIT |
| [audioplayer](https://github.com/mjbrusso/audioplayer) | Completion sound | MIT |
| [psutil](https://github.com/giampaolo/psutil) | Process inspection for version and lifecycle diagnostics | BSD-3-Clause |
| [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) | Optional Anthropic cleanup provider | MIT |
| [OpenAI Python SDK](https://github.com/openai/openai-python) | Optional OpenAI-compatible cleanup provider | Apache-2.0 |
| [pyannote.audio](https://github.com/pyannote/pyannote-audio) | Optional speaker diarization | MIT (downloaded model terms also apply) |
| [PyTorch](https://github.com/pytorch/pytorch) | Optional diarization runtime | BSD-3-Clause and bundled third-party notices |
| [JiWER](https://github.com/jitsi/jiwer) | Optional transcription test metrics | Apache-2.0 |

## External tools (not redistributed)

- **FFmpeg** is required for non-WAV file transcription. Users install their
  chosen build separately; FFmpeg builds can be LGPL or GPL depending on the
  enabled components. See https://ffmpeg.org/legal.html.
- **Claude CLI** is optional for the `claude_cli` cleanup provider and is
  installed and authenticated separately by the user. Its use is governed by
  Anthropic's applicable product and service terms; Wiska does not redistribute it.
- **Ollama** is an optional local model server. Its open-source repository is
  MIT-licensed (https://github.com/ollama/ollama); model licenses vary.
