"""Check render(parse(x)) == x for every language-deck note in a scratch copy.

Usage: python -m decks.language.roundtrip_gate --db SCRATCH/collection.anki2
"""

import argparse
import logging
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Final

from decks.language.engine.parse import parse, token_text
from decks.language.engine.render import render
from decks.language.language_consts import LANGUAGE_DECKS, SOUND_PREFIX, TokenKind

logger = logging.getLogger(__name__)

_FIELD_SEPARATOR: Final[str] = "\x1f"
_NOTES_SQL: Final[str] = (
    "SELECT DISTINCT n.id, n.flds, d.name FROM notes n "
    "JOIN cards c ON c.nid = n.id "
    "JOIN decks d ON d.id = CASE WHEN c.odid = 0 THEN c.did ELSE c.odid END"
)


def read_notes(db: Path) -> list[tuple[int, str, str]]:
    """(note id, deck, raw fields) for notes with a card in a language deck."""
    if not db.is_file():
        raise SystemExit(f"no database at {db}")
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        con.create_collation(
            "unicase",
            lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()),
        )
        rows: list[tuple[int, str, str]] = con.execute(_NOTES_SQL).fetchall()
    finally:
        con.close()
    return [(nid, deck, flds) for nid, flds, deck in rows if deck in LANGUAGE_DECKS]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    notes = read_notes(args.db)
    if not notes:
        logger.error("no language-deck notes found in %s", args.db)
        return 1
    failures: list[tuple[int, str]] = []
    unparsed: list[tuple[int, str]] = []
    per_deck: Counter[str] = Counter()
    kinds: Counter[TokenKind] = Counter()
    for note_id, deck, flds in notes:
        per_deck[deck] += 1
        for field in flds.split(_FIELD_SEPARATOR):
            document = parse(field)
            if render(document).encode() != field.encode():
                failures.append((note_id, deck))
            for token in document.tokens:
                kinds[token.kind] += 1
                text = token_text(document, token)
                # Markup left inside a text token was not recognised.
                if token.kind is TokenKind.TEXT and (
                    SOUND_PREFIX in text or "<" in text
                ):
                    unparsed.append((note_id, text[:80]))
    logger.info("notes: %d %s", len(notes), dict(per_deck))
    logger.info("tokens: %s", {kind.value: count for kind, count in kinds.items()})
    for note_id, text in unparsed:
        logger.info("markup left as text: note %d: %r", note_id, text)
    for note_id, deck in failures:
        logger.info("FAILED round-trip: note %d (%s)", note_id, deck)
    logger.info("round-trip failures: %d", len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
