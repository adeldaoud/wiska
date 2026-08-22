"""Outlook ItemSend event monitor — captures the final body of sent emails
and correlates with recent dictations.

When a user sends an email, Outlook fires the Application.ItemSend event
with the MailItem about to be sent. We read the final body, compare against
recent dictation pastes to the same conversation, and write a sent_emails/
record that can be cross-referenced with the contributing dictation sidecars.

This runs in a background thread spawned at Wiska startup. All failures
are caught — if COM events fail, dictation itself is unaffected.
"""

import hashlib
import json
import logging
import re
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("wiska")

# In-memory ring buffer of recent pastes — (timestamp, thread_id, pasted_text, sidecar_path)
_recent_pastes: deque = deque(maxlen=50)
_pastes_lock = threading.Lock()
_monitor_thread: threading.Thread | None = None
_pump_stop = threading.Event()

CORRELATION_WINDOW_S = 3600  # 60 min — pastes older than this can't correlate to a send


def record_paste(thread_id: str, pasted_text: str, sidecar_rel_path: str) -> None:
    """Called by result_thread.py right after a dictation is pasted.
    Adds to the correlation buffer."""
    with _pastes_lock:
        _recent_pastes.append({
            "ts": time.time(),
            "thread_id": thread_id,
            "pasted_text": pasted_text,
            "sidecar_rel_path": sidecar_rel_path,
        })


def _thread_id_from_subject(subject: str) -> str:
    if not subject:
        return "t_nothread"
    normalized = re.sub(r'^(\s*(re|fw|fwd|sv|vs|svar)\s*:\s*)+', '', subject, flags=re.IGNORECASE).strip()
    h = hashlib.sha256(normalized.lower().encode('utf-8')).hexdigest()[:8]
    return f"t_{h}"


def _strip_quoted_history(body: str) -> str:
    """Best-effort removal of quoted reply history — returns just the new text the user wrote.

    Splits on common Outlook markers. Imperfect but good enough for diff purposes.
    """
    if not body:
        return ""
    markers = [
        r'\n_+\nFrom:',
        r'\nFrom:\s',
        r'\nOn .+ wrote:',
        r'\nDen .+ skrev',                    # Swedish Outlook (email)
        r'\n-----Original Message-----',
        r'\n-----Original Appointment-----',  # calendar-invite reply
        r'\n-----Ursprungligt meddelande-----',  # Swedish Outlook
        r'\n-----Ursprunglig mötesinbjudan-----',  # Swedish calendar invite
        r'\n_{20,}',                          # Outlook horizontal rule separator
    ]
    earliest = len(body)
    for m in markers:
        match = re.search(m, body)
        if match and match.start() < earliest:
            earliest = match.start()
    return body[:earliest].rstrip()


def _simple_diff_summary(pasted: str, final: str) -> dict:
    """Rough char-level diff statistics. Not linguistically precise but cheap."""
    if not pasted and not final:
        return {"char_insertions": 0, "char_deletions": 0, "levenshtein": 0}
    try:
        from rapidfuzz.distance import Levenshtein
        dist = Levenshtein.distance(pasted, final)
    except Exception:
        dist = abs(len(final) - len(pasted))
    return {
        "char_insertions": max(0, len(final) - len(pasted)),
        "char_deletions": max(0, len(pasted) - len(final)),
        "levenshtein": dist,
        "pasted_chars": len(pasted),
        "final_chars": len(final),
    }


# Issue #38 — outcome-classification thresholds for a single paste vs. final body.
# Tuned conservatively; adjust if the labels start looking systematically wrong.
_OUTCOME_KEPT_EDITED   = 70   # >= this: clearly same content, user edited
_OUTCOME_KEPT_PARTIAL  = 40   # >= this: at least a chunk survived


def _classify_outcome(pasted: str, user_wrote: str) -> dict:
    """Decide how a single pasted dictation fared in the final email body.

    Uses rapidfuzz.fuzz.partial_ratio, which finds the best-matching *substring*
    of user_wrote against pasted. That's what we want — a dictation dropped into
    a longer reply should still score high as long as that chunk survived.

    Returns a dict with:
      outcome:           kept_verbatim | kept_with_edits | kept_partial | discarded
      match_confidence:  0-100 (partial_ratio, higher = more preserved)
      matched_slice:     the substring of user_wrote rapidfuzz aligned with the paste
      diff_relative_to_match: simple_diff_summary(pasted, matched_slice)

    Fails soft: on any error returns outcome=unknown with confidence -1.
    """
    if not pasted:
        return {
            "outcome": "empty_paste",
            "match_confidence": 0.0,
            "matched_slice": "",
            "diff_relative_to_match": _simple_diff_summary("", ""),
        }
    if not user_wrote:
        return {
            "outcome": "discarded",
            "match_confidence": 0.0,
            "matched_slice": "",
            "diff_relative_to_match": _simple_diff_summary(pasted, ""),
        }
    try:
        from rapidfuzz import fuzz
        score = float(fuzz.partial_ratio(pasted, user_wrote))
        # partial_ratio_alignment gives us the window of user_wrote that
        # rapidfuzz picked as the best match — useful for inspecting edits.
        matched_slice = ""
        try:
            align = fuzz.partial_ratio_alignment(pasted, user_wrote)
            if align is not None:
                matched_slice = user_wrote[align.dest_start:align.dest_end]
        except Exception:
            pass
    except Exception as e:
        logger.debug("corpus: outcome classification failed: %s", e)
        return {
            "outcome": "unknown",
            "match_confidence": -1.0,
            "matched_slice": "",
            "diff_relative_to_match": _simple_diff_summary(pasted, user_wrote),
        }

    # "Verbatim" is an equality claim, not a fuzzy-similarity band. A
    # one-letter proper-name repair can score 99% in a long dictation while
    # being exactly the edit this metric exists to reveal (Zeo -> Zio).
    normalize = lambda value: (value or "").replace("\r\n", "\n").strip()
    if matched_slice and normalize(pasted) == normalize(matched_slice):
        outcome = "kept_verbatim"
    elif score >= _OUTCOME_KEPT_EDITED:
        outcome = "kept_with_edits"
    elif score >= _OUTCOME_KEPT_PARTIAL:
        outcome = "kept_partial"
    else:
        outcome = "discarded"

    return {
        "outcome": outcome,
        "match_confidence": round(score, 2),
        "matched_slice": matched_slice,
        "diff_relative_to_match": _simple_diff_summary(pasted, matched_slice or ""),
    }


def _count_outcomes(contributing_dictations: list) -> dict:
    """Roll up per-paste outcomes into counts for the top-level record."""
    counts = {"kept_verbatim": 0, "kept_with_edits": 0, "kept_partial": 0,
              "discarded": 0, "empty_paste": 0, "unknown": 0}
    for cd in contributing_dictations:
        outcome = cd.get("outcome", "unknown")
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


@dataclass
class SendHandler:
    """COM event handler class for Outlook.Application ItemSend events."""
    corpus_root: Path

    def OnItemSend(self, Item, Cancel):
        try:
            self._on_item_send(Item)
        except Exception as e:
            logger.debug("OnItemSend: error (non-fatal): %s", e)
        # Never cancel the send — Cancel stays False

    def _on_item_send(self, item):
        # Pull basic fields
        subject = getattr(item, "Subject", "") or ""
        body = getattr(item, "Body", "") or ""
        thread_id = _thread_id_from_subject(subject)
        user_wrote = _strip_quoted_history(body)

        # Find contributing dictations from the recent-pastes buffer
        now = time.time()
        with _pastes_lock:
            candidates = [p for p in _recent_pastes
                          if p["thread_id"] == thread_id
                          and (now - p["ts"]) <= CORRELATION_WINDOW_S]

        # Sort by time — earliest first
        candidates.sort(key=lambda p: p["ts"])

        # Issue #38 — classify each paste individually so we know which
        # dictations were kept verbatim, edited, or discarded. Old behaviour
        # (combined_pasted vs user_wrote) hid the per-paste story.
        contributing_dictations = []
        for c in candidates:
            cls = _classify_outcome(c["pasted_text"], user_wrote)
            contributing_dictations.append({
                "sidecar_rel_path": c["sidecar_rel_path"],
                "pasted_text": c["pasted_text"],
                "paste_ts": c["ts"],
                "outcome": cls["outcome"],
                "match_confidence": cls["match_confidence"],
                "matched_slice": cls["matched_slice"],
                "diff_relative_to_match": cls["diff_relative_to_match"],
            })

        # Legacy/aggregate fields (kept for backwards compat with existing tooling)
        contributing_sidecars = [c["sidecar_rel_path"] for c in candidates]
        combined_pasted = "\n".join(c["pasted_text"] for c in candidates)
        diff = _simple_diff_summary(combined_pasted, user_wrote)

        # Collect recipients
        recipients = []
        try:
            for r in item.Recipients:
                try:
                    recipients.append({
                        "name": r.Name or "",
                        "address": r.Address or "",
                        "type": {1: "to", 2: "cc", 3: "bcc"}.get(r.Type, "to"),
                    })
                except Exception:
                    pass
        except Exception:
            pass

        message_id = ""
        try:
            message_id = item.PropertyAccessor.GetProperty(
                "http://schemas.microsoft.com/mapi/proptag/0x1035001E"  # PR_INTERNET_MESSAGE_ID
            ) or ""
        except Exception:
            pass

        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "hostname": socket.gethostname(),
            "thread_id": thread_id,
            "subject": subject,
            "message_id": message_id,
            "recipients": recipients,
            "final_body_chars": len(body),
            "user_wrote_chars": len(user_wrote),
            "final_body_sha256": hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest(),
            "user_wrote_sha256": hashlib.sha256(user_wrote.encode("utf-8", errors="replace")).hexdigest(),
            "user_wrote": user_wrote,
            # #38 — now a list of rich per-paste records. Tools that used to
            # read string sidecar paths should read item["sidecar_rel_path"].
            "contributing_dictations": contributing_dictations,
            "contributing_sidecars": contributing_sidecars,  # legacy flat list
            "pasted_vs_final_diff": diff,
            "num_contributing_dictations": len(contributing_dictations),
            "outcome_counts": _count_outcomes(contributing_dictations),
        }

        ts_file = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
        out_dir = self.corpus_root / "sent_emails"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{ts_file}.json"
        try:
            out_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info("corpus: captured sent email (%s, %d contributing dictations)",
                        thread_id, len(contributing_sidecars))
        except Exception as e:
            logger.debug("corpus: failed to write sent_email record: %s", e)

        # Back-reference: for each contributing sidecar, update post_edit with
        # sent_email_log + the outcome label for THIS paste specifically.
        rel_sent_path = f"sent_emails/{ts_file}.json"
        for cd in contributing_dictations:
            self._backref_sidecar(cd["sidecar_rel_path"], rel_sent_path, cd)

        # Phase 2 (#43): log correction events for the learned-vocabulary system.
        # Each contributing sidecar with non-empty corrections.fuzzy gets one
        # event line per correction, tagged with the outcome from this send.
        # Append-only, per-hostname file, <1ms. The consolidator (Phase 3)
        # reads these at startup to build the learned vocabulary.
        for cd in contributing_dictations:
            self._log_learned_events(cd["sidecar_rel_path"], cd)

        # Remove correlated pastes from buffer so they don't match future sends
        with _pastes_lock:
            for c in candidates:
                try:
                    _recent_pastes.remove(c)
                except ValueError:
                    pass

    def _backref_sidecar(self, sidecar_rel: str, sent_rel: str, classification: dict | None = None) -> None:
        try:
            sidecar_path = self.corpus_root / sidecar_rel
            if not sidecar_path.exists():
                return
            data = json.loads(sidecar_path.read_text(encoding="utf-8"))
            post_edit = data.setdefault("post_edit", {})
            post_edit["sent_email_log"] = sent_rel
            post_edit["tracking_enabled"] = True
            if classification:
                # #38 — stamp the per-paste outcome back onto the dictation's
                # own sidecar so each dictation carries its own verdict.
                post_edit["outcome"] = classification.get("outcome", "unknown")
                post_edit["match_confidence"] = classification.get("match_confidence")
                post_edit["matched_slice_chars"] = len(classification.get("matched_slice", "") or "")
                post_edit["diff_relative_to_match"] = classification.get("diff_relative_to_match")
            sidecar_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.debug("corpus: backref failed for %s: %s", sidecar_rel, e)

    def _log_learned_events(self, sidecar_rel: str, classification: dict) -> None:
        """Phase 2 (#43): append correction events to learned/corrections-<hostname>.jsonl.

        Reads the sidecar's corrections.fuzzy list and, for each correction,
        writes one JSON line recording the correction + the outcome from this
        sent email. The consolidator (Phase 3) reads these at startup.

        Append-only, per-hostname, <1ms per call. Failures are silent.
        """
        try:
            sidecar_path = self.corpus_root / sidecar_rel
            if not sidecar_path.exists():
                return
            data = json.loads(sidecar_path.read_text(encoding="utf-8"))
            corrections = data.get("corrections", {}).get("fuzzy", []) or []
            if not corrections:
                return

            outcome = classification.get("outcome", "unknown")
            match_confidence = classification.get("match_confidence", -1)
            decisive = outcome in ("kept_verbatim", "discarded")

            learned_dir = self.corpus_root / "learned"
            learned_dir.mkdir(parents=True, exist_ok=True)
            hostname = socket.gethostname()
            events_path = learned_dir / f"corrections-{hostname}.jsonl"

            lines = []
            for corr in corrections:
                if not isinstance(corr, (list, tuple)) or len(corr) < 3:
                    continue
                event = {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "sidecar_rel": sidecar_rel,
                    "original": corr[0],
                    "replacement": corr[1],
                    "score": int(corr[2]),
                    "outcome": outcome,
                    "match_confidence": round(float(match_confidence), 2),
                    "decisive": decisive,
                    "hostname": hostname,
                }
                lines.append(json.dumps(event, ensure_ascii=False))

            if lines:
                with open(events_path, "a", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
                logger.debug("corpus: logged %d learned events for %s", len(lines), sidecar_rel)
        except Exception as e:
            logger.debug("corpus: learned event log failed: %s", e)


def start_monitor(corpus_root: str) -> bool:
    """Start the Outlook event listener in a background thread.

    Returns True if started. Non-fatal if it fails — monitor is advisory.
    """
    global _monitor_thread
    if _monitor_thread is not None and _monitor_thread.is_alive():
        return True

    corpus_root_path = Path(corpus_root).expanduser().resolve()
    _pump_stop.clear()
    _monitor_thread = threading.Thread(
        target=_monitor_loop, args=(corpus_root_path,),
        name="outlook-send-monitor", daemon=True,
    )
    _monitor_thread.start()
    return True


def stop_monitor() -> None:
    _pump_stop.set()


# Liveness probe — public so the tray menu can read it
_attached_state: dict = {"attached": False, "last_check_ts": 0.0, "last_attached_ts": 0.0}
_force_probe = threading.Event()
# Optional callback fired when attached state transitions (False -> True or True -> False).
# Receives (new_attached_state: bool). Wired by main.py to a tray-notification.
_state_change_callback = None


def set_state_change_callback(cb) -> None:
    """Register a callback fired on attach/detach transitions.

    Used by main.py to surface state changes as tray notifications so the
    user can SEE when the monitor reattaches after Outlook restarts, instead
    of having to right-click the tray icon to check.
    """
    global _state_change_callback
    _state_change_callback = cb


def is_attached() -> bool:
    """Public accessor — is the send monitor currently attached to Outlook?"""
    return _attached_state.get("attached", False)


def attached_state() -> dict:
    """Snapshot of the monitor's attachment state, for tray UI."""
    return dict(_attached_state)


def _try_attach(corpus_root: Path):
    """Attempt to attach to a running Outlook. Returns the handler ref or None."""
    try:
        import win32com.client
        handler_cls = type("OutlookSendHandler", (object,), {
            "OnItemSend": lambda self, Item, Cancel: SendHandler(corpus_root)._on_item_send(Item)
        })
        outlook = win32com.client.DispatchWithEvents("Outlook.Application", handler_cls)
        return outlook
    except Exception as e:
        logger.debug("corpus: cannot attach to Outlook (%s) — will retry on next probe", e)
        return None


def _is_alive(outlook) -> bool:
    """Cheap COM liveness check — accessing .Version throws on dead reference."""
    if outlook is None:
        return False
    try:
        _ = outlook.Version
        return True
    except Exception:
        return False


def _monitor_loop(corpus_root: Path) -> None:
    """Runs in a dedicated thread with its own COM apartment.

    Does TWO things (event-driven, no wasteful polling):
    1. On startup, attach to Outlook if it's running.
    2. Pump COM messages continuously so OnItemSend fires when user hits Send.

    Reattach is now EVENT-DRIVEN via ensure_attached_for_dictation(),
    which is called from result_thread.py on each Outlook-context dictation.
    No more 60-second polling loop that wakes up every minute for nothing.
    """
    try:
        import pythoncom
        pythoncom.CoInitialize()
        try:
            # Initial attach
            outlook = _try_attach(corpus_root)
            if outlook is not None:
                _attached_state["attached"] = True
                _attached_state["last_attached_ts"] = time.time()
                _attached_state["corpus_root"] = str(corpus_root)
                _attached_state["outlook_ref"] = outlook
                logger.info("corpus: Outlook send monitor attached")
                if _state_change_callback:
                    try:
                        _state_change_callback(True)
                    except Exception as e:
                        logger.debug("state callback raised: %s", e)
            else:
                _attached_state["corpus_root"] = str(corpus_root)

            # Pump COM messages — this is all the loop does now.
            while not _pump_stop.is_set():
                pythoncom.PumpWaitingMessages()
                time.sleep(0.2)

            _attached_state["attached"] = False

        finally:
            pythoncom.CoUninitialize()
    except Exception as e:
        logger.warning("corpus: Outlook send monitor thread crashed: %s", e)
        _attached_state["attached"] = False


def ensure_attached_for_dictation() -> tuple[bool, str]:
    """Check attachment state and reattach if Outlook is reachable but we're not hooked.

    Called from result_thread.py on each Outlook-context dictation (event-driven).
    Returns (attached_after_check, reason) where reason is a short human-readable tag.

    This replaces the old 60-second polling loop. Reattach happens exactly when
    it matters (user is actually using Outlook) instead of every minute regardless.
    """
    current = _attached_state.get("outlook_ref")
    if _is_alive(current):
        _attached_state["attached"] = True
        _attached_state["last_check_ts"] = time.time()
        return True, "already_attached"

    # Dead or never-attached — try now
    was_attached = _attached_state.get("attached", False)
    corpus_root = _attached_state.get("corpus_root")
    if not corpus_root:
        return False, "no_corpus_root"

    from pathlib import Path as _P
    outlook = _try_attach(_P(corpus_root))
    if outlook is None:
        if was_attached:
            _attached_state["attached"] = False
            if _state_change_callback:
                try: _state_change_callback(False)
                except Exception: pass
        return False, "outlook_not_running_or_attach_failed"

    _attached_state["attached"] = True
    _attached_state["last_attached_ts"] = time.time()
    _attached_state["outlook_ref"] = outlook
    logger.info("corpus: Outlook send monitor reattached (dictation-triggered)")
    if not was_attached and _state_change_callback:
        try: _state_change_callback(True)
        except Exception: pass
    return True, "reattached_now"


def force_reattach() -> bool:
    """Public — trigger an immediate reattach (tray menu manual button)."""
    ok, _ = ensure_attached_for_dictation()
    return ok
