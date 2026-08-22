"""Corpus logger — writes per-dictation audio and sidecar JSON to an opt-in folder.

Design principles:
  * STRICTLY ADDITIVE — every call is wrapped in try/except so a corpus-logging
    failure never breaks a dictation.
  * Per-hostname subdirectories — multiple machines can log to the same shared
    folder with zero collision risk.
  * Full provenance — each sidecar records the exact software version, backend
    config, and pipeline stage outputs so historical clips stay interpretable
    after the pipeline evolves.
  * Email-thread-aware — dictations are linked by thread_id + chain_position so
    we can later replay a whole conversation with different backends.

Corpus layout:
    <corpus_root>/
      audio/<hostname>/YYYY-MM-DDTHH-MM-SS.wav
      audio/<hostname>/YYYY-MM-DDTHH-MM-SS.json      (sidecar)
      contexts/msg_<hash8>.txt                        (deduped email bodies)
      threads/<thread_id>/chain.json                  (ordered message list)
      sent_emails/<timestamp>.json                    (ItemSend capture; written by
                                                       outlook_send_monitor.py)
      memory/                                         (rollup artifacts, later)
      machines.json                                   (one entry per hostname)
      schema_version.txt
"""

import hashlib
import json
import logging
import os
import platform
import re
import socket
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from version_info import FALLBACK_VERSION, get_git_branch, get_git_sha, get_version

logger = logging.getLogger("wiska")

SCHEMA_VERSION = "1.0.0"

# Product alias plus a legacy compatibility alias (#113). The live version is
# DERIVED from git by version_info.get_version(); version_info.FALLBACK_VERSION
# is the single authoritative hardcoded constant. Existing corpus consumers
# still read LOCALWISPER_VERSION and localwisper_version, so schema evolution is
# additive: never remove those historical names.
WISKA_VERSION = FALLBACK_VERSION
LOCALWISPER_VERSION = WISKA_VERSION

# Audio quality thresholds for the post-recording quietness warning (#36).
#
# These conservative defaults warn about unusually quiet input without
# treating ordinary built-in microphones as broken. They are heuristics, not
# claims about a particular microphone or recording corpus.
#
# If you still see false positives, raise Windows mic gain first (System
# Settings → Sound → Input → volume + Microphone Boost) rather than
# lowering these further — quieter audio hurts ASR robustness in general
# even if individual clips transcribe fine.
RMS_QUIET_DBFS = -48.0       # warning threshold (below: probably want more gain)
RMS_VERY_QUIET_DBFS = -55.0  # strong-warning threshold (below: ASR gets unreliable)


def classify_audio_quality(rms_dbfs: float | None) -> str:
    """Map RMS dBFS to a coarse quality label for the corpus sidecar."""
    if rms_dbfs is None or (isinstance(rms_dbfs, float) and rms_dbfs != rms_dbfs):  # NaN
        return "unknown"
    if rms_dbfs < RMS_VERY_QUIET_DBFS:
        return "very_quiet"
    if rms_dbfs < RMS_QUIET_DBFS:
        return "quiet"
    return "normal"


# ---------------------------------------------------------------------------
# Audio quality helpers
# ---------------------------------------------------------------------------

def _rms_dbfs(audio: np.ndarray) -> float:
    """Root mean square level in dBFS. Assumes int16 or float32 input."""
    try:
        a = audio.astype(np.float64)
        if a.dtype != np.float64:
            a = a.astype(np.float64)
        # Normalize if int16
        if np.abs(a).max() > 1.0:
            a = a / 32768.0
        rms = np.sqrt(np.mean(a ** 2))
        if rms <= 0:
            return -120.0
        return 20 * np.log10(rms)
    except Exception:
        return float('nan')


def _peak_dbfs(audio: np.ndarray) -> float:
    try:
        a = audio.astype(np.float64)
        if np.abs(a).max() > 1.0:
            a = a / 32768.0
        peak = float(np.abs(a).max())
        if peak <= 0:
            return -120.0
        return 20 * np.log10(peak)
    except Exception:
        return float('nan')


def _clipped_samples(audio: np.ndarray) -> int:
    try:
        if audio.dtype == np.int16:
            return int(((audio == 32767) | (audio == -32768)).sum())
        a = audio.astype(np.float64)
        if np.abs(a).max() <= 1.0:
            return int(((a >= 0.999) | (a <= -0.999)).sum())
        return 0
    except Exception:
        return 0


def _estimate_snr_db(audio: np.ndarray, sample_rate: int = 16000) -> tuple[float, float]:
    """Very rough SNR + noise floor estimate via simple VAD.

    Returns (snr_db, noise_floor_dbfs). Uses energy thresholding — not
    precision-grade but cheap and directionally useful for "was the mic loud
    enough / room quiet enough?"
    """
    try:
        a = audio.astype(np.float64)
        if np.abs(a).max() > 1.0:
            a = a / 32768.0

        frame_size = int(sample_rate * 0.02)  # 20ms frames
        if len(a) < frame_size * 2:
            return float('nan'), float('nan')

        frames = a[: (len(a) // frame_size) * frame_size].reshape(-1, frame_size)
        energies = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)

        # Speech/noise split by energy percentile
        noise_energy = np.median(energies[energies < np.percentile(energies, 30)])
        speech_energy = np.median(energies[energies > np.percentile(energies, 70)])

        if noise_energy <= 0:
            return float('nan'), float('nan')
        snr = 20 * np.log10(speech_energy / noise_energy) if speech_energy > 0 else float('nan')
        noise_dbfs = 20 * np.log10(noise_energy) if noise_energy > 0 else -120.0
        return float(snr), float(noise_dbfs)
    except Exception:
        return float('nan'), float('nan')


def _leading_trailing_silence(audio: np.ndarray, sample_rate: int = 16000) -> tuple[float, float]:
    """Seconds of near-silence at start and end."""
    try:
        a = audio.astype(np.float64)
        if np.abs(a).max() > 1.0:
            a = a / 32768.0

        threshold = max(0.01, np.percentile(np.abs(a), 10) * 2)
        above = np.abs(a) > threshold
        if not above.any():
            return 0.0, 0.0

        first_speech = int(np.argmax(above))
        last_speech = len(a) - 1 - int(np.argmax(above[::-1]))
        return first_speech / sample_rate, (len(a) - 1 - last_speech) / sample_rate
    except Exception:
        return float('nan'), float('nan')


# ---------------------------------------------------------------------------
# Text analysis helpers
# ---------------------------------------------------------------------------

_FILLER_RE = re.compile(r'\b(um|uh|eh|er|hmm|like|you know|öh|alltså|typ|liksom|ba|asså)\b', re.IGNORECASE)
_WORD_RE = re.compile(r'\b\w+\b', re.UNICODE)


def _count_fillers(text: str) -> int:
    return len(_FILLER_RE.findall(text or ""))


def _word_count(text: str) -> int:
    return len(_WORD_RE.findall(text or ""))


def _char_count(text: str) -> int:
    return len(text or "")


def _wpm(text: str, duration_s: float) -> float | None:
    if duration_s <= 0:
        return None
    return _word_count(text) * 60.0 / duration_s


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode('utf-8')).hexdigest()


def _thread_id_from_subject(subject: str) -> str:
    """Normalize subject (strip RE:/Fwd:) and hash for thread grouping."""
    if not subject:
        return "t_" + "nothread"
    normalized = re.sub(r'^(\s*(re|fw|fwd|sv|vs|svar)\s*:\s*)+', '', subject, flags=re.IGNORECASE).strip()
    h = hashlib.sha256(normalized.lower().encode('utf-8')).hexdigest()[:8]
    return f"t_{h}"


# ---------------------------------------------------------------------------
# Machine info (one-time per hostname)
# ---------------------------------------------------------------------------

def _gather_machine_info() -> dict:
    info = {
        "os": platform.platform(),
        "python_version": platform.python_version(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "first_seen": datetime.now(timezone.utc).isoformat(),
    }
    try:
        import psutil
        info["ram_gb"] = round(psutil.virtual_memory().total / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        import onnxruntime
        info["onnx_runtime_version"] = onnxruntime.__version__
    except Exception:
        pass
    return info


def _safe_version() -> str:
    """get_version() behind a belt-and-braces guard (#113).

    version_info promises never to raise, but the corpus logger is strictly
    additive: a version lookup must never be the reason a dictation is lost.
    """
    try:
        return get_version()
    except Exception:
        return f"v{FALLBACK_VERSION}+nogit"


def _version_fields() -> dict:
    """Version provenance for machines/<hostname>.json (#113).

    Written on every registration so machines sharing a corpus can report
    their running revisions and expose cross-machine drift. Returns {} if anything
    fails; the caller then preserves whatever the file already had.
    """
    try:
        version = _safe_version()
        return {
            "wiska_version": version,
            "localwisper_version": version,
            "git_sha": get_git_sha(),
            "git_branch": get_git_branch(),
            "version_updated_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception:
        return {}


def _get_power_state() -> dict:
    state = {"on_battery": None, "cpu_temp_c": None, "thermal_throttle": None}
    try:
        import psutil
        bat = psutil.sensors_battery()
        if bat is not None:
            state["on_battery"] = not bat.power_plugged
        # CPU temp — not reliably available on Windows via psutil, leave null
    except Exception:
        pass
    return state


# ---------------------------------------------------------------------------
# Session tracking (module-level state)
# ---------------------------------------------------------------------------

_session_id: str | None = None
_session_start_ts: float | None = None
_dictation_seq: int = 0
_last_dictation_ts: float | None = None


def _next_thread_position(corpus_root: Path, thread_id: str) -> int:
    """Read threads/<id>/chain.json to get the next position number.

    Persists across app restarts — the in-memory counter approach would
    incorrectly reset to 1 every time Wiska launches.
    """
    if thread_id == "t_nothread":
        return 1
    chain_path = corpus_root / "threads" / thread_id / "chain.json"
    if not chain_path.exists():
        return 1
    try:
        chain = json.loads(chain_path.read_text(encoding="utf-8"))
        positions = [m.get("position", 0) for m in chain.get("messages", [])]
        return max(positions, default=0) + 1
    except Exception:
        return 1


def _ensure_session() -> str:
    global _session_id, _session_start_ts
    if _session_id is None:
        _session_id = _sha256_bytes(os.urandom(16))[:12]
        _session_start_ts = time.time()
    return _session_id


# ---------------------------------------------------------------------------
# Main logger
# ---------------------------------------------------------------------------

@dataclass
class DictationRecord:
    """Everything we know about one dictation event. Populated by the caller."""
    audio: np.ndarray
    sample_rate: int = 16000
    duration_s: float = 0.0

    # User identity (who dictated) — distinct from hostname (where)
    user_id: str = "unknown"                # short stable id, e.g. "user1"
    user_display_name: str = ""             # human-readable, e.g. "Taylor Quinn"

    # Trigger
    hotkey: str = "capslock"
    edit_mode: bool = False
    selected_text: str = ""

    # Backend
    backend_name: str = "parakeet+fuzzy"
    backend_config: dict = field(default_factory=dict)
    smart_cleanup_enabled: bool = False
    smart_cleanup_outcome: str = ""              # "" | "accepted" | "rejected_*"

    # Microphone
    microphone_device: str = ""
    native_sample_rate: int = 0
    was_resampled: bool = False

    # Context / Outlook
    mode: str = ""
    process_name: str = ""
    window_title: str = ""
    context_source: str = "none"  # "outlook_com" | "ui_automation" | "none"
    context_text: str = ""
    context_proper_nouns: list[str] = field(default_factory=list)
    mode_rule_applied: str = ""

    # Email-specific (Outlook COM)
    email_sender_name: str = ""
    email_sender_address: str = ""
    email_subject: str = ""
    email_recipients: list[str] = field(default_factory=list)
    email_message_id: str = ""
    email_in_reply_to: str = ""
    email_references: list[str] = field(default_factory=list)
    email_conversation_id: str = ""         # Outlook's native thread identifier
    email_conversation_topic: str = ""      # subject with RE:/Fwd: stripped, per Outlook
    email_is_reply_draft: bool = False      # True if user is composing a reply
    email_outlook_source: str = ""          # "inspector" (compose) or "selection" (inbox)

    # Pipeline outputs
    parakeet_raw: str = ""
    fuzzy_corrected: str = ""
    smart_cleanup_output: str | None = None
    pipeline_final: str = ""
    fuzzy_corrections: list[list] = field(default_factory=list)  # [[from, to, score], ...]
    # #117 name harness — NAMES AND COUNTS ONLY. The captured window text
    # never enters these fields; candidates are [[source, target, score], ...]
    # and the report is {reverted, backfilled, approved_applied}.
    harness_candidates: list[list] = field(default_factory=list)
    harness_report: dict = field(default_factory=dict)

    # Languages
    dictation_expected_lang: str = ""
    dictation_detected_lang: str = ""
    dictation_context_lang: str = ""   # #13 — language detected from email/document context
    dictation_context_style: str = "neutral"  # #13 — formal/casual/neutral from context
    email_language: str = ""

    # Timing (milliseconds)
    t_context_read_ms: float = 0.0
    t_transcription_ms: float = 0.0
    t_fuzzy_ms: float = 0.0
    t_cleanup_ms: float = 0.0
    t_paste_ms: float = 0.0
    t_end_to_end_ms: float = 0.0

    # Decoder confidence (backend-dependent, often null)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None


def _detect_language(text: str) -> str | None:
    if not text or len(text.split()) < 3:
        return None
    try:
        from langdetect import detect, DetectorFactory
        DetectorFactory.seed = 0
        return detect(text)
    except Exception:
        return None


def _save_context_file(corpus_root: Path, text: str) -> tuple[str, str]:
    """Save the email body as a content-hashed file. Returns (context_id, file_path_relative)."""
    if not text:
        return "", ""
    h = _sha256_text(text)[:8]
    context_id = f"email_{h}"
    filename = f"msg_{h}.txt"
    path = corpus_root / "contexts" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            path.write_text(text, encoding="utf-8")
        except Exception as e:
            logger.debug("corpus: could not write context file: %s", e)
    return context_id, f"contexts/{filename}"


def _update_thread(corpus_root: Path, thread_id: str, sidecar_rel_path: str,
                   record: DictationRecord, message_id: str, chain_position: int) -> None:
    """Add this dictation to threads/<thread_id>/chain.json (append if exists)."""
    if thread_id == "t_nothread":
        return
    thread_dir = corpus_root / "threads" / thread_id
    thread_dir.mkdir(parents=True, exist_ok=True)
    chain_path = thread_dir / "chain.json"

    chain = {"thread_id": thread_id, "subject_normalized": record.email_subject, "messages": []}
    if chain_path.exists():
        try:
            chain = json.loads(chain_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    # If this message_id is already in the chain, don't duplicate
    existing_ids = {m.get("message_id") for m in chain.get("messages", [])}
    if message_id and message_id in existing_ids:
        return

    chain["messages"].append({
        "position": chain_position,
        "message_id": message_id or f"local-{int(time.time())}",
        "direction": "outgoing",  # dictations are always outgoing replies
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sender": record.email_sender_name,  # the person we're replying to
        "dictation_file": sidecar_rel_path.replace(".json", ".wav"),
        "sidecar_file": sidecar_rel_path,
    })
    # Keep sorted by position
    chain["messages"].sort(key=lambda m: m.get("position", 0))

    try:
        chain_path.write_text(json.dumps(chain, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.debug("corpus: could not update thread chain: %s", e)


def _ensure_machine_entry(corpus_root: Path, hostname: str) -> None:
    """Write this machine's entry to machines/<hostname>.json.

    Per-machine files instead of a shared machines.json avoid last-write-wins
    overwrites when multiple machines dictate concurrently.
    Each machine only writes its own file; the merged view is computed
    on-demand via load_merged_machines().

    Version provenance (#113) is refreshed on every registration — the OS /
    Python / ONNX fields describe a machine and rarely change, but the running
    code changes constantly, so wiska_version / localwisper_version / git_sha / git_branch /
    version_updated_at must be rewritten rather than cached at creation.
    """
    machines_dir = corpus_root / "machines"
    machines_dir.mkdir(parents=True, exist_ok=True)
    path = machines_dir / f"{_safe_filename(hostname)}.json"

    # Only write if file doesn't exist (first-dictation-on-this-host)
    # OR if the cached info has changed.
    #
    # Parse failure and write failure are handled differently ON PURPOSE. Only
    # an UNPARSEABLE file falls through to regeneration; a failed write returns
    # having changed nothing. Regenerating stamps a fresh first_seen, so
    # letting a transient write error reach that path would silently destroy
    # the machine's true first_seen on the corpus.
    if path.exists():
        existing = None
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.debug("corpus: %s unparseable, regenerating: %s", path, e)
        if isinstance(existing, dict):
            try:
                # Preserve first_seen and every other existing field; update
                # last_seen and refresh the version provenance.
                existing["last_seen"] = datetime.now(timezone.utc).isoformat()
                existing.update(_version_fields())
                _atomic_write_json(path, existing)
            except Exception as e:
                logger.debug("corpus: could not update %s (left intact): %s", path, e)
            return

    info = _gather_machine_info()
    info["hostname"] = hostname
    info["last_seen"] = info["first_seen"]  # align on creation
    info.update(_version_fields())
    try:
        _atomic_write_json(path, info)
    except Exception as e:
        logger.debug("corpus: could not write %s: %s", path, e)


def _ensure_user_entry(corpus_root: Path, user_id: str, display_name: str, hostname: str) -> None:
    """Write user entry to users/<user_id>-<hostname>.json.

    Per-(user, hostname) files instead of a shared users.json — allows
    multiple users on multiple machines to coexist without write races.
    The merged view (unioned hostnames per user) is computed by
    load_merged_users() on demand.
    """
    if not user_id or user_id == "unknown":
        return
    users_dir = corpus_root / "users"
    users_dir.mkdir(parents=True, exist_ok=True)
    path = users_dir / f"{_safe_filename(user_id)}-{_safe_filename(hostname)}.json"

    now = datetime.now(timezone.utc).isoformat()
    entry = {}
    if path.exists():
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            entry = {}
    if "first_seen" not in entry:
        entry["first_seen"] = now
    entry["last_seen"] = now
    entry["user_id"] = user_id
    entry["display_name"] = display_name or entry.get("display_name", user_id)
    entry["hostname"] = hostname
    try:
        path.write_text(json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.debug("corpus: could not write %s: %s", path, e)


def _safe_filename(s: str) -> str:
    """Sanitize a hostname/user_id for use as a filename."""
    return re.sub(r'[^A-Za-z0-9._-]', '_', s)


def _atomic_write_json(path: Path, data: dict) -> None:
    """Write JSON via temp file + os.replace — the original is never truncated.

    machines/<hostname>.json is written from a daemon thread, and a daemon
    thread can be hard-killed mid-write at interpreter exit. A truncated file
    fails to parse on the next startup, which lands in the corrupt-file
    fallback that regenerates the entry from scratch — permanently losing the
    true first_seen value and replaces it with "now". The corpus is append-only
    history; silently rewriting its origin date is exactly the kind of loss it
    exists to prevent.

    os.replace is atomic on Windows for same-volume renames, so the file on
    disk is always either the complete old JSON or the complete new JSON.
    """
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())  # durability before the rename, not after
        os.replace(tmp, path)
    finally:
        # Reached with tmp still present only if the write or replace failed;
        # after a successful replace there is nothing left to clean up.
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Merged views — read-time aggregation, no write conflicts possible
# ---------------------------------------------------------------------------

def load_merged_machines(corpus_root: str | Path) -> dict:
    """Walk machines/ and return merged dict {hostname: info}.

    Uses per-machine JSON files (written by this machine only) so there are no
    synchronized-storage write races. Falls back to legacy machines.json
    at the corpus root if present.
    """
    root = Path(corpus_root).expanduser()
    merged = {}

    # New per-machine files
    machines_dir = root / "machines"
    if machines_dir.is_dir():
        for f in machines_dir.glob("*.json"):
            try:
                entry = json.loads(f.read_text(encoding="utf-8"))
                hostname = entry.get("hostname") or f.stem
                merged[hostname] = entry
            except Exception:
                continue

    # Backward-compat: legacy single-file machines.json
    legacy = root / "machines.json"
    if legacy.exists():
        try:
            legacy_data = json.loads(legacy.read_text(encoding="utf-8"))
            for hostname, info in legacy_data.items():
                if hostname not in merged:
                    merged[hostname] = info
        except Exception:
            pass

    return merged


def load_merged_users(corpus_root: str | Path) -> dict:
    """Walk users/ and return merged dict {user_id: {..., hostnames: [...]}}.

    Union of hostnames per user_id across all per-machine user files.
    Falls back to legacy users.json at the corpus root if present.
    """
    root = Path(corpus_root).expanduser()
    merged = {}

    users_dir = root / "users"
    if users_dir.is_dir():
        for f in users_dir.glob("*.json"):
            try:
                entry = json.loads(f.read_text(encoding="utf-8"))
                uid = entry.get("user_id")
                if not uid:
                    continue
                current = merged.setdefault(uid, {
                    "user_id": uid,
                    "display_name": entry.get("display_name", uid),
                    "first_seen": entry.get("first_seen"),
                    "last_seen": entry.get("last_seen"),
                    "hostnames": set(),
                })
                current["hostnames"].add(entry.get("hostname", ""))
                if entry.get("first_seen") and (current["first_seen"] is None
                        or entry["first_seen"] < current["first_seen"]):
                    current["first_seen"] = entry["first_seen"]
                if entry.get("last_seen") and (current["last_seen"] is None
                        or entry["last_seen"] > current["last_seen"]):
                    current["last_seen"] = entry["last_seen"]
                if entry.get("display_name"):
                    current["display_name"] = entry["display_name"]
            except Exception:
                continue

    # Finalize: convert hostname sets to sorted lists
    for uid, info in merged.items():
        info["hostnames"] = sorted(h for h in info["hostnames"] if h)

    # Backward-compat: legacy single-file users.json
    legacy = root / "users.json"
    if legacy.exists():
        try:
            legacy_data = json.loads(legacy.read_text(encoding="utf-8"))
            for uid, info in legacy_data.items():
                if uid not in merged:
                    merged[uid] = info
                else:
                    # Merge hostnames
                    hosts = set(merged[uid].get("hostnames", []))
                    hosts.update(info.get("hostnames", []))
                    merged[uid]["hostnames"] = sorted(hosts)
        except Exception:
            pass

    return merged


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def register_machine(corpus_root: str | Path) -> bool:
    """Refresh machines/<hostname>.json at app startup (#113). Returns True if written.

    save_dictation() already registers the machine, but only once a dictation
    happens — so a machine that is restarted onto new code and then sits idle
    keeps advertising the previous version. Registering at startup makes the
    corpus tell the truth about what each machine is *running*, not what it
    last dictated with.

    Deliberately does NOT create the corpus root. save_dictation may create it
    (a dictation is real data that must not be dropped), but startup
    registration is bookkeeping: if the configured path does not exist, the
    default `~/wiska-corpus` may be wrong or unavailable for this machine,
    and materialising an empty decoy corpus tree there would be worse than
    recording nothing.

    Strictly additive; never raises. Call it off the main thread: it touches
    a possibly-cold synchronized storage path and _gather_machine_info() imports psutil and
    onnxruntime, which are not startup-path-cheap.
    """
    try:
        root = Path(corpus_root).expanduser()
        if not root.is_dir():
            logger.debug("corpus: skipping machine registration, no corpus root at %s", root)
            return False
        _ensure_machine_entry(root.resolve(), socket.gethostname())
        return True
    except Exception as e:
        logger.debug("corpus: machine registration failed (non-fatal): %s", e)
        return False


def save_dictation(corpus_root: str, record: DictationRecord,
                   git_commit: str = "") -> str | None:
    """Write audio + sidecar JSON. Returns path to audio file, or None on failure.

    Fully wrapped — any exception is caught and logged; never raises.
    """
    global _dictation_seq, _last_dictation_ts
    try:
        corpus_root_path = Path(corpus_root).expanduser().resolve()
        corpus_root_path.mkdir(parents=True, exist_ok=True)

        hostname = socket.gethostname()
        _ensure_machine_entry(corpus_root_path, hostname)
        _ensure_user_entry(corpus_root_path, record.user_id, record.user_display_name, hostname)

        # Schema version marker file
        sv_path = corpus_root_path / "schema_version.txt"
        if not sv_path.exists():
            try:
                sv_path.write_text(SCHEMA_VERSION + "\n", encoding="utf-8")
            except Exception:
                pass

        # Timestamp-based filename (colons -> dashes for Windows compatibility)
        now = datetime.now(timezone.utc)
        ts_file = now.strftime("%Y-%m-%dT%H-%M-%S")
        audio_dir = corpus_root_path / "audio" / hostname
        audio_dir.mkdir(parents=True, exist_ok=True)
        wav_path = audio_dir / f"{ts_file}.wav"
        json_path = audio_dir / f"{ts_file}.json"

        # ---- write audio ----
        try:
            import wave
            audio_int16 = record.audio
            if audio_int16.dtype != np.int16:
                audio_int16 = (record.audio * 32767).clip(-32768, 32767).astype(np.int16)
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(record.sample_rate)
                wf.writeframes(audio_int16.tobytes())
        except Exception as e:
            logger.error("corpus: failed to write audio: %s", e)
            return None

        # ---- compute audio quality metrics ----
        rms = _rms_dbfs(record.audio)
        peak = _peak_dbfs(record.audio)
        clipped = _clipped_samples(record.audio)
        snr, noise_floor = _estimate_snr_db(record.audio, record.sample_rate)
        lead, trail = _leading_trailing_silence(record.audio, record.sample_rate)
        audio_hash = _sha256_bytes(wav_path.read_bytes())

        # ---- text analysis ----
        final_text = record.pipeline_final or ""
        num_fillers = _count_fillers(record.parakeet_raw)
        wpm = _wpm(final_text, record.duration_s)
        detected_lang = _detect_language(final_text) or record.dictation_detected_lang

        # ---- context dedup ----
        context_id, context_file_rel = _save_context_file(corpus_root_path, record.context_text)

        # ---- thread tracking ----
        thread_id = _thread_id_from_subject(record.email_subject)
        chain_position = _next_thread_position(corpus_root_path, thread_id)

        # ---- session tracking ----
        session_id = _ensure_session()
        _dictation_seq += 1
        seconds_since_startup = time.time() - (_session_start_ts or time.time())
        seconds_since_prev = (time.time() - _last_dictation_ts) if _last_dictation_ts else None
        _last_dictation_ts = time.time()

        # ---- assemble sidecar ----
        power = _get_power_state()
        sidecar = {
            "schema_version": SCHEMA_VERSION,
            "consent_scope": "personal_benchmark_only",
            "timestamp": now.isoformat(),
            "audio_sha256": audio_hash,

            "user": {
                "id": record.user_id,
                "display_name": record.user_display_name,
            },

            "machine": {
                "hostname": hostname,
                "wiska_version": _safe_version(),
                "localwisper_version": _safe_version(),
                "git_commit": git_commit,
                "on_battery": power["on_battery"],
                "cpu_temp_c": power["cpu_temp_c"],
                "thermal_throttle": power["thermal_throttle"],
            },

            "session": {
                "session_id": session_id,
                "dictation_seq": _dictation_seq,
                "seconds_since_app_startup": round(seconds_since_startup, 2),
                "seconds_since_prev_dictation": round(seconds_since_prev, 2) if seconds_since_prev else None,
            },

            "trigger": {
                "hotkey": record.hotkey,
                "edit_mode": record.edit_mode,
                "selected_text_length": len(record.selected_text),
            },

            "audio": {
                "duration_s": round(record.duration_s, 3),
                "sample_rate": record.sample_rate,
                "native_sample_rate": record.native_sample_rate or record.sample_rate,
                "was_resampled": record.was_resampled,
                "channels": 1,
                "rms_dbfs": None if np.isnan(rms) else round(rms, 2),
                "peak_dbfs": None if np.isnan(peak) else round(peak, 2),
                "snr_db": None if np.isnan(snr) else round(snr, 2),
                "noise_floor_dbfs": None if np.isnan(noise_floor) else round(noise_floor, 2),
                "clipped_samples": clipped,
                "leading_silence_s": None if np.isnan(lead) else round(lead, 3),
                "trailing_silence_s": None if np.isnan(trail) else round(trail, 3),
                "microphone_device": record.microphone_device,
                "quality_warning": classify_audio_quality(None if np.isnan(rms) else rms),
            },

            "backend": {
                "name": record.backend_name,
                **record.backend_config,
            },

            "smart_cleanup": {
                "enabled": record.smart_cleanup_enabled,
                "model": record.backend_config.get("cleanup_model") if record.smart_cleanup_enabled else None,
                "output": record.smart_cleanup_output,
                "outcome": record.smart_cleanup_outcome,    # accepted | rejected_*
            },

            "timing_ms": {
                "context_read": round(record.t_context_read_ms, 1),
                "transcription": round(record.t_transcription_ms, 1),
                "fuzzy": round(record.t_fuzzy_ms, 1),
                "cleanup": round(record.t_cleanup_ms, 1),
                "paste": round(record.t_paste_ms, 1),
                "end_to_end": round(record.t_end_to_end_ms, 1),
            },

            "email": {
                "sender_name": record.email_sender_name,
                "sender_address": record.email_sender_address,
                "subject": record.email_subject,
                "recipient_count": len(record.email_recipients),
                "recipient_addresses": record.email_recipients,
                "message_id": record.email_message_id,
                "in_reply_to_message_id": record.email_in_reply_to,
                "references": record.email_references,
                "conversation_id": record.email_conversation_id,
                "conversation_topic": record.email_conversation_topic,
                "is_reply_draft": record.email_is_reply_draft,
                "outlook_source": record.email_outlook_source,
                "thread_id": thread_id,
                "chain_position": chain_position,
                "prior_user_dictations_in_thread": chain_position - 1,
                "full_email_body_sha256": _sha256_text(record.context_text) if record.context_text else "",
                "full_email_body_chars": len(record.context_text),
            },

            "context": {
                "source": record.context_source,
                "read_success": bool(record.context_text),
                "length_chars": len(record.context_text),
                "num_proper_nouns": len(record.context_proper_nouns),
                "context_id": context_id,
                "context_file": context_file_rel,
                "mode_rule_applied": record.mode_rule_applied,
                "context_style": record.dictation_context_style,  # #13
                "process_name": record.process_name,     # e.g. "OUTLOOK.EXE", "WINWORD.EXE", "slack.exe"
                "window_title": record.window_title,
                "mode": record.mode,                      # resolved mode: "email", "code", "notes", "dictation"
            },

            "languages": {
                "email_language": record.email_language,
                "dictation_expected": record.dictation_expected_lang,
                "context_detected": record.dictation_context_lang,   # #13
                "dictation_detected": detected_lang or "",
                "code_switch_detected": False,
                "per_segment_languages": [],
            },

            "pipeline_outputs": {
                "parakeet_raw": record.parakeet_raw,
                "fuzzy_corrected": record.fuzzy_corrected,
                "smart_cleanup": record.smart_cleanup_output,
                "pipeline_final": record.pipeline_final,
            },

            "corrections": {
                "fuzzy": record.fuzzy_corrections,
                "cleanup_diff": None,
                "harness": {
                    "candidates": record.harness_candidates,
                    "reverted": (record.harness_report or {}).get("reverted", []),
                    "backfilled": (record.harness_report or {}).get("backfilled", []),
                    "approved_applied": (record.harness_report or {}).get(
                        "approved_applied", []),
                },
            },

            "decoder_confidence": {
                "avg_logprob": record.avg_logprob,
                "no_speech_prob": record.no_speech_prob,
                "compression_ratio": record.compression_ratio,
            },

            "delivery": {
                "wpm": round(wpm, 1) if wpm else None,
                "num_fillers": num_fillers,
                "num_restarts": 0,
                "num_repetitions": 0,
                "char_count": _char_count(final_text),
                "word_count": _word_count(final_text),
                "oov_count": None,
            },

            "post_edit": {
                "tracking_enabled": False,
                "sent_email_log": None,
                "chars_typed_60s": None,
                "final_vs_pasted_levenshtein": None,
            },

            "reference": None,
            "verified": False,
            "proper_nouns_expected": record.context_proper_nouns,
        }

        try:
            sidecar_text = json.dumps(sidecar, ensure_ascii=False, indent=2)
            json_path.write_text(sidecar_text, encoding="utf-8")
            # Verify the write actually landed — catches cases where the OS
            # silently truncates (disk full, sync conflict, antivirus
            # quarantine). The result_thread integrity check will catch this
            # too, but logging it here with the expected size makes the
            # post-mortem easier.
            try:
                written = json_path.stat().st_size
                expected = len(sidecar_text.encode("utf-8"))
                if written < expected * 0.9:  # allow ~10% BOM/newline wiggle
                    logger.error(
                        "corpus: sidecar write looks truncated: wrote %d bytes, "
                        "expected ~%d", written, expected,
                    )
            except Exception:
                pass
        except Exception as e:
            logger.error("corpus: failed to write sidecar: %s", e)
            return str(wav_path)

        # Update thread chain
        sidecar_rel = f"audio/{hostname}/{ts_file}.json"
        try:
            _update_thread(corpus_root_path, thread_id, sidecar_rel, record,
                           record.email_message_id, chain_position)
        except Exception as e:
            logger.debug("corpus: thread update failed (non-fatal): %s", e)

        logger.info("corpus: saved dictation (%s, %.2fs, %d bytes sidecar)",
                    detected_lang or "?", record.duration_s, len(json.dumps(sidecar)))
        return str(wav_path)

    except Exception as e:
        logger.error("corpus: save_dictation failed: %s", e, exc_info=True)
        return None


def _get_git_commit(repo_root: str = None) -> str:
    """Best-effort SHORT git commit hash for the sidecar's git_commit field.

    Prefers version_info.get_git_sha() (#113) so git_commit can never disagree
    with the git_sha recorded in machines/<hostname>.json — and because the
    file reader below silently returns "" in a linked worktree, where .git is
    a FILE pointing elsewhere rather than a directory.

    Falls back to reading .git/HEAD directly: pure file I/O, no subprocess,
    which is what this did before and still covers the case where git itself
    is unavailable. Returns empty string if everything fails.

    NOTE: this is not on the synchronous startup path — corpus_logger is
    imported lazily (result_thread's corpus block, main.py's background
    provenance thread), never at main.py import time.
    """
    if repo_root is None:
        try:
            sha = get_git_sha()
            if sha:
                return sha[:7]
        except Exception:
            pass
    try:
        root = repo_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        head_path = os.path.join(root, ".git", "HEAD")
        if not os.path.exists(head_path):
            return ""
        with open(head_path, "r", encoding="utf-8") as f:
            head = f.read().strip()
        if head.startswith("ref:"):
            ref = head.split(" ", 1)[1].strip()
            ref_path = os.path.join(root, ".git", ref)
            if os.path.exists(ref_path):
                with open(ref_path, "r", encoding="utf-8") as f:
                    return f.read().strip()[:7]
            # packed-refs fallback
            packed = os.path.join(root, ".git", "packed-refs")
            if os.path.exists(packed):
                with open(packed, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip().endswith(" " + ref):
                            return line.split(" ", 1)[0][:7]
        else:
            # detached HEAD — HEAD is the commit hash itself
            return head[:7]
    except Exception:
        pass
    return ""


# Cache git commit at module load
GIT_COMMIT = _get_git_commit()
