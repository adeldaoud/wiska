"""Proper-Noun Recall — our custom metric.

Of the proper nouns that SHOULD appear in the transcription (from the manifest
or auto-extracted from reference), what fraction appear correctly in the
hypothesis? This targets Wiska's main pain point: misspelled names.

Match rule: case-insensitive, diacritic-preserving substring match. We deliberately
allow substring (not whole-word) matching because Swedish inflection adds
suffixes (e.g. "Solgatan" → "Solgatans"). Full linguistic analysis is
overkill for a PNR proxy.
"""


def compute_pnr(
    reference: str,
    hypothesis: str,
    proper_nouns: list[str],
) -> tuple[float | None, list[str]]:
    """Return (recall, missed_list).

    Args:
        reference: ground-truth text (not currently used — kept for future
                   use where we might filter proper_nouns to only those
                   actually present in reference).
        hypothesis: predicted transcription
        proper_nouns: list of expected proper nouns for this clip

    Returns:
        recall: fraction in [0, 1], or None if no proper nouns to check
        missed: list of proper nouns that were NOT found in hypothesis
    """
    if not proper_nouns:
        return None, []

    hyp_lower = hypothesis.casefold()
    missed = []
    found = 0
    for pn in proper_nouns:
        if pn.casefold() in hyp_lower:
            found += 1
        else:
            missed.append(pn)

    return found / len(proper_nouns), missed
