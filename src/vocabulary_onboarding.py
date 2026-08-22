"""Vocabulary onboarding — scan Outlook Contacts for proper nouns (#56).

Reads Outlook Contacts (curated display names) and writes a vocabulary
file the fuzzy matcher + Parakeet initial_prompt can use.

Earlier versions also scanned Sent Items (recipients, subjects, body
capitals). That was dropped: Outlook returns the email's local-part as
``Recipient.Name`` when no display name is set, so usernames like
``sample829`` and ``sample.name95`` ended up as "proper nouns" and got
fuzzy-injected into dictations. Per-dictation context already pulls
recipients live from the active compose window, so the global harvest
adds noise for no upside.

Usage:
    python src/vocabulary_onboarding.py
    python src/vocabulary_onboarding.py --corpus ~/wiska-corpus
"""

import argparse
import json
import logging
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("wiska")


def _is_clean_name(name: str) -> bool:
    """Filter for high-quality proper nouns. Drops emails and usernames."""
    if not name or len(name.strip()) < 2:
        return False
    name = name.strip()
    if '@' in name:
        return False
    # Multi-word display names are almost always real (e.g. "Felipe Jordan").
    if ' ' in name:
        return True
    # Single-token with a digit or a dot → email local-part (sample829,
    # sample.name95). Drop.
    if any(c.isdigit() for c in name) or '.' in name:
        return False
    # Single token with no uppercase → username (sampleuser, seconduser).
    # Real names and acronyms have at least one capital letter.
    if not any(c.isupper() for c in name):
        return False
    return True


_OL_FOLDER_CONTACTS = 2  # OlItemType.olContactItem — folders holding Contact items


def _walk_contact_folders(folder, out: list):
    """Recursively collect all contact-type folders under ``folder``."""
    try:
        if getattr(folder, 'DefaultItemType', None) == _OL_FOLDER_CONTACTS:
            out.append(folder)
    except Exception:
        pass
    try:
        for sub in folder.Folders:
            _walk_contact_folders(sub, out)
    except Exception:
        pass


def scan_outlook_contacts() -> list[str]:
    """Extract display names from every Outlook contact-type folder.

    Walks all stores (mailboxes, PSTs, archives) and every subfolder, so
    contacts in Suggested Contacts / subfolders / connected accounts are
    included. ``_is_clean_name`` filters out auto-harvested email-local-parts.
    """
    names = []
    seen_folders = 0
    seen_items = 0
    try:
        import pythoncom
        pythoncom.CoInitialize()
        import win32com.client
        outlook = win32com.client.Dispatch("Outlook.Application")
        namespace = outlook.GetNamespace("MAPI")

        contact_folders = []
        for store in namespace.Stores:
            try:
                root = store.GetRootFolder()
                _walk_contact_folders(root, contact_folders)
            except Exception:
                continue

        for cf in contact_folders:
            seen_folders += 1
            try:
                items = cf.Items
                for i in range(1, items.Count + 1):
                    try:
                        contact = items.Item(i)
                        seen_items += 1
                        name = (getattr(contact, 'FullName', '') or '').strip()
                        if not name:
                            name = (getattr(contact, 'CompanyName', '') or '').strip()
                        if _is_clean_name(name):
                            names.append(name)
                    except Exception:
                        continue
            except Exception:
                continue

        logger.info("Scanned %d contact folders, %d items (kept %d after cleaning)",
                    seen_folders, seen_items, len(names))
    except Exception as e:
        logger.warning("Could not scan Outlook contacts: %s", e)
    # Dedupe while preserving order
    seen = set()
    deduped = []
    for n in names:
        if n not in seen:
            seen.add(n)
            deduped.append(n)
    return deduped


def build_vocabulary(contacts: list[str]) -> dict:
    """Build a structured vocabulary dict from the contacts list."""
    people = sorted({c for c in contacts if _is_clean_name(c)})
    return {
        "schema_version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hostname": socket.gethostname(),
        "source": "outlook_contacts",
        "people": people,
        "terms": [],  # kept for backward compat with consumers
        "stats": {
            "contacts_scanned": len(contacts),
            "unique_people": len(people),
            "unique_terms": 0,
        },
    }


def save_vocabulary(vocabulary: dict, output_path: Path):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(vocabulary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("Vocabulary saved (%d people)", len(vocabulary["people"]))
    logger.debug("Vocabulary output path: %s", output_path)


def load_onboarded_vocabulary(corpus_root: str | Path) -> dict | None:
    """Load and merge all per-machine vocabulary files. Filters at read time
    so old polluted files (with email-shaped entries) can't reach the matcher.
    """
    try:
        p = Path(corpus_root).expanduser().resolve() / "vocabulary"
        if not p.exists():
            return None
        people = set()
        terms = set()
        for f in p.glob("outlook-*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                for name in data.get("people", []):
                    if _is_clean_name(name):
                        people.add(name)
                for term in data.get("terms", []):
                    if _is_clean_name(term):
                        terms.add(term)
            except Exception:
                pass
        if not people and not terms:
            return None
        return {"people": sorted(people), "terms": sorted(terms)}
    except Exception:
        return None


def get_vocabulary_as_list(corpus_root: str | Path) -> list[str]:
    """Flat list for the fuzzy matcher."""
    vocab = load_onboarded_vocabulary(corpus_root)
    if not vocab:
        return []
    result = list(vocab.get("people", []))
    result.extend(vocab.get("terms", []))
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Scan Outlook Contacts for vocabulary onboarding (#56)")
    parser.add_argument("--corpus", default="~/wiska-corpus",
                        help="Corpus root (default: ~/wiska-corpus)")
    args = parser.parse_args()

    corpus_root = Path(args.corpus).expanduser().resolve()

    print("Scanning Outlook contacts...")
    contacts = scan_outlook_contacts()
    print(f"  Kept {len(contacts)} clean contacts")

    print("Building vocabulary...")
    vocabulary = build_vocabulary(contacts)
    print(f"  {len(vocabulary['people'])} people")

    hostname = socket.gethostname()
    output_path = corpus_root / "vocabulary" / f"outlook-{hostname}.json"
    save_vocabulary(vocabulary, output_path)
    print(f"\nSaved to {output_path}")

    print("\n--- Sample people ---")
    for name in vocabulary["people"][:20]:
        print(f"  {name}")
    if len(vocabulary["people"]) > 20:
        print(f"  ... and {len(vocabulary['people']) - 20} more")

    return 0


if __name__ == "__main__":
    sys.exit(main())
