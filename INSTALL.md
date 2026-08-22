# Installing Wiska

A complete walkthrough for a fresh Windows machine, written for someone who has never
seen this repository. Time budget: 15-30 minutes, most of it downloads and one optional
compile. If anything fails, the Troubleshooting section at the bottom covers the known
failure points.

## What you need before starting

- **Windows 10 or 11**, 64-bit
- **Python 3.12** — exactly 3.12, not 3.13/3.14 (several dependencies do not ship
  wheels for newer versions yet). [Download](https://www.python.org/downloads/) and
  check "Add python.exe to PATH" during setup.
- **Git** — [download](https://git-scm.com/downloads)
- **FFmpeg** — required only for file transcription and the Explorer context menu.
  Install a Windows build linked from [ffmpeg.org](https://ffmpeg.org/download.html),
  add its `bin` folder to `PATH`, and verify `ffmpeg -version` in a new terminal.
- A microphone, ~2 GB of RAM headroom, and ~2 GB of disk for the core speech model
  (the optional local cleanup model adds ~5 GB)

## Step 1 — clone

```powershell
git clone https://github.com/adeldaoud/wiska.git
cd wiska
```

## Step 2 — create a virtual environment (outside any synced folder)

```powershell
python -m venv $env:USERPROFILE\venvs\wiska
```

Put the venv outside the repo and outside Dropbox/OneDrive: a venv contains tens of
thousands of small files that thrash sync clients.

If `python --version` shows something other than 3.12, call the launcher explicitly:
`py -3.12 -m venv $env:USERPROFILE\venvs\wiska`.

## Step 3 — install dependencies

```powershell
& $env:USERPROFILE\venvs\wiska\Scripts\pip install -U pip setuptools wheel
& $env:USERPROFILE\venvs\wiska\Scripts\pip install .
```

**Optional — local AI cleanup.** Only needed if you later enable the local text-cleanup
model (off by default):

```powershell
& $env:USERPROFILE\venvs\wiska\Scripts\pip install ".[local-cleanup]"
```

This one compiles C++ on some machines (5-10 minutes, and it may want the
[Visual Studio Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/)).
Skip it entirely for plain dictation.

Other optional features have separate extras and do not install on a core setup:

```powershell
# Cloud cleanup providers
& $env:USERPROFILE\venvs\wiska\Scripts\pip install ".[cloud]"
# Speaker diarization
& $env:USERPROFILE\venvs\wiska\Scripts\pip install ".[diarization]"
```

## Step 4 — first run

```powershell
& $env:USERPROFILE\venvs\wiska\Scripts\python run.py
```

On first launch:
1. The Settings window opens — defaults are sensible; close it to accept them.
2. The **Parakeet speech model (~600 MB) downloads automatically** from Hugging Face.
   This is the slow part of first run; watch the console. Later launches load it from
   the local cache in ~15 seconds.
3. A tray icon appears (bottom-right; click the ^ arrow if hidden).

## Step 5 — dictate

1. Click into any text field (Notepad is a fine test).
2. **Hold CapsLock**, say "testing one two three", release.
3. The text appears at your cursor. CapsLock never toggles caps while Wiska runs.

## Step 6 — make it convenient

Create `Wiska.bat` on your Desktop:

```bat
@echo off
cd /d "C:\path\to\wiska"
start "" "%USERPROFILE%\venvs\wiska\Scripts\pythonw.exe" run.py
```

Double-click starts it silently in the tray. For autostart: `Win+R` → `shell:startup`
→ drop a copy of the .bat there.

## Uninstalling

Quit Wiska from the tray first. The app's local state lives in the repository
(`src/config.yaml` and `logs/`), the virtual environment, and model caches under
`%USERPROFILE%\.cache\huggingface\hub`. If you installed the Explorer context menu, run
`python scripts\install_context_menu.py uninstall` from an elevated terminal before
removing the repository. The optional corpus lives wherever you configured it
(default `~/wiska-corpus`) and can contain audio, transcripts, and sent-email text;
decide separately whether you want to retain it.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `pip install` fails resolving `numpy`/`onnxruntime`/`tokenizers` | Python 3.13/3.14 venv | Recreate the venv with 3.12: `py -3.12 -m venv ...` |
| `llama-cpp-python` build error mentioning CMake or cl.exe | No C++ toolchain | Install VS Build Tools, or skip it — it is optional |
| `OSError: [WinError 1114] ... c10.dll` at startup | torch/Qt DLL ordering | Already handled in `main.py` (torch imports first); if you edited imports, restore that order |
| First run stuck at "downloading" | Slow Hugging Face download of the 600 MB model | Let it finish once; it is cached afterwards. Corporate proxies may need `HF_HUB_OFFLINE` unset and a working proxy config |
| No tray icon | It is in the overflow area | Click the `^` arrow near the clock; drag the icon out to pin it |
| Hotkey does nothing | Another instance may be running | Wiska binds port 17459 as a single-instance guard; quit the existing Wiska tray process before relaunching |
| Nothing transcribes, mic works elsewhere | Wrong input device or muted level | Windows Settings → System → Sound → Input: select the mic and raise its level; then restart Wiska |
| Dictation works but text lands nowhere | Focus moved during dictation | Click into the target field before holding CapsLock; Wiska pastes at the focused cursor |
| CapsLock LED stays on after quitting | The LED state outlives the hook | Tap CapsLock once; cosmetic only |
| `No module named pythoncom` in the console | pywin32 missing (Outlook-context features) | `pip install pywin32` in the venv — it is a core dependency, so this usually means the wrong venv is active |

Still stuck? Open an issue with the console output of
`& $env:USERPROFILE\venvs\wiska\Scripts\python run.py` — the first 30 lines usually
contain the answer.
