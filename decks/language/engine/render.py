"""Turn a parsed field, plus any insertions, back into HTML."""

from collections.abc import Sequence

from decks.language.language_consts import TokenKind
from decks.language.language_types import Document, LanguageDeckError, Splice


def render(document: Document, splices: Sequence[Splice] = ()) -> str:
    """Rebuild the field from its tokens, so a gap or overlap would show."""
    pieces = sorted(splices, key=lambda splice: splice.offset)
    length = len(document.source)
    if any(not 0 <= splice.offset <= length for splice in pieces):
        raise LanguageDeckError(f"splice offset outside the field: {pieces}")
    out: list[str] = []
    index = 0
    for token in document.tokens:
        position = token.start
        while index < len(pieces) and pieces[index].offset < token.end:
            offset = pieces[index].offset
            if token.start < offset and token.kind is not TokenKind.TEXT:
                raise LanguageDeckError(f"splice at {offset} would cut a tag")
            out.append(document.source[position:offset])
            out.append(pieces[index].text)
            position = offset
            index += 1
        out.append(document.source[position : token.end])
    out.extend(splice.text for splice in pieces[index:])
    return "".join(out)
