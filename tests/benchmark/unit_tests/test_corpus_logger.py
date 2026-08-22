"""Smoke test for the corpus logger — runs without Outlook, without Parakeet.

Verifies:
  - save_dictation writes both a .wav and a .json sidecar
  - Per-hostname subdirectory structure works
  - Sidecar JSON is valid + contains all expected top-level keys
  - Context dedup writes contexts/ file
  - Thread tracking creates threads/<id>/chain.json
  - Machine info is recorded in machines.json

Run: python tests/benchmark/unit_tests/test_corpus_logger.py
"""

import json
import os
import socket
import sys
import tempfile
from pathlib import Path

import numpy as np

# Make src/ importable
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))


def _make_test_audio(seconds: float = 2.0, sample_rate: int = 16000) -> np.ndarray:
    """Synthetic audio: 440 Hz sine + noise — not silent, not clipping."""
    n = int(seconds * sample_rate)
    t = np.linspace(0, seconds, n, endpoint=False)
    signal = 0.3 * np.sin(2 * np.pi * 440 * t)
    noise = 0.02 * np.random.randn(n)
    return ((signal + noise) * 32767).astype(np.int16)


def test_save_dictation_creates_files():
    from corpus_logger import DictationRecord, save_dictation

    with tempfile.TemporaryDirectory() as td:
        rec = DictationRecord(
            audio=_make_test_audio(2.0),
            sample_rate=16000,
            duration_s=2.0,
            mode="email",
            process_name="OUTLOOK.EXE",
            window_title="RE: Halfway Seminar",
            context_source="outlook_com",
            context_text="Body of the email with Luna Bar and Sundsgatan mentioned.",
            context_proper_nouns=["Cedar Cafe", "Solgatan", "Stellan Vale"],
            email_sender_name="Sanna Belfor",
            email_sender_address="sanna.belfor@example.edu",
            email_subject="RE: Halfway Seminar",
            email_recipients=["taylor.quinn@example.edu", "milo.soren@example.edu"],
            parakeet_raw="Lunna Bar på sundingsgatan klockan fem",
            fuzzy_corrected="Luna Bar på Sundsgatan klockan fem",
            pipeline_final="Luna Bar på Sundsgatan klockan fem",
            dictation_expected_lang="sv",
            t_transcription_ms=700.0,
            t_fuzzy_ms=2.0,
            t_end_to_end_ms=850.0,
        )
        path = save_dictation(td, rec, git_commit="testcommit")
        assert path is not None, "save_dictation returned None"
        assert os.path.exists(path), f"audio file not created: {path}"

        hostname = socket.gethostname()
        audio_dir = Path(td) / "audio" / hostname
        wavs = list(audio_dir.glob("*.wav"))
        jsons = list(audio_dir.glob("*.json"))
        assert len(wavs) == 1, f"expected 1 wav, got {len(wavs)}"
        assert len(jsons) == 1, f"expected 1 sidecar, got {len(jsons)}"

        sidecar = json.loads(jsons[0].read_text(encoding="utf-8"))
        # Check all top-level sections exist
        required_sections = [
            "schema_version", "timestamp", "audio_sha256", "machine", "session",
            "trigger", "audio", "backend", "smart_cleanup", "timing_ms",
            "email", "context", "languages", "pipeline_outputs", "corrections",
            "decoder_confidence", "delivery", "post_edit",
        ]
        for section in required_sections:
            assert section in sidecar, f"missing section: {section}"

        # Check specific fields populated
        assert sidecar["schema_version"] == "1.0.0"
        assert sidecar["machine"]["hostname"] == hostname
        assert sidecar["machine"]["git_commit"] == "testcommit"
        assert sidecar["email"]["sender_name"] == "Sanna Belfor"
        assert sidecar["email"]["recipient_count"] == 2
        assert sidecar["email"]["thread_id"].startswith("t_")
        assert sidecar["email"]["chain_position"] == 1
        assert sidecar["pipeline_outputs"]["parakeet_raw"] == "Lunna Bar på sundingsgatan klockan fem"
        assert sidecar["pipeline_outputs"]["pipeline_final"] == "Luna Bar på Sundsgatan klockan fem"
        assert sidecar["audio"]["duration_s"] == 2.0
        assert sidecar["audio"]["sample_rate"] == 16000
        # RMS should be a real number
        assert isinstance(sidecar["audio"]["rms_dbfs"], (int, float))
        # Timing preserved
        assert sidecar["timing_ms"]["transcription"] == 700.0


def test_context_file_dedup():
    from corpus_logger import DictationRecord, save_dictation

    with tempfile.TemporaryDirectory() as td:
        same_context = "Body referring to Cedar Cafe, Solgatan, and Stellan Vale."
        rec1 = DictationRecord(
            audio=_make_test_audio(1.5), duration_s=1.5,
            context_text=same_context, context_proper_nouns=["Luna Bar"],
            email_subject="Halfway Seminar",
            parakeet_raw="x", fuzzy_corrected="x", pipeline_final="x",
        )
        rec2 = DictationRecord(
            audio=_make_test_audio(1.5), duration_s=1.5,
            context_text=same_context, context_proper_nouns=["Luna Bar"],
            email_subject="Halfway Seminar",
            parakeet_raw="y", fuzzy_corrected="y", pipeline_final="y",
        )
        save_dictation(td, rec1, git_commit="a")
        save_dictation(td, rec2, git_commit="a")

        contexts = list((Path(td) / "contexts").glob("*.txt"))
        # Same context body -> same hash -> ONE file
        assert len(contexts) == 1, f"expected dedup to 1 context file, got {len(contexts)}"


def test_thread_chain_extends():
    from corpus_logger import DictationRecord, save_dictation

    with tempfile.TemporaryDirectory() as td:
        # Three dictations in the same thread
        for i in range(3):
            rec = DictationRecord(
                audio=_make_test_audio(1.0), duration_s=1.0,
                context_text="x", email_subject="Halfway Seminar",
                parakeet_raw=f"msg{i}", fuzzy_corrected=f"msg{i}", pipeline_final=f"msg{i}",
            )
            save_dictation(td, rec, git_commit="a")

        thread_dirs = list((Path(td) / "threads").glob("t_*"))
        assert len(thread_dirs) == 1, f"expected 1 thread, got {len(thread_dirs)}"
        chain = json.loads((thread_dirs[0] / "chain.json").read_text(encoding="utf-8"))
        assert len(chain["messages"]) == 3
        positions = [m["position"] for m in chain["messages"]]
        assert positions == [1, 2, 3]


def test_per_machine_file_created():
    """New per-machine file structure (no longer shared machines.json)."""
    from corpus_logger import DictationRecord, save_dictation, _safe_filename

    with tempfile.TemporaryDirectory() as td:
        rec = DictationRecord(
            audio=_make_test_audio(1.0), duration_s=1.0,
            parakeet_raw="hi", fuzzy_corrected="hi", pipeline_final="hi",
        )
        save_dictation(td, rec, git_commit="a")

        hostname = socket.gethostname()
        machine_file = Path(td) / "machines" / f"{_safe_filename(hostname)}.json"
        assert machine_file.exists(), f"per-machine file missing: {machine_file}"
        data = json.loads(machine_file.read_text(encoding="utf-8"))
        assert "os" in data


def test_load_merged_machines_from_per_machine_files():
    """Simulating two machines writing their own files — merged view unions them."""
    from corpus_logger import load_merged_machines

    with tempfile.TemporaryDirectory() as td:
        machines_dir = Path(td) / "machines"
        machines_dir.mkdir(parents=True, exist_ok=True)
        (machines_dir / "laptop.json").write_text(json.dumps({
            "hostname": "laptop", "os": "Windows 11", "first_seen": "2030-01-02"
        }), encoding="utf-8")
        (machines_dir / "desktop.json").write_text(json.dumps({
            "hostname": "desktop", "os": "Windows 11", "first_seen": "2030-01-03"
        }), encoding="utf-8")

        merged = load_merged_machines(td)
        assert "laptop" in merged
        assert "desktop" in merged
        assert merged["laptop"]["first_seen"] == "2030-01-02"
        assert merged["desktop"]["first_seen"] == "2030-01-03"


def test_load_merged_users_unions_hostnames():
    """Same user on two machines → merged entry has both hostnames."""
    from corpus_logger import load_merged_users

    with tempfile.TemporaryDirectory() as td:
        users_dir = Path(td) / "users"
        users_dir.mkdir(parents=True, exist_ok=True)
        (users_dir / "taylor-laptop.json").write_text(json.dumps({
            "user_id": "taylor", "display_name": "Taylor Quinn",
            "hostname": "laptop", "first_seen": "2030-01-02", "last_seen": "2030-01-02",
        }), encoding="utf-8")
        (users_dir / "taylor-desktop.json").write_text(json.dumps({
            "user_id": "taylor", "display_name": "Taylor Quinn",
            "hostname": "desktop", "first_seen": "2030-01-03", "last_seen": "2030-01-03",
        }), encoding="utf-8")

        merged = load_merged_users(td)
        assert "taylor" in merged
        assert sorted(merged["taylor"]["hostnames"]) == ["desktop", "laptop"]
        # first_seen should be the earliest
        assert merged["taylor"]["first_seen"] == "2030-01-02"
        # last_seen should be the latest
        assert merged["taylor"]["last_seen"] == "2030-01-03"


def test_load_merged_machines_falls_back_to_legacy():
    """Legacy single-file machines.json still readable for backward compat."""
    from corpus_logger import load_merged_machines

    with tempfile.TemporaryDirectory() as td:
        legacy = Path(td) / "machines.json"
        legacy.write_text(json.dumps({
            "old-host": {"os": "Windows 10", "first_seen": "2029-12-01"}
        }), encoding="utf-8")

        merged = load_merged_machines(td)
        assert "old-host" in merged


def test_user_id_in_sidecar_and_per_user_file():
    """When user_id is set, it appears in sidecar and users/ has per-user file."""
    from corpus_logger import DictationRecord, save_dictation, load_merged_users

    with tempfile.TemporaryDirectory() as td:
        rec = DictationRecord(
            audio=_make_test_audio(1.0), duration_s=1.0,
            user_id="taylor", user_display_name="Taylor Quinn",
            email_subject="Test subject",
            parakeet_raw="hi", fuzzy_corrected="hi", pipeline_final="hi",
        )
        save_dictation(td, rec, git_commit="a")

        # Sidecar has the user block
        hostname = socket.gethostname()
        sidecar_path = next((Path(td) / "audio" / hostname).glob("*.json"))
        data = json.loads(sidecar_path.read_text(encoding="utf-8"))
        assert data["user"]["id"] == "taylor"
        assert data["user"]["display_name"] == "Taylor Quinn"

        # Per-user file exists under users/
        users_dir = Path(td) / "users"
        assert users_dir.is_dir()
        user_files = list(users_dir.glob("*.json"))
        assert len(user_files) == 1
        entry = json.loads(user_files[0].read_text(encoding="utf-8"))
        assert entry["user_id"] == "taylor"
        assert entry["display_name"] == "Taylor Quinn"
        assert entry["hostname"] == hostname

        # Merged view also reports it correctly
        merged = load_merged_users(td)
        assert "taylor" in merged
        assert hostname in merged["taylor"]["hostnames"]


def test_multiple_users_on_same_corpus():
    """Two different users writing to the same corpus root should coexist."""
    from corpus_logger import DictationRecord, save_dictation, load_merged_users

    with tempfile.TemporaryDirectory() as td:
        for uid, name in [("taylor", "Taylor Quinn"), ("stellan", "Stellan Vale")]:
            rec = DictationRecord(
                audio=_make_test_audio(1.0), duration_s=1.0,
                user_id=uid, user_display_name=name,
                email_subject=f"Hello from {uid}",
                parakeet_raw="x", fuzzy_corrected="x", pipeline_final="x",
            )
            save_dictation(td, rec, git_commit="a")

        merged = load_merged_users(td)
        assert "taylor" in merged
        assert "stellan" in merged
        assert merged["taylor"]["display_name"] == "Taylor Quinn"
        assert merged["stellan"]["display_name"] == "Stellan Vale"


def _run_all():
    import inspect
    this_module = sys.modules[__name__]
    tests = [(name, fn) for name, fn in inspect.getmembers(this_module)
             if name.startswith("test_") and callable(fn)]
    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({len(tests)} total)")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
