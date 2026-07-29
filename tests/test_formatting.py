import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from formatting.processor import FormattingProcessor

class TestVoiceCommands:
    def setup_method(self):
        self.processor = FormattingProcessor(voice_commands=True, remove_fillers=False, auto_capitalize=False)

    def test_period(self):
        assert self.processor.process("hello period") == "hello."
    def test_comma(self):
        assert self.processor.process("hello comma world") == "hello, world"
    def test_new_line(self):
        assert self.processor.process("hello new line world") == "hello\nworld"
    def test_new_paragraph(self):
        assert self.processor.process("hello new paragraph world") == "hello\n\nworld"
    def test_question_mark(self):
        assert self.processor.process("how are you question mark") == "how are you?"
    def test_exclamation_mark(self):
        assert self.processor.process("wow exclamation mark") == "wow!"
    def test_colon(self):
        assert self.processor.process("note colon important") == "note: important"
    def test_semicolon(self):
        assert self.processor.process("first semicolon second") == "first; second"
    def test_open_close_quote(self):
        assert self.processor.process('he said open quote hello close quote') == 'he said "hello"'
    def test_full_stop_alias(self):
        assert self.processor.process("hello full stop") == "hello."
    def test_swedish_punkt(self):
        assert self.processor.process("hej punkt") == "hej."
    def test_swedish_komma(self):
        assert self.processor.process("hej komma världen") == "hej, världen"
    def test_swedish_ny_rad(self):
        assert self.processor.process("hej ny rad världen") == "hej\nvärlden"
    def test_swedish_nytt_stycke(self):
        assert self.processor.process("hej nytt stycke världen") == "hej\n\nvärlden"
    def test_case_insensitive(self):
        assert self.processor.process("hello Period") == "hello."
    def test_no_commands_when_disabled(self):
        p = FormattingProcessor(voice_commands=False, remove_fillers=False, auto_capitalize=False)
        assert p.process("hello period") == "hello period"

class TestFillerRemoval:
    def setup_method(self):
        self.processor = FormattingProcessor(voice_commands=False, remove_fillers=True, auto_capitalize=False)

    def test_remove_um(self):
        assert self.processor.process("I um think so") == "I think so"
    def test_remove_uh(self):
        assert self.processor.process("uh hello there") == "hello there"
    def test_remove_eh(self):
        assert self.processor.process("well eh you know") == "well you know"
    def test_remove_like_filler(self):
        assert self.processor.process("it was like really good") == "it was really good"
    def test_swedish_öh(self):
        assert self.processor.process("jag öh tror det") == "jag tror det"
    def test_swedish_liksom(self):
        assert self.processor.process("det var liksom bra") == "det var bra"
    def test_no_removal_when_disabled(self):
        p = FormattingProcessor(voice_commands=False, remove_fillers=False, auto_capitalize=False)
        assert p.process("I um think so") == "I um think so"
    def test_multiple_fillers(self):
        assert self.processor.process("um uh well eh ok") == "well ok"

class TestAutoCapitalize:
    def setup_method(self):
        self.processor = FormattingProcessor(voice_commands=True, remove_fillers=False, auto_capitalize=True)

    def test_capitalize_after_period(self):
        assert self.processor.process("hello period world") == "Hello. World"
    def test_capitalize_after_question_mark(self):
        assert self.processor.process("how question mark good") == "How? Good"
    def test_capitalize_after_exclamation(self):
        assert self.processor.process("wow exclamation mark nice") == "Wow! Nice"
    def test_capitalize_first_word(self):
        assert self.processor.process("hello world") == "Hello world"
    def test_no_capitalize_when_disabled(self):
        p = FormattingProcessor(voice_commands=True, remove_fillers=False, auto_capitalize=False)
        assert p.process("hello period world") == "hello. world"
