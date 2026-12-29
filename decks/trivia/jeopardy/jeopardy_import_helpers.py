"""Choosing which clues of a new jwolle1 TSV release belong in the deck.

The deck holds only part of the dataset's older seasons, so "not in the deck" alone
would import far more than a new season. A clue is new when the previous release
did not have it either.
"""

import html
import sqlite3

from decks.trivia.jeopardy.jeopardy_consts import (
    FIELD_AIR_DATE,
    FIELD_ANSWER,
    FIELD_CATEGORY,
    FIELD_QUESTION,
    JEOPARDY_NOTETYPE_ID,
    TSV_AIR_DATE,
    TSV_ANSWER,
    TSV_CATEGORY,
    TSV_QUESTION,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    fold_accents,
    strip_html_media,
    unescape_quotes,
)


def match_key(text: str) -> str:
    """Letters and digits of a field, ignoring markup, case, accents and escapes."""
    plain = html.unescape(strip_html_media(unescape_quotes(text)))
    return "".join(char for char in fold_accents(plain) if char.isalnum())


class DeckIndex:
    """What the collection already holds, keyed the two ways a clue can match."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.clues: set[tuple[str, str]] = set()
        self.responses: set[tuple[str, str, str]] = set()
        for (flds,) in conn.execute(
            "SELECT flds FROM notes WHERE mid = ?", (JEOPARDY_NOTETYPE_ID,)
        ):
            parts = flds.split("\x1f")
            self.add(
                parts[FIELD_AIR_DATE].strip(),
                parts[FIELD_CATEGORY],
                parts[FIELD_QUESTION],
                parts[FIELD_ANSWER],
            )
        if not self.clues:
            raise ValueError("The collection holds no Jeopardy notes")

    def add(self, air_date: str, category: str, clue: str, response: str) -> None:
        """Record one clue (`clue` is the text shown, `response` what is said)."""
        self.clues.add((air_date, match_key(clue)))
        self.responses.add((air_date, match_key(category), match_key(response)))

    def holds(self, row: dict[str, str]) -> bool:
        """True if the same air date has this clue text, or this category and response."""
        air_date = row[TSV_AIR_DATE]
        return (air_date, match_key(row[TSV_ANSWER])) in self.clues or (
            air_date,
            match_key(row[TSV_CATEGORY]),
            match_key(row[TSV_QUESTION]),
        ) in self.responses


def select_new_clues(
    rows: list[dict[str, str]],
    previous_rows: list[dict[str, str]],
    deck: DeckIndex,
) -> list[dict[str, str]]:
    """Rows added or changed since the previous release that the deck lacks.

    Args:
        rows: the new release
        previous_rows: the release the deck was last built from
        deck: index of the collection; chosen rows are added to it, so a clue
            listed twice is taken once

    Returns:
        The rows to import, with escaped quotes restored
    """
    previous = {tuple(row.values()) for row in previous_rows}
    chosen: list[dict[str, str]] = []
    for row in rows:
        if tuple(row.values()) in previous or deck.holds(row):
            continue
        deck.add(
            row[TSV_AIR_DATE], row[TSV_CATEGORY], row[TSV_ANSWER], row[TSV_QUESTION]
        )
        chosen.append({key: unescape_quotes(value) for key, value in row.items()})
    return chosen
