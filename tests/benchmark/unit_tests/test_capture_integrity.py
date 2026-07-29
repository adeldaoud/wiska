"""Unit tests for the post-dictation integrity check.

These test the pure helper _collect_capture_integrity_issues — no PyQt,
no Outlook, no actual ASR. We drop real files on a tmpdir and verify
the issue tags come back the way the tray handler expects.

Run: python tests/benchmark/unit_tests/test_capture_integrity.py
"""

import os
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent.parent / "src"))


def _make_fake_dictation(tmpdir: Path, *, audio_bytes: int = 4096,
                         sidecar_bytes: int = 2048) -> Path:
    """Drop a fake audio WAV and sidecar JSON in tmpdir. Returns WAV path.
    Pass sidecar_bytes=-1 to skip writing the sidecar entirely."""
    wav = tmpdir / "2026-04-15T16-50-00.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * (audio_bytes - 4))
    if sidecar_bytes >= 0:
        sidecar = wav.with_suffix(".json")
        sidecar.write_bytes(b"{" + b"\x00" * (sidecar_bytes - 2) + b"}")
    return wav


def test_happy_path_no_issues():
    """Audio + sidecar both present and sized normally → no issues."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td))
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="chrome.exe", email_meta={}
        )
        assert issues == [], f"expected no issues, got {issues}"


def test_audio_not_written():
    """Audio path doesn't exist → audio_not_written."""
    from result_thread import _collect_capture_integrity_issues
    issues = _collect_capture_integrity_issues(
        audio_path="C:/does/not/exist.wav", process_name="", email_meta={}
    )
    assert "audio_not_written" in issues


def test_audio_tiny():
    """Audio < 1 KB → audio_tiny."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td), audio_bytes=500)
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="", email_meta={}
        )
        assert any(i.startswith("audio_tiny") for i in issues), issues


def test_sidecar_not_written_when_audio_ok():
    """Audio fine, sidecar missing → sidecar_not_written (the new check)."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td), sidecar_bytes=-1)  # skip sidecar
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="", email_meta={}
        )
        assert "sidecar_not_written" in issues, issues
        assert not any(i.startswith("audio_") for i in issues), issues


def test_sidecar_tiny_when_truncated():
    """Sidecar under 200 bytes → sidecar_tiny (catches truncated writes)."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td), sidecar_bytes=50)
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="", email_meta={}
        )
        assert any(i.startswith("sidecar_tiny") for i in issues), issues


def test_outlook_context_empty_flagged():
    """In Outlook with empty email metadata → outlook_context_empty."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td))
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="OUTLOOK.EXE", email_meta={}
        )
        assert "outlook_context_empty" in issues


def test_outlook_context_ok_when_subject_present():
    """In Outlook with subject captured → no outlook_context_empty."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td))
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav),
            process_name="OUTLOOK.EXE",
            email_meta={"subject": "Re: Meeting"},
        )
        assert "outlook_context_empty" not in issues


def test_non_outlook_process_skips_email_check():
    """Chrome dictation with empty email_meta → no outlook_context_empty."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td))
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="chrome.exe", email_meta={}
        )
        assert "outlook_context_empty" not in issues


def test_multiple_issues_coexist():
    """Audio tiny + sidecar missing + outlook empty → all three tags."""
    from result_thread import _collect_capture_integrity_issues
    with tempfile.TemporaryDirectory() as td:
        wav = _make_fake_dictation(Path(td), audio_bytes=500, sidecar_bytes=-1)
        issues = _collect_capture_integrity_issues(
            audio_path=str(wav), process_name="OUTLOOK.EXE", email_meta={}
        )
        assert any(i.startswith("audio_tiny") for i in issues), issues
        assert "sidecar_not_written" in issues
        assert "outlook_context_empty" in issues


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
            failed += 1
    print(f"\n{passed} passed, {failed} failed ({len(tests)} total)")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
