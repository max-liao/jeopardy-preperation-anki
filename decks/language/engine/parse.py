"""Split a field into tokens and lines that point back into the original text.

Nothing is reserialised: edits are splices into the source, so untouched HTML
stays byte-identical.
"""

import html
import re

from decks.language.language_consts import (
    BREAK_TAGS,
    IMAGE_TAG,
    PURE_CJK_RE,
    TOKEN_RE,
    TokenKind,
)
from decks.language.language_types import Document, Line, Token


def _kind(match: re.Match[str]) -> TokenKind:
    if match["sound"]:
        return TokenKind.SOUND
    if match["comment"]:
        return TokenKind.TAG
    name = match["name"].lower()
    if name == IMAGE_TAG:
        return TokenKind.IMAGE
    return TokenKind.BREAK if name in BREAK_TAGS else TokenKind.TAG


def tokenize(source: str) -> tuple[Token, ...]:
    tokens: list[Token] = []
    position = 0
    for match in TOKEN_RE.finditer(source):
        if match.start() > position:
            tokens.append(Token(TokenKind.TEXT, position, match.start()))
        tokens.append(Token(_kind(match), match.start(), match.end()))
        position = match.end()
    if position < len(source):
        tokens.append(Token(TokenKind.TEXT, position, len(source)))
    return tuple(tokens)


def _lines(source: str, tokens: tuple[Token, ...]) -> tuple[Line, ...]:
    lines: list[Line] = []
    current: list[Token] = []
    start = 0
    for token in tokens:
        if token.kind is not TokenKind.BREAK:
            current.append(token)
            continue
        if current:
            lines.append(Line(start, token.start, tuple(current)))
        current = []
        start = token.end
    if current:
        lines.append(Line(start, len(source), tuple(current)))
    return tuple(lines)


def _definitions(source: str, tokens: tuple[Token, ...]) -> tuple[tuple[int, int], ...]:
    # Braces count only in text, never inside a tag or a file name. A stray
    # brace (25 notes have one) must not hide the blocks around it.
    opened: list[int] = []
    pairs: list[tuple[int, int]] = []
    for token in tokens:
        if token.kind is not TokenKind.TEXT:
            continue
        for offset in range(token.start, token.end):
            if source[offset] == "{":
                opened.append(offset)
            elif source[offset] == "}" and opened:
                pairs.append((opened.pop(), offset + 1))
    outermost: list[tuple[int, int]] = []
    for start, end in sorted(pairs):
        if not outermost or start >= outermost[-1][1]:
            outermost.append((start, end))
    return tuple(outermost)


def parse(source: str) -> Document:
    tokens = tokenize(source)
    return Document(
        source, tokens, _lines(source, tokens), _definitions(source, tokens)
    )


def token_text(document: Document, token: Token) -> str:
    return document.source[token.start : token.end]


def visible_text(document: Document, line: Line) -> str:
    """The line's words, without tags, images or sound references."""
    raw = "".join(
        token_text(document, token)
        for token in line.tokens
        if token.kind is TokenKind.TEXT
    )
    return html.unescape(raw).replace("\xa0", " ").strip()


def sounds(document: Document) -> list[str]:
    return [
        token_text(document, token)
        for token in document.tokens
        if token.kind is TokenKind.SOUND
    ]


def is_pure_cjk(document: Document, line: Line) -> bool:
    return PURE_CJK_RE.fullmatch(visible_text(document, line)) is not None
