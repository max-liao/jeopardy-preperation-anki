#!/usr/bin/env python3
"""Add clues from a jwolle1 TSV release to the Jeopardy deck.

Two modes, both creating new notes and cards:

  python -m decks.trivia.jeopardy.update_collection NEW.tsv --live-db DB \\
      --previous-tsv OLD.tsv [--dry-run]
      adds to a collection.anki2 the clues NEW has that OLD and the deck lack
      (Anki must be closed)

  python -m decks.trivia.jeopardy.update_collection NEW.tsv SOURCE.colpkg OUT.colpkg
      merges every clue aired after --cutoff-date into a .colpkg
"""

import argparse
import csv
import logging
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from decks.trivia.jeopardy.jeopardy_consts import (
    IMPORT_BACKUP_SUFFIX,
    JEOPARDY_NOTETYPE_ID,
    ROUND_CODE_TO_NAME,
    TOTAL_FIELDS,
    TSV_AIR_DATE,
    TSV_ANSWER,
    TSV_CATEGORY,
    TSV_CLUE_VALUE,
    TSV_COMMENTS,
    TSV_DAILY_DOUBLE_VALUE,
    TSV_QUESTION,
    TSV_ROUND,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    connect_anki,
    extract_colpkg,
    field_checksum,
    get_deck_id,
    get_max_new_due,
    get_next_card_id,
    get_next_id,
    pack_fields,
    repack_colpkg,
    require_anki_closed,
    strip_html_media,
)
from decks.trivia.jeopardy.jeopardy_import_helpers import DeckIndex, select_new_clues

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s — %(levelname)s — %(message)s",
)
logger = logging.getLogger(__name__)


def normalize_round(tsv_round: str) -> str:
    """Map a TSV round code to the Anki round name.

    The jwolle1 dataset encodes the round as "1" (Single Jeopardy),
    "2" (Double Jeopardy), or "3" (Final Jeopardy). Unknown codes fall back
    to the trimmed raw value.

    Args:
        tsv_round: Round code from TSV ("1", "2", or "3")

    Returns:
        Anki round name (e.g., "Jeopardy", "Double Jeopardy", "Final Jeopardy")
    """
    code = tsv_round.strip()
    return ROUND_CODE_TO_NAME.get(code, code)


def read_tsv(tsv_path: Path) -> list[dict[str, str]]:
    """Read every row of a jwolle1 TSV.

    Args:
        tsv_path: Path to a combined_season1-N.tsv

    Returns:
        List of clue dicts with TSV columns

    Raises:
        ValueError: If the file has no rows
    """
    # Some clue/answer fields are long; lift csv's default field-size cap.
    csv.field_size_limit(10 * 1024 * 1024)

    with open(tsv_path, encoding="utf-8", newline="") as f:
        rows: list[dict[str, str]] = list(csv.DictReader(f, delimiter="\t"))
    if not rows:
        raise ValueError(f"No rows in {tsv_path}")
    return rows


def clue_to_note_fields(clue: dict[str, str]) -> list[str]:
    """Convert TSV clue to Anki note fields.

    Args:
        clue: TSV clue dict

    Returns:
        List of 14 field values in Anki order
    """
    # Get components
    round_name = normalize_round(clue.get(TSV_ROUND, ""))
    clue_value = clue.get(TSV_CLUE_VALUE, "")
    daily_double_value = (clue.get(TSV_DAILY_DOUBLE_VALUE, "") or "").strip()
    # daily_double_value is "0" (string) when the clue is NOT a Daily Double,
    # and the wagered amount otherwise — so check it's present and non-zero.
    has_daily_double = bool(daily_double_value) and daily_double_value != "0"

    value_str = f"${clue_value}" if clue_value and clue_value != "0" else ""

    # NOTE: answer/question are reversed between the TSV and the Anki deck.
    # TSV `answer` (the clue shown) -> Anki Question (field 9)
    # TSV `question` (the response) -> Anki Answer (field 11)
    fields: list[str] = [
        "",  # 0: Show number (not in TSV)
        clue.get(TSV_AIR_DATE, ""),  # 1: AirDate
        clue.get(TSV_COMMENTS, ""),  # 2: Extra Info
        round_name,  # 3: Round
        "",  # 4: Coords (not in TSV)
        clue.get(TSV_CATEGORY, ""),  # 5: Category
        "",  # 6: Order (not in TSV)
        value_str,  # 7: Value
        "True" if has_daily_double else "False",  # 8: Daily Double
        clue.get(TSV_ANSWER, ""),  # 9: Question (TSV `answer` = clue shown)
        "",  # 10: Links (no media in TSV)
        clue.get(TSV_QUESTION, ""),  # 11: Answer (TSV `question` = response)
        "0",  # 12: Correct Attempts
        "0",  # 13: Wrong Attempts
    ]

    if len(fields) != TOTAL_FIELDS:
        raise ValueError(f"Expected {TOTAL_FIELDS} fields, got {len(fields)}")

    return fields


def insert_clues(
    conn: sqlite3.Connection,
    clues: list[dict[str, str]],
    deck_id: int,
) -> int:
    """Insert clues as notes and cards into database.

    Args:
        conn: SQLite connection to collection.anki2
        clues: List of parsed clues
        deck_id: Deck ID to insert into

    Returns:
        Number of clues inserted
    """
    cursor = conn.cursor()

    # ID offsets — notes and cards have separate id spaces, so derive each
    # from its own table to guarantee uniqueness.
    next_note_id = get_next_id(conn)
    next_card_id = get_next_card_id(conn)
    max_new_due = get_max_new_due(conn)
    next_due = max_new_due + 1

    # Note and card `mod` are seconds; the collection's is milliseconds
    now_ms = int(time.time() * 1000)
    now_secs = now_ms // 1000

    # Prepare bulk insert data
    note_rows: list[tuple[Any, ...]] = []
    card_rows: list[tuple[Any, ...]] = []

    for i, clue in enumerate(clues):
        # Note row
        note_id = next_note_id + i
        fields = clue_to_note_fields(clue)
        flds = pack_fields(fields)
        sort_field = strip_html_media(fields[0])  # Show number

        note_rows.append(
            (
                note_id,  # id
                f"jio-{now_ms}-{i}",  # guid — unique across the collection
                JEOPARDY_NOTETYPE_ID,  # mid (model/notetype ID)
                now_secs,  # mod (modification timestamp)
                -1,  # usn (review sync state)
                "",  # tags (will be added by smart_prep.py)
                flds,  # flds (field data)
                sort_field,  # sfld (sort field — first field value)
                field_checksum(sort_field),  # csum (first-field checksum)
                0,  # flags
                "",  # data
            )
        )

        # Card row
        card_id = next_card_id + i
        card_rows.append(
            (
                card_id,  # id
                note_id,  # nid (note ID)
                deck_id,  # did (deck ID)
                0,  # ord (template ordinal — single Jeopardy template)
                now_secs,  # mod
                -1,  # usn
                0,  # type (0=new)
                0,  # queue (0=new)
                next_due + i,  # due (new-card order)
                0,  # ivl (interval)
                0,  # factor (ease)
                0,  # reps (review count)
                0,  # lapses (lapse count)
                0,  # left (reps left today)
                0,  # odue (original due)
                0,  # odid (original deck)
                0,  # flags
                "{}",  # data
            )
        )

    # Batch insert
    cursor.executemany(
        """INSERT INTO notes
        (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        note_rows,
    )

    cursor.executemany(
        """INSERT INTO cards
        (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        card_rows,
    )

    cursor.execute("UPDATE col SET mod = ?", (now_ms,))
    conn.commit()
    logger.info(f"Inserted {len(clues)} notes and cards")
    return len(clues)


def import_into_live_db(
    db_path: Path, tsv_path: Path, previous_tsv: Path, dry_run: bool
) -> None:
    """Add to a live collection the clues that are new in `tsv_path`.

    Args:
        db_path: collection.anki2 (Anki must be closed)
        tsv_path: the new release
        previous_tsv: the release the deck was last built from
        dry_run: report the count and write nothing
    """
    require_anki_closed(db_path)
    conn = connect_anki(db_path)
    try:
        deck_id = get_deck_id(conn)
        clues = select_new_clues(
            read_tsv(tsv_path), read_tsv(previous_tsv), DeckIndex(conn)
        )
        if not clues:
            logger.warning("Nothing to import: the deck already has every new clue")
            return
        dates = sorted(clue[TSV_AIR_DATE] for clue in clues)
        logger.info(f"{len(clues):,} new clues, aired {dates[0]} to {dates[-1]}")
        if dry_run:
            logger.info("Dry run; nothing written")
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = db_path.with_name(db_path.name + IMPORT_BACKUP_SUFFIX + stamp)
        shutil.copy2(db_path, backup)
        logger.info(f"Restore point: {backup}")
        insert_clues(conn, clues, deck_id)
    finally:
        conn.close()


def merge_into_colpkg(
    source_path: Path, tsv_path: Path, output_path: Path, cutoff_date: str
) -> None:
    """Add every clue aired after `cutoff_date` to a .colpkg."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)

        logger.info(f"Extracting {source_path}")
        db_path = extract_colpkg(source_path, tmp_path)
        conn = connect_anki(db_path)
        deck_id = get_deck_id(conn)
        logger.info(f"Using deck ID: {deck_id}")

        # Strictly after the cutoff: the collection covers everything up to it.
        clues = [c for c in read_tsv(tsv_path) if c[TSV_AIR_DATE] > cutoff_date]
        if not clues:
            logger.warning(f"No clues found after {cutoff_date}")
            sys.exit(1)

        logger.info(f"Inserting {len(clues)} clues")
        count = insert_clues(conn, clues, deck_id)
        conn.close()

        logger.info(f"Repacking to {output_path}")
        repack_colpkg(db_path, tmp_path / "extract", output_path)
        logger.info(f"✓ Success! Added {count} notes ({cutoff_date} onwards)")


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Add new Jeopardy clues to the deck")
    parser.add_argument("tsv", help="New TSV release (combined_season1-N.tsv)")
    parser.add_argument("source", nargs="?", help="Source .colpkg file")
    parser.add_argument("output", nargs="?", help="Output .colpkg file")
    parser.add_argument("--live-db", help="collection.anki2 to add to (Anki closed)")
    parser.add_argument("--previous-tsv", help="Release the deck was last built from")
    parser.add_argument("--dry-run", action="store_true", help="Count only")
    parser.add_argument(
        "--cutoff-date",
        default="2019-06-06",
        help=".colpkg mode: import clues aired after this date (default: 2019-06-06)",
    )
    args = parser.parse_args()

    if args.live_db:
        if not args.previous_tsv or args.source:
            parser.error("--live-db takes --previous-tsv and no .colpkg paths")
        inputs = [args.live_db, args.tsv, args.previous_tsv]
    else:
        if not args.source or not args.output:
            parser.error("give --live-db, or a source and output .colpkg")
        inputs = [args.source, args.tsv]

    paths = [Path(name).expanduser().resolve() for name in inputs]
    for path in paths:
        if not path.exists():
            logger.error(f"File not found: {path}")
            sys.exit(1)

    if args.live_db:
        import_into_live_db(paths[0], paths[1], paths[2], args.dry_run)
    else:
        merge_into_colpkg(paths[0], paths[1], Path(args.output), args.cutoff_date)


if __name__ == "__main__":
    main()
