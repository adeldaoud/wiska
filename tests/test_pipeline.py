"""Simulated pipeline test — runs the full dictation pipeline offline.

Uses saved audio recordings + simulated email context to test:
  context extraction → proper noun extraction → Parakeet transcription → fuzzy correction

Run: python tests/test_pipeline.py
No GUI, no microphone, no Outlook needed.
"""

import sys
import os
import pathlib
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from vocabulary_matcher import extract_proper_nouns, correct_proper_nouns

# === Simulated email contexts ===

ANNIKA_EMAIL = """
From: Annika Bergfors <annika.bergfors@example.edu>
Subject: RE: Signed Decision — Halfway Seminar of Mikael Strand (28 May 2026)

Vilken tid tänker ni? Ska vi ta någon nära centralen? Tex Luna Bar på Sundsgatan
(om de fortfarande kan fakturera). För två personer?

Med vänliga hälsningar/Best Regards

Annika Bergfors
Administratör / Administrator
Institutionen för Data- och informationsteknik
Norrfjord Institute
Sundvik University

From: Taylor Quinn <taylor.quinn@example.edu>
Sent: Saturday, April 11, 2026
To: Annika Bergfors <annika.bergfors@example.edu>; Mikael Strand <mikael.strand@example.edu>
Cc: Stellan Ek <stellan.ek@example.edu>
"""

TOBY_EMAIL = """
From: Toby Lund <toby.lund@example.edu>
Subject: RE: Workshop brief

Hi Taylor,
Great talking with you. I've attached the latest draft of the workshop brief.
I also added the survey data tables that Emil sent over.
Let me know what you think about the Norrfjord workshop dates.
"""


def test_extraction():
    """Test proper noun extraction from email contexts."""
    print("=== Test: Proper Noun Extraction ===\n")

    for name, email in [("Annika email", ANNIKA_EMAIL), ("Toby email", TOBY_EMAIL)]:
        nouns = extract_proper_nouns(email)
        print(f"{name}: {nouns}")
        print()

    # Verify key names are extracted
    annika_nouns = extract_proper_nouns(ANNIKA_EMAIL)
    assert 'Annika' in annika_nouns, "Missing Annika"
    assert 'Luna' in annika_nouns and 'Bar' in annika_nouns, "Missing Luna Bar"
    assert 'Sundsgatan' in annika_nouns, "Missing Sundsgatan"
    assert 'Stellan' in annika_nouns, "Missing Stellan"
    assert 'Mikael' in annika_nouns, "Missing Mikael"
    assert 'Strand' in annika_nouns, "Missing Strand"
    print("✓ Annika email: all key names extracted\n")

    toby_nouns = extract_proper_nouns(TOBY_EMAIL)
    assert 'Toby' in toby_nouns, "Missing Toby"
    assert 'Lund' in toby_nouns, "Missing Lund"
    assert 'Emil' in toby_nouns, "Missing Emil"
    print("✓ Toby email: all key names extracted\n")


def test_fuzzy_correction():
    """Test fuzzy matching against simulated Parakeet outputs."""
    print("=== Test: Fuzzy Correction ===\n")

    vocab = extract_proper_nouns(ANNIKA_EMAIL)
    print(f"Vocabulary: {vocab}\n")

    test_cases = [
        # (Parakeet output, expected correction, description)
        ("lunna bar har bra mat", "Luna bar har bra mat", "restaurant name"),
        ("stelan kommer också", "Stellan kommer också", "person name"),
        ("mikal kan joina", "Mikael kan joina", "person name"),
        ("klockan fem borde funka fint", "klockan fem borde funka fint", "no changes needed"),
        ("jag tror att anika har rätt", "jag tror att Annika har rätt", "person name"),
        ("nära centralen Sund gatan", None, "split location name"),
        ("för dig det är bra", "för dig det är bra", "no false positive on 'för'"),
        ("man centralen jättebra", "man centralen jättebra", "no false positive on 'man'"),
    ]

    passed = 0
    failed = 0
    for parakeet_output, expected, description in test_cases:
        result, _ = correct_proper_nouns(parakeet_output, vocab)
        if expected is None:
            print(f"  ? {description}")
            print(f"    In:  {parakeet_output}")
            print(f"    Out: {result}")
            print()
            continue

        ok = result == expected
        status = "✓" if ok else "✗"
        if ok:
            passed += 1
        else:
            failed += 1
        print(f"  {status} {description}")
        if not ok:
            print(f"    In:       {parakeet_output}")
            print(f"    Expected: {expected}")
            print(f"    Got:      {result}")
        print()

    print(f"Results: {passed} passed, {failed} failed\n")


def test_parakeet_on_saved_audio():
    """Transcribe saved audio files and apply fuzzy correction."""
    print("=== Test: Parakeet + Fuzzy on Saved Audio ===\n")

    audio_dir = pathlib.Path(__file__).parent.parent / 'logs' / 'audio'
    if not audio_dir.exists():
        print("No saved audio files found. Record some dictations first.\n")
        return

    files = sorted(audio_dir.glob('*.wav'))[-5:]  # last 5 recordings
    if not files:
        print("No .wav files found.\n")
        return

    # Load Parakeet
    print("Loading Parakeet TDT...", flush=True)
    import onnx_asr
    model = onnx_asr.load_model('nemo-parakeet-tdt-0.6b-v3', quantization='int8')
    print("Loaded.\n")

    vocab = extract_proper_nouns(ANNIKA_EMAIL)
    print(f"Vocabulary from Annika email: {vocab}\n")

    for f in files:
        size_kb = f.stat().st_size / 1024
        t0 = time.perf_counter()
        result = model.recognize(str(f))
        raw = str(result)
        elapsed = time.perf_counter() - t0

        corrected, _ = correct_proper_nouns(raw, vocab)
        changed = " [CORRECTED]" if corrected != raw else ""

        safe_raw = raw.encode('ascii', errors='replace').decode('ascii')[:150]
        safe_cor = corrected.encode('ascii', errors='replace').decode('ascii')[:150]

        print(f"  {f.name} ({size_kb:.0f}KB, {elapsed:.2f}s)")
        print(f"    Raw:       {safe_raw}")
        if changed:
            print(f"    Corrected: {safe_cor}{changed}")
        print()


if __name__ == '__main__':
    test_extraction()
    test_fuzzy_correction()
    test_parakeet_on_saved_audio()
    print("Done.")
