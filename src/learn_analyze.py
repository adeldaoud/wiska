"""Phase 1 of issue #43 — cross-machine learned vocabulary analysis.

Read-only tool that walks the configured corpus and answers:
"Which fuzzy corrections were right, and which were wrong?"

It does this by cross-referencing:
  1. Each sidecar's corrections.fuzzy audit trail (what the matcher changed)
  2. Each linked sent_email's user_wrote body (what the user actually sent)

For each correction, it computes whether the user kept or rejected it in the
final email (using the same _classify_outcome logic from outlook_send_monitor).

Outputs:
  - Ranked false-positive list (corrections the user consistently rejected)
  - Ranked true-positive list (corrections the user consistently kept)
  - Validation of static PROTECTED_WORDS against opt-in corpus data
  - Per-machine dataset stats
  - Coverage summary (how many corrections have outcome data vs. not)

This tool modifies NOTHING. It reads files and prints to stdout.

Usage:
    python src/learn_analyze.py
    python src/learn_analyze.py --corpus ~/wiska-corpus
    python src/learn_analyze.py --json   # output as JSON instead of markdown
"""

import argparse
import json
import logging
import sys
from collections import defaultdict
from pathlib import Path

# Add src/ to path so we can import from the main codebase
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

logger = logging.getLogger("learn_analyze")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _load_all_sidecars(corpus_root: Path) -> list[dict]:
    """Load every sidecar JSON from audio/<hostname>/*.json."""
    sidecars = []
    audio_dir = corpus_root / "audio"
    if not audio_dir.exists():
        return sidecars
    for json_path in sorted(audio_dir.rglob("*.json")):
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            # Attach metadata for later use
            data["_path"] = str(json_path)
            data["_rel"] = str(json_path.relative_to(corpus_root))
            data["_hostname"] = json_path.parent.name
            sidecars.append(data)
        except Exception as e:
            logger.debug("skip %s: %s", json_path, e)
    return sidecars


def _load_all_sent_emails(corpus_root: Path) -> dict[str, dict]:
    """Load every sent_email JSON. Returns {relative_path: data}."""
    sent = {}
    sent_dir = corpus_root / "sent_emails"
    if not sent_dir.exists():
        return sent
    for json_path in sorted(sent_dir.glob("*.json")):
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            rel = str(json_path.relative_to(corpus_root)).replace("\\", "/")
            sent[rel] = data
        except Exception as e:
            logger.debug("skip %s: %s", json_path, e)
    return sent


# ---------------------------------------------------------------------------
# Outcome computation (reuses _classify_outcome from outlook_send_monitor)
# ---------------------------------------------------------------------------

def _compute_outcome(pasted_text: str, user_wrote: str) -> dict:
    """Compute how a pasted dictation fared in the final email.

    Wraps outlook_send_monitor._classify_outcome but catches import
    failures gracefully (the analyze tool should work even if pywin32
    isn't installed — e.g. on Linux for analysis-only use).
    """
    try:
        from outlook_send_monitor import _classify_outcome
        return _classify_outcome(pasted_text, user_wrote)
    except ImportError:
        # Fallback: inline partial_ratio check
        try:
            from rapidfuzz import fuzz
            score = float(fuzz.partial_ratio(pasted_text, user_wrote))
            if score >= 95:
                outcome = "kept_verbatim"
            elif score >= 70:
                outcome = "kept_with_edits"
            elif score >= 40:
                outcome = "kept_partial"
            else:
                outcome = "discarded"
            return {"outcome": outcome, "match_confidence": score}
        except Exception:
            return {"outcome": "unknown", "match_confidence": -1}


def _is_decisive(outcome: str) -> bool:
    """Only kept_verbatim and discarded are unambiguous signals for learning."""
    return outcome in ("kept_verbatim", "discarded")


# ---------------------------------------------------------------------------
# Core analysis
# ---------------------------------------------------------------------------

def analyze_corpus(corpus_root: Path) -> dict:
    """Main analysis. Returns a structured report dict."""
    sidecars = _load_all_sidecars(corpus_root)
    sent_emails = _load_all_sent_emails(corpus_root)

    # Per-machine stats
    machines = defaultdict(lambda: {"sidecars": 0, "with_fuzzy": 0, "with_sent_link": 0})
    for sc in sidecars:
        h = sc["_hostname"]
        machines[h]["sidecars"] += 1

    # Collect every fuzzy correction event
    events = []  # list of {original, replacement, score, sidecar_rel, outcome, ...}

    for sc in sidecars:
        h = sc["_hostname"]
        corrections = []
        try:
            corrections = sc.get("corrections", {}).get("fuzzy", []) or []
        except Exception:
            pass

        if not corrections:
            continue

        machines[h]["with_fuzzy"] += 1

        # Get the pasted text for this dictation
        pasted = ""
        try:
            pasted = sc.get("pipeline_outputs", {}).get("pipeline_final", "") or ""
        except Exception:
            pass

        # Check for a linked sent_email
        sent_email_ref = None
        user_wrote = None
        try:
            pe = sc.get("post_edit") or {}
            sent_email_ref = pe.get("sent_email_log")
        except Exception:
            pass

        if sent_email_ref and sent_email_ref in sent_emails:
            machines[h]["with_sent_link"] += 1
            se = sent_emails[sent_email_ref]
            user_wrote = se.get("user_wrote", "")

        # Also try: if sidecar has no direct link, scan sent_emails for
        # contributing_dictations that reference this sidecar
        if user_wrote is None:
            sc_rel = sc.get("_rel", "").replace("\\", "/")
            for se_ref, se_data in sent_emails.items():
                cds = se_data.get("contributing_dictations", [])
                # Old format: list of string paths
                # New format: list of dicts with sidecar_rel_path
                for cd in cds:
                    cd_path = cd if isinstance(cd, str) else cd.get("sidecar_rel_path", "")
                    if cd_path and cd_path.replace("\\", "/") == sc_rel:
                        user_wrote = se_data.get("user_wrote", "")
                        sent_email_ref = se_ref
                        machines[h]["with_sent_link"] += 1
                        break
                if user_wrote is not None:
                    break

        # Compute outcome for the whole dictation (if we have sent_email data)
        dictation_outcome = None
        if user_wrote is not None and pasted:
            dictation_outcome = _compute_outcome(pasted, user_wrote)

        # Record each correction as an event
        for corr in corrections:
            if not isinstance(corr, (list, tuple)) or len(corr) < 3:
                continue
            original, replacement, score = corr[0], corr[1], corr[2]

            event = {
                "original": original,
                "replacement": replacement,
                "score": int(score),
                "sidecar_rel": sc.get("_rel", ""),
                "hostname": h,
                "timestamp": sc.get("timestamp", ""),
                "has_outcome": dictation_outcome is not None,
                "outcome": dictation_outcome.get("outcome") if dictation_outcome else None,
                "match_confidence": dictation_outcome.get("match_confidence") if dictation_outcome else None,
                "decisive": _is_decisive(dictation_outcome["outcome"]) if dictation_outcome else False,
            }
            events.append(event)

    # Aggregate per correction pair
    pair_stats = defaultdict(lambda: {
        "count": 0, "with_outcome": 0, "decisive": 0,
        "kept_verbatim": 0, "discarded": 0,
        "kept_with_edits": 0, "kept_partial": 0,
        "scores": [], "examples": [],
    })

    for ev in events:
        key = (ev["original"].lower(), ev["replacement"])
        ps = pair_stats[key]
        ps["count"] += 1
        ps["scores"].append(ev["score"])
        if ev["has_outcome"]:
            ps["with_outcome"] += 1
            outcome = ev["outcome"]
            if outcome in ps:
                ps[outcome] += 1
            if ev["decisive"]:
                ps["decisive"] += 1
        if len(ps["examples"]) < 3:
            ps["examples"].append(ev["sidecar_rel"])

    # Validate static PROTECTED_WORDS
    try:
        from vocabulary_matcher import PROTECTED_WORDS
    except ImportError:
        PROTECTED_WORDS = set()

    protected_hits = set()
    protected_misses = set()
    for ev in events:
        if ev["original"].lower() in PROTECTED_WORDS:
            protected_hits.add(ev["original"].lower())
    for w in PROTECTED_WORDS:
        if w not in protected_hits:
            protected_misses.add(w)

    # Unprotected words that SHOULD be protected (corrections that were rejected)
    should_protect = []
    for (orig, repl), ps in sorted(pair_stats.items(), key=lambda x: -x[1]["decisive"]):
        if ps["decisive"] > 0 and ps["discarded"] > 0:
            rejection_rate = ps["discarded"] / ps["decisive"]
            if rejection_rate >= 0.7 and orig not in PROTECTED_WORDS:
                should_protect.append({
                    "word": orig,
                    "corrected_to": repl,
                    "rejection_rate": round(rejection_rate, 2),
                    "n_decisive": ps["decisive"],
                    "n_total": ps["count"],
                })

    # Build report
    report = {
        "corpus_root": str(corpus_root),
        "total_sidecars": len(sidecars),
        "total_sent_emails": len(sent_emails),
        "total_correction_events": len(events),
        "events_with_outcome": sum(1 for e in events if e["has_outcome"]),
        "events_decisive": sum(1 for e in events if e["decisive"]),
        "machines": dict(machines),
        "pair_stats": {
            f"{orig} -> {repl}": {
                "count": ps["count"],
                "with_outcome": ps["with_outcome"],
                "decisive": ps["decisive"],
                "kept_verbatim": ps["kept_verbatim"],
                "discarded": ps["discarded"],
                "kept_with_edits": ps["kept_with_edits"],
                "kept_partial": ps["kept_partial"],
                "avg_score": round(sum(ps["scores"]) / len(ps["scores"]), 1) if ps["scores"] else 0,
                "examples": ps["examples"],
            }
            for (orig, repl), ps in sorted(pair_stats.items(), key=lambda x: -x[1]["count"])
        },
        "protected_words": {
            "total_static": len(PROTECTED_WORDS),
            "seen_in_corpus": sorted(protected_hits),
            "never_seen": len(protected_misses),
        },
        "should_protect": should_protect,
    }

    return report


# ---------------------------------------------------------------------------
# Phase 3 — Consolidator: build learned vocabulary from event logs
# ---------------------------------------------------------------------------

# Safety thresholds for promoting events into learned vocabulary.
MIN_DECISIVE_SAMPLES = 3       # need at least this many decisive outcomes
MIN_REJECTION_RATE = 0.70      # protect if rejected >= 70% of decisive outcomes
MIN_KEPT_RATE = 0.85           # reinforce if kept >= 85% of decisive outcomes


def _load_all_events(corpus_root: Path) -> list[dict]:
    """Read all learned/corrections-*.jsonl files from any host."""
    events = []
    learned_dir = corpus_root / "learned"
    if not learned_dir.exists():
        return events
    for jsonl_path in sorted(learned_dir.glob("corrections-*.jsonl")):
        try:
            for line in jsonl_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        except Exception as e:
            logger.debug("skip %s: %s", jsonl_path, e)
    return events


def consolidate(corpus_root: Path, user_id: str) -> dict:
    """Phase 3: read all correction events, aggregate, write vocabulary file.

    Returns the consolidated vocabulary dict. Also writes it to
    learned/vocabulary-<user_id>.json so the matcher can read it at startup.
    """
    events = _load_all_events(corpus_root)

    # Aggregate per (original_lower, replacement) pair
    pair_agg = defaultdict(lambda: {
        "count": 0, "decisive": 0,
        "kept_verbatim": 0, "discarded": 0,
        "hostnames": set(), "first_seen": None, "last_seen": None,
    })

    for ev in events:
        original = ev.get("original", "").lower()
        replacement = ev.get("replacement", "")
        if not original or not replacement:
            continue

        key = (original, replacement)
        agg = pair_agg[key]
        agg["count"] += 1
        agg["hostnames"].add(ev.get("hostname", "unknown"))

        ts = ev.get("ts", "")
        if not agg["first_seen"] or ts < agg["first_seen"]:
            agg["first_seen"] = ts
        if not agg["last_seen"] or ts > agg["last_seen"]:
            agg["last_seen"] = ts

        outcome = ev.get("outcome", "")
        if ev.get("decisive"):
            agg["decisive"] += 1
            if outcome == "kept_verbatim":
                agg["kept_verbatim"] += 1
            elif outcome == "discarded":
                agg["discarded"] += 1

    # Derive learned vocabulary
    learned_protected = []
    reinforced = []
    blocklist_pairs = []

    for (orig, repl), agg in pair_agg.items():
        if agg["decisive"] < MIN_DECISIVE_SAMPLES:
            continue

        rejection_rate = agg["discarded"] / agg["decisive"]
        kept_rate = agg["kept_verbatim"] / agg["decisive"]

        if rejection_rate >= MIN_REJECTION_RATE:
            learned_protected.append({
                "word": orig,
                "rejection_rate": round(rejection_rate, 2),
                "n_samples": agg["decisive"],
                "n_machines": len(agg["hostnames"]),
                "first_seen": agg["first_seen"],
            })
            blocklist_pairs.append({
                "original": orig,
                "replacement": repl,
                "rejection_rate": round(rejection_rate, 2),
                "n_samples": agg["decisive"],
            })
        elif kept_rate >= MIN_KEPT_RATE:
            reinforced.append({
                "word": repl,
                "kept_rate": round(kept_rate, 2),
                "n_samples": agg["decisive"],
                "n_machines": len(agg["hostnames"]),
                "first_seen": agg["first_seen"],
            })

    vocabulary = {
        "schema_version": "1.0.0",
        "user_id": user_id,
        "computed_at": datetime.now(timezone.utc).isoformat(),
        "computed_from_n_events": len(events),
        "computed_from_n_machines": len({ev.get("hostname") for ev in events} - {None}),
        "learned_protected_words": learned_protected,
        "reinforced_vocabulary": reinforced,
        "blocklist_pairs": blocklist_pairs,
    }

    # Write to disk
    try:
        learned_dir = corpus_root / "learned"
        learned_dir.mkdir(parents=True, exist_ok=True)
        # Write per-hostname to prevent synchronization conflicts when multiple
        # machines consolidate simultaneously. The matcher reads ALL
        # vocabulary-<user_id>-*.json files and merges them.
        import socket
        hostname = socket.gethostname()
        out_path = learned_dir / f"vocabulary-{user_id}-{hostname}.json"
        out_path.write_text(
            json.dumps(vocabulary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info("learned: wrote vocabulary (%d protected, %d reinforced, %d blocklist)",
                    len(learned_protected), len(reinforced), len(blocklist_pairs))
    except Exception as e:
        logger.warning("learned: failed to write vocabulary: %s", e)

    return vocabulary


def load_learned_vocabulary(corpus_root: str | Path, user_id: str) -> dict | None:
    """Load and merge all vocabulary files for a user across machines.

    Reads all vocabulary-<user_id>-*.json files (per-hostname) and merges
    their learned entries. This prevents sync-provider conflicts while giving
    each machine access to all machines' learnings.
    """
    try:
        learned_dir = Path(corpus_root).expanduser().resolve() / "learned"
        if not learned_dir.exists():
            return None

        # Read all per-hostname vocab files + the legacy single file
        merged = {
            "learned_protected_words": [],
            "reinforced_vocabulary": [],
            "blocklist_pairs": [],
        }
        found = False
        for pattern in [f"vocabulary-{user_id}-*.json", f"vocabulary-{user_id}.json"]:
            for path in learned_dir.glob(pattern):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    merged["learned_protected_words"].extend(data.get("learned_protected_words", []))
                    merged["reinforced_vocabulary"].extend(data.get("reinforced_vocabulary", []))
                    merged["blocklist_pairs"].extend(data.get("blocklist_pairs", []))
                    found = True
                except Exception:
                    pass

        if not found:
            return None

        # Deduplicate by word
        seen_protected = set()
        deduped_protected = []
        for entry in merged["learned_protected_words"]:
            w = entry.get("word", "")
            if w and w not in seen_protected:
                seen_protected.add(w)
                deduped_protected.append(entry)
        merged["learned_protected_words"] = deduped_protected

        return merged
    except Exception as e:
        logger.debug("learned: could not load vocabulary: %s", e)
    return None


# Need datetime for consolidate() timestamps
from datetime import datetime, timezone


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------

def _print_markdown(report: dict):
    """Print a human-readable markdown report to stdout."""
    print("# Fuzzy Correction Analysis (Phase 1 — #43)")
    print()

    print("## Corpus overview")
    print()
    print(f"- **Sidecars:** {report['total_sidecars']}")
    print(f"- **Sent emails:** {report['total_sent_emails']}")
    print(f"- **Correction events:** {report['total_correction_events']}")
    print(f"- **With outcome data:** {report['events_with_outcome']}"
          f" ({report['events_decisive']} decisive)")
    print()

    print("## Per-machine stats")
    print()
    print("| Machine | Sidecars | With fuzzy corrections | Linked to sent email |")
    print("|---|---|---|---|")
    for host, stats in report["machines"].items():
        print(f"| {host} | {stats['sidecars']} | {stats['with_fuzzy']} | {stats['with_sent_link']} |")
    print()

    print("## All correction pairs")
    print()
    print("| Original | Corrected to | Count | With outcome | Kept | Discarded | Avg score |")
    print("|---|---|---|---|---|---|---|")
    for pair_label, ps in report["pair_stats"].items():
        print(f"| {pair_label.split(' -> ')[0]} | {pair_label.split(' -> ')[1]} "
              f"| {ps['count']} | {ps['with_outcome']} "
              f"| {ps['kept_verbatim']} | {ps['discarded']} "
              f"| {ps['avg_score']}% |")
    print()

    # False positives — corrections user rejected
    rejected = [(k, v) for k, v in report["pair_stats"].items()
                if v["decisive"] > 0 and v["discarded"] > 0]
    if rejected:
        print("## Rejected corrections (false positives)")
        print()
        print("These corrections were made by the fuzzy matcher but the user")
        print("deleted or rewrote them in the final email. **Candidates for")
        print("learned PROTECTED_WORDS.**")
        print()
        for pair_label, ps in rejected:
            rate = ps["discarded"] / ps["decisive"] if ps["decisive"] > 0 else 0
            print(f"- **{pair_label}** — rejected {ps['discarded']}/{ps['decisive']}"
                  f" ({rate:.0%})")
        print()

    # True positives — corrections user kept
    kept = [(k, v) for k, v in report["pair_stats"].items()
            if v["decisive"] > 0 and v["kept_verbatim"] > 0]
    if kept:
        print("## Kept corrections (true positives)")
        print()
        print("These corrections were kept by the user in the final email.")
        print("**Candidates for reinforced vocabulary.**")
        print()
        for pair_label, ps in kept:
            rate = ps["kept_verbatim"] / ps["decisive"] if ps["decisive"] > 0 else 0
            print(f"- **{pair_label}** — kept {ps['kept_verbatim']}/{ps['decisive']}"
                  f" ({rate:.0%})")
        print()

    # No outcome data
    no_outcome = [(k, v) for k, v in report["pair_stats"].items()
                  if v["with_outcome"] == 0]
    if no_outcome:
        print("## Corrections without outcome data")
        print()
        print("These corrections happened in dictations that were NOT followed")
        print("by an Outlook send (or the send wasn't captured). We can't tell")
        print("if the user kept them or not.")
        print()
        for pair_label, ps in no_outcome:
            print(f"- {pair_label} ({ps['count']}x, avg {ps['avg_score']}%)")
        print()

    print("## Static PROTECTED_WORDS validation")
    print()
    print(f"- **{report['protected_words']['total_static']}** words in static list")
    seen = report['protected_words']['seen_in_corpus']
    print(f"- **{len(seen)}** actually appeared in correction events: {', '.join(seen) if seen else '(none yet)'}")
    print(f"- **{report['protected_words']['never_seen']}** never triggered in the corpus (speculative, keep for safety)")
    print()

    if report["should_protect"]:
        print("## Recommended additions to PROTECTED_WORDS")
        print()
        print("Words NOT in the static list that were consistently rejected:")
        print()
        for sp in report["should_protect"]:
            print(f"- **{sp['word']}** (corrected to {sp['corrected_to']},"
                  f" rejected {sp['rejection_rate']:.0%} of {sp['n_decisive']} decisive outcomes)")
        print()

    print("## Data adequacy assessment")
    print()
    total = report["total_correction_events"]
    with_out = report["events_with_outcome"]
    decisive = report["events_decisive"]
    if total == 0:
        print("No fuzzy corrections found in the corpus yet. Use Wiska")
        print("with context vocabulary active (dictate into Outlook replies)")
        print("and send a few emails so we can see outcomes.")
    elif with_out == 0:
        print(f"Found **{total} correction events** but **none** have outcome data.")
        print("This means no dictation with a fuzzy correction was followed by a")
        print("captured Outlook send. Either:")
        print("  - The Outlook send monitor was detached during those sends (fixed in #39)")
        print("  - The dictations went to apps other than Outlook (no send capture)")
        print("  - The user edited in a non-Outlook window before sending")
        print()
        print("**Recommendation:** keep using the system normally. As dictations")
        print("accumulate with outcome capture enabled, the available outcome")
        print("data will grow. Re-run this analysis in a few days.")
    else:
        coverage = with_out / total * 100
        print(f"**{with_out}/{total}** correction events ({coverage:.0f}%) have outcome data.")
        print(f"**{decisive}** are decisive (kept_verbatim or discarded).")
        if decisive < 10:
            print()
            print("Sample size is small. Learnings are directional but not yet")
            print("statistically robust. Re-run after 50+ decisive events.")
        else:
            print()
            print("Dataset is large enough for confident learning. Phase 2")
            print("(event-log writer) is safe to build.")


def main():
    parser = argparse.ArgumentParser(
        description="Phase 1 of #43 — analyze fuzzy-correction outcomes across the corpus")
    parser.add_argument("--corpus", default="~/wiska-corpus",
                        help="Path to the corpus root (default: ~/wiska-corpus)")
    parser.add_argument("--json", action="store_true",
                        help="Output raw JSON instead of markdown")
    args = parser.parse_args()

    corpus_root = Path(args.corpus).expanduser().resolve()
    if not corpus_root.exists():
        print(f"ERROR: corpus root not found: {corpus_root}", file=sys.stderr)
        return 1

    report = analyze_corpus(corpus_root)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_markdown(report)

    return 0


if __name__ == "__main__":
    sys.exit(main())
