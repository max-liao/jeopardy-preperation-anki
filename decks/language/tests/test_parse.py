import unittest

from decks.language.engine.parse import (
    is_pure_cjk,
    parse,
    sounds,
    token_text,
    visible_text,
)
from decks.language.engine.render import render
from decks.language.language_consts import TokenKind
from decks.language.language_types import LanguageDeckError, Splice

SAMPLES = (
    "",
    "plain",
    'chien [sound:a b.mp3]<br><img src="x.jpg" alt="a > b">',
    "<div>悬崖</div><div>(Xuányá)&nbsp;[sound:x.mp3]</div>",
    "a { unbalanced <b></b>\nsoft wrap <!-- <br> --> 1 < 2 <",
)


class ParseTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        for sample in SAMPLES:
            self.assertEqual(render(parse(sample)), sample)

    def test_quoted_angle_bracket_stays_in_its_tag(self) -> None:
        document = parse('<img alt="a > b">x')
        self.assertEqual(
            [(t.kind, token_text(document, t)) for t in document.tokens],
            [(TokenKind.IMAGE, '<img alt="a > b">'), (TokenKind.TEXT, "x")],
        )

    def test_lines_split_at_breaks_but_not_soft_wraps(self) -> None:
        document = parse("<div>悬崖</div><div>cliff\nedge [sound:x.mp3]</div>")
        self.assertEqual(
            [visible_text(document, line) for line in document.lines],
            ["悬崖", "cliff\nedge"],
        )
        self.assertEqual(
            [is_pure_cjk(document, line) for line in document.lines], [True, False]
        )
        self.assertEqual(sounds(document), ["[sound:x.mp3]"])

    def test_only_outermost_balanced_braces_are_definitions(self) -> None:
        source = "x { [w: {a}{b}] } {c"
        spans = parse(source).definitions
        self.assertEqual([source[s:e] for s, e in spans], ["{ [w: {a}{b}] }"])

    def test_splice_at_line_end_leaves_the_rest_alone(self) -> None:
        document = parse("<div>mot</div>tail")
        splice = Splice(document.lines[0].end, " [sound:x.mp3]")
        self.assertEqual(render(document, [splice]), "<div>mot [sound:x.mp3]</div>tail")
        self.assertEqual(render(document, [Splice(18, "!")]), document.source + "!")

    def test_splice_may_not_cut_a_tag_or_leave_the_field(self) -> None:
        for offset in (2, 99):
            with self.assertRaises(LanguageDeckError):
                render(parse("<div>a</div>"), [Splice(offset, "x")])
