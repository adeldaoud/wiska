# Third-party notices

This application builds on the following projects, models, and datasets.
Nothing listed here is redistributed in this repository unless stated;
models are downloaded by the user at runtime from their original sources,
and their licenses apply to that use.

## Upstream project

- **WhisperWriter** — https://github.com/savbell/whisper-writer — GPL-3.0.
  This application is a derivative work; see NOTICE and LICENSE. The bundled
  assets retained from the upstream project under the same GPL-3.0 license:
  `assets/ww-logo.ico`, `assets/ww-logo.png`, `assets/beep.wav`,
  `assets/microphone.png`, `assets/pencil.png` (pending replacement with
  original Wiska branding).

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

## Notable libraries

PyQt5 (GPL-3.0), onnxruntime (MIT), onnx-asr (Apache-2.0), sounddevice
(MIT), webrtcvad-wheels (MIT), rapidfuzz (MIT), jellyfish (MIT),
pywin32 (PSF), langdetect (Apache-2.0). The full dependency set is in
`requirements-py312.txt`; each package's license applies.
