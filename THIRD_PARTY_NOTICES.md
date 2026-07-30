# Third-party notices

This application builds on the following projects, models, and datasets.
Nothing listed here is redistributed in this repository unless stated;
models are downloaded by the user at runtime from their original sources,
and their licenses apply to that use.

## Upstream project

- **WhisperWriter** — https://github.com/savbell/whisper-writer — GPL-3.0.
  This application is a derivative work; see NOTICE and LICENSE. The bundled
  assets retained from the upstream project under the same GPL-3.0 license:
  `assets/beep.wav`, `assets/microphone.png`, `assets/pencil.png`. The Wiska
  logo (`assets/wiska-logo*.svg/png`, `assets/wiska.ico`) is original to this
  project.

## Speech and language models (downloaded at runtime, not redistributed)

- **NVIDIA Parakeet TDT 0.6B v3** (dictation engine) —
  https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3 — CC-BY-4.0.
  Attribution: NVIDIA. Runs locally via onnx-asr / ONNX Runtime.
- **OpenAI Whisper models via faster-whisper** (file transcription) —
  https://github.com/SYSTRAN/faster-whisper (MIT); Whisper models MIT
  (OpenAI).
- **Google Gemma** (optional local text cleanup, GGUF builds) —
  use is governed by the Gemma Terms of Use
  (https://ai.google.dev/gemma/terms). The user downloads weights
  directly from their published sources; this repository ships none.
- **pyannote.audio** (optional speaker diarization) — library MIT
  (https://github.com/pyannote/pyannote-audio). The associated models are
  GATED on Hugging Face: using them requires accepting their conditions
  and sharing contact information with the model authors. Diarization is
  disabled by default.

## Datasets

- **FLEURS** (benchmark fixtures: text manifests for EN/SV accuracy
  testing) — CC-BY-4.0. Attribution: Conneau et al., "FLEURS: Few-shot
  Learning Evaluation of Universal Representations of Speech", 2022
  (https://huggingface.co/datasets/google/fleurs). The manifests in
  `tests/benchmark/fixtures/manifests/fleurs-*.jsonl` are derived from
  FLEURS text and carry the same attribution requirement.

## Libraries

The application stands on these projects; each is used under its published
license, and the full pinned set is in `requirements-py312.txt`.

| Library | Role | License |
|---|---|---|
| [PyQt5](https://riverbankcomputing.com/software/pyqt/) | GUI, tray, threading | GPL-3.0 |
| [onnx-asr](https://github.com/istupakov/onnx-asr) | Parakeet ONNX runtime wrapper | Apache-2.0 |
| [onnxruntime](https://onnxruntime.ai/) | Model inference engine | MIT |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | File transcription backend | MIT |
| [llama-cpp-python](https://github.com/abetlen/llama-cpp-python) | Optional local LLM cleanup | MIT |
| [sounddevice](https://python-sounddevice.readthedocs.io/) | Microphone capture | MIT |
| [soundfile](https://github.com/bastibe/python-soundfile) | Audio file IO | BSD-3-Clause |
| [NumPy](https://numpy.org/) | Audio buffers and math | BSD-3-Clause |
| [webrtcvad-wheels](https://github.com/daanzu/py-webrtcvad-wheels) | Voice-activity detection | MIT (WebRTC: BSD-3) |
| [rapidfuzz](https://github.com/rapidfuzz/RapidFuzz) | Fuzzy proper-noun matching | MIT |
| [jellyfish](https://github.com/jamesturk/jellyfish) | Phonetic (Metaphone) matching | MIT |
| [pynput](https://github.com/moses-palmer/pynput) | Keyboard simulation for paste | LGPL-3.0 |
| [pyperclip](https://github.com/asweigart/pyperclip) | Clipboard transport | BSD-3-Clause |
| [pywin32](https://github.com/mhammond/pywin32) | Outlook COM, Win32 APIs | PSF |
| [uiautomation](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) | Focused-window text reading | Apache-2.0 |
| [langdetect](https://github.com/Mimino666/langdetect) | Language detection | Apache-2.0 |
| [PyYAML](https://pyyaml.org/) | Configuration files | MIT |
| [python-dotenv](https://github.com/theskumar/python-dotenv) | Env-file loading | BSD-3-Clause |
| [Pillow](https://python-pillow.org/) | Image handling | MIT-CMU |
| [audioplayer](https://github.com/mjbrusso/audioplayer) | Completion beep | MIT |

If any license identification above is imprecise, the project's own published
license file is authoritative; corrections are welcome as issues.
