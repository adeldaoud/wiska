import os
import sys
import subprocess

# Guard against pythonw.exe (GUI subsystem) having sys.stdout / sys.stderr == None.
# Without this, tqdm progress bars in huggingface_hub downloads crash with
# "AttributeError: 'NoneType' object has no attribute 'write'" on first run when
# Gemma or other HF models aren't yet cached locally (see issue #28 bug 1).
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w')

from dotenv import load_dotenv

print('Starting WhisperWriter...')
load_dotenv()
subprocess.run([sys.executable, os.path.join('src', 'main.py')])
