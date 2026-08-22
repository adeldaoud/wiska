import re

VOICE_COMMANDS = [
    # English
    ("new paragraph", "\n\n"), ("new line", "\n"), ("full stop", "."),
    ("question mark", "?"), ("exclamation mark", "!"),
    ("open quote", '"'), ("close quote", '"'),
    ("semicolon", ";"), ("period", "."), ("comma", ","), ("colon", ":"),
    # Swedish
    ("nytt stycke", "\n\n"), ("ny rad", "\n"), ("frågetecken", "?"),
    ("utropstecken", "!"), ("öppna citat", '"'), ("stäng citat", '"'),
    ("semikolon", ";"), ("punkt", "."), ("komma", ","), ("kolon", ":"),
    # Arabic
    ("سطر جديد", "\n"), ("فقرة جديدة", "\n\n"), ("نقطة", "."),
    ("فاصلة", ","), ("علامة استفهام", "?"), ("علامة تعجب", "!"),
    ("نقطتان", ":"), ("فاصلة منقوطة", ";"),
]

# Only UNAMBIGUOUS hesitation/breath fillers — these are never real content
# words. Ambiguous fillers like "like", "basically", "I mean", "ju", "väl"
# have legitimate verb/adverb/particle uses and stripping them blindly
# corrupted dictations like "I like it" -> "I it" (#69 regression).
# The LLM cleanup pass handles context-dependent fillers; the formatting
# layer only strips what is unambiguously noise.
FILLER_WORDS_EN = ["um", "uh", "eh", "uhh", "umm", "ehh"]
FILLER_WORDS_SV = ["öh", "äh", "asså"]
FILLER_WORDS_AR = ["يعني", "طيب"]
ALL_FILLERS = FILLER_WORDS_EN + FILLER_WORDS_SV + FILLER_WORDS_AR

class FormattingProcessor:
    def __init__(self, voice_commands=True, remove_fillers=True, auto_capitalize=True):
        self.voice_commands = voice_commands
        self.remove_fillers = remove_fillers
        self.auto_capitalize = auto_capitalize

    def process(self, text):
        if not text:
            return text
        if self.remove_fillers:
            text = self._remove_fillers(text)
        if self.voice_commands:
            text = self._apply_voice_commands(text)
        if self.auto_capitalize:
            text = self._auto_capitalize(text)
        text = text.strip()
        text = re.sub(r' {2,}', ' ', text)
        return text

    def _apply_voice_commands(self, text):
        # Track whether we're inside an open quote so we can distinguish
        # "open quote" (needs leading space) from "close quote" (no leading space).
        open_quote_commands = {"open quote", "öppna citat"}
        close_quote_commands = {"close quote", "stäng citat"}

        for command, replacement in VOICE_COMMANDS:
            if replacement in '.?!;:,':
                pattern = re.compile(r'\s*\b' + re.escape(command) + r'\b\s*', re.IGNORECASE)
                text = pattern.sub(replacement + ' ', text)
            elif command.lower() in open_quote_commands:
                # Preserve the space before the quote, strip trailing space after command
                pattern = re.compile(r'\b' + re.escape(command) + r'\b\s*', re.IGNORECASE)
                text = pattern.sub(replacement, text)
            elif command.lower() in close_quote_commands:
                # Strip any whitespace before close-quote command, no trailing space
                pattern = re.compile(r'\s*\b' + re.escape(command) + r'\b\s*', re.IGNORECASE)
                text = pattern.sub(replacement, text)
            elif replacement.startswith('\n'):
                pattern = re.compile(r'\s*\b' + re.escape(command) + r'\b\s*', re.IGNORECASE)
                text = pattern.sub(replacement, text)
            else:
                pattern = re.compile(r'\s*\b' + re.escape(command) + r'\b\s*', re.IGNORECASE)
                text = pattern.sub(replacement, text)
        text = re.sub(r' +\n', '\n', text)
        text = text.rstrip(' ')
        return text

    def _remove_fillers(self, text):
        for filler in ALL_FILLERS:
            pattern = re.compile(r'\b' + re.escape(filler) + r'\b\s*', re.IGNORECASE)
            text = pattern.sub('', text)
        text = re.sub(r' {2,}', ' ', text)
        return text.strip()

    def _auto_capitalize(self, text):
        if not text:
            return text
        text = text[0].upper() + text[1:]
        text = re.sub(r'([.?!])\s+([a-zA-ZäöåÄÖÅ])', lambda m: m.group(1) + ' ' + m.group(2).upper(), text)
        return text
