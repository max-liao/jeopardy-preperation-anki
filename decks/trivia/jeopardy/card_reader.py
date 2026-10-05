#!/usr/bin/env python3
"""Reader labels for the cards of `Other` categories: build the queue, apply the verdicts.

smart_prep.py labels a card of an `Other` category from statistics of its clue and
answer (jeopardy_card_helpers.py), which reaches only about a third of them. A
reader, an LLM shown the card's category name, clue and answer, names its subject far
more reliably. Readers cost tokens, so cards are queued in order of how much a label
would change their study priority, and only as many as you ask for are written.

  queue  rank the cards no reader has read and write reader batches and prompts
  apply  merge the readers' output files into data/card_subject_labels.json

Usage:
  python -m decks.trivia.jeopardy.card_reader queue --live-db PATH --out-dir DIR
      [--batches N] [--batch-size N] [--card-labels PATH]
  python -m decks.trivia.jeopardy.card_reader apply --key DIR/queue_key.json
      [--card-labels PATH] DIR/labels_01.txt [DIR/labels_02.txt ...]

Workflow: run `queue` (Anki closed, or on a copy of the collection), give each
prompt_NN.txt to its own reader (the default sub-agent model; Haiku agrees with hand
labels 70% of the time against 93% and must not be used), run `apply` on the
labels_NN.txt files they write, then refresh as usual: smart_prep.py picks the table up.
"""

import argparse
import json
import logging
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping
from pathlib import Path

from decks.trivia.jeopardy.consolidate_taxonomy import NO_CARD_SUBJECTS
from decks.trivia.jeopardy.jeopardy_card_helpers import (
    apply_reader_labels,
    card_source_subject,
    label_cards,
    predicted_subject,
)
from decks.trivia.jeopardy.jeopardy_consts import (
    CARD_LABELS_PATH_DEFAULT,
    CARD_SUBJECT_EARNS_CREDIT,
    FIELD_ANSWER,
    FIELD_QUESTION,
    READER_BATCH_FILE_PATTERN,
    READER_BATCH_SIZE,
    READER_BATCHES_DEFAULT,
    READER_CHUNK_CARDS,
    READER_CONTEXT_CARDS,
    READER_LABELS_FILE_PATTERN,
    READER_PROMPT_FILE_PATTERN,
    READER_PROMPT_TEMPLATE,
    READER_QUEUE_KEY_FILE,
    READER_SKIP_RULE_GAP,
    READER_SUBJECT_GUIDE,
    TAXONOMY_PATH_DEFAULT,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    connect_anki,
    extract_field,
    require_anki_closed,
)
from decks.trivia.jeopardy.jeopardy_reader_helpers import (
    clean_card_text,
    format_batch,
    parse_reader_output,
    plan_batches,
    rank_by_pertinence,
)
from decks.trivia.jeopardy.jeopardy_taxonomy_helpers import (
    build_answer_votes,
    build_clue_vocabulary,
    group_cards_by_category,
)
from decks.trivia.jeopardy.jeopardy_types import (
    BatchCategory,
    CardText,
    ReaderBatchKey,
    ReaderLabel,
    TaxonomyEntry,
)
from decks.trivia.jeopardy.smart_prep import (
    Tier,
    build_answer_last_seen,
    build_frequency_tables,
    load_card_labels,
    load_taxonomy,
    read_cards,
    read_note_meta,
    refine_taxonomy_with_evidence,
    score_notes,
)

logger = logging.getLogger(__name__)

COMMAND_QUEUE = "queue"
COMMAND_APPLY = "apply"
PARSER_DESCRIPTION = "Reader labels for the cards of `Other` categories"


def score_under(
    conn: sqlite3.Connection,
    taxonomy: Mapping[str, TaxonomyEntry],
    subjects: Mapping[int, str],
) -> dict[int, tuple[int, Tier]]:
    """Score the deck as a refresh would, with these per-card subjects.

    Args:
        conn: SQLite connection to a collection holding the Jeopardy notes
        taxonomy: the taxonomy after the category rules have run
        subjects: note id -> the subject a card is shown (and, if
            CARD_SUBJECT_EARNS_CREDIT, scored) under

    Returns:
        note id -> (score, tier)
    """
    meta = read_note_meta(
        conn, dict(taxonomy), subjects if CARD_SUBJECT_EARNS_CREDIT else None
    )
    return score_notes(
        meta, *build_frequency_tables(meta), build_answer_last_seen(meta)
    )


def build_queue(
    conn: sqlite3.Connection,
    taxonomy: Mapping[str, TaxonomyEntry],
    cards: list[CardText],
    reader_labels: Mapping[int, ReaderLabel],
) -> list[int]:
    """The unread cards worth reading, in reading order.

    Candidates are the cards of `Other` categories that no reader has read and that
    the rule does not already label decisively. Each is scored twice, as the deck
    stands and as if it had the subject the rule finds likeliest, and
    `rank_by_pertinence` orders them by what the second score would change.

    Args:
        conn: SQLite connection
        taxonomy: the taxonomy after the category rules have run
        cards: every Jeopardy card in the deck
        reader_labels: note id -> the reader's verdict, for cards already read

    Returns:
        Note ids, most pertinent first
    """
    answers, clues = group_cards_by_category(cards)
    votes = build_answer_votes(answers, taxonomy)
    vocabulary = build_clue_vocabulary(clues, taxonomy)
    ruled = label_cards(cards, taxonomy, NO_CARD_SUBJECTS, votes, vocabulary)
    decisive = {
        item["note_id"] for item in ruled if item["gap"] >= READER_SKIP_RULE_GAP
    }
    candidates = [
        card
        for card in cards
        if card.note_id not in reader_labels
        and card.note_id not in decisive
        and card.category not in NO_CARD_SUBJECTS
        and card_source_subject(card.category, taxonomy) is not None
    ]
    stand_ins = {
        card.note_id: subject
        for card in candidates
        if (subject := predicted_subject(card, votes, vocabulary)) is not None
    }
    shown = apply_reader_labels(
        {item["note_id"]: item["subject"] for item in ruled},
        cards,
        taxonomy,
        NO_CARD_SUBJECTS,
        reader_labels,
    )
    current = score_under(conn, taxonomy, shown)
    predicted = score_under(conn, taxonomy, {**shown, **stand_ins})
    return rank_by_pertinence([card.note_id for card in candidates], current, predicted)


def read_texts(
    conn: sqlite3.Connection, note_ids: list[int]
) -> dict[int, tuple[str, str]]:
    """Each card's clue and answer as a reader should see them."""
    texts: dict[int, tuple[str, str]] = {}
    for note_id in note_ids:
        row = conn.execute("SELECT flds FROM notes WHERE id = ?", (note_id,)).fetchone()
        flds = str(row[0])
        texts[note_id] = (
            clean_card_text(extract_field(flds, FIELD_QUESTION)),
            clean_card_text(extract_field(flds, FIELD_ANSWER)),
        )
    return texts


def subject_guide() -> str:
    """The subject codes and definitions the reader prompt lists."""
    return "\n".join(
        f"{code} {name}: {definition}"
        for code, name, _subject, definition in READER_SUBJECT_GUIDE
    )


def write_batches(
    out_dir: Path,
    batches: list[list[BatchCategory]],
    texts: Mapping[int, tuple[str, str]],
) -> None:
    """Write each batch, the prompt for its reader, and the key that reads it back."""
    out_dir.mkdir(parents=True, exist_ok=True)
    key: dict[str, ReaderBatchKey] = {}
    for number, entries in enumerate(batches, 1):
        batch_text, batch_key = format_batch(number, entries, texts)
        key.update(batch_key)
        batch_path = out_dir / READER_BATCH_FILE_PATTERN.format(number=number)
        batch_path.write_text(batch_text, encoding="utf-8")
        prompt = READER_PROMPT_TEMPLATE.format(
            subject_guide=subject_guide(),
            input_path=batch_path.resolve(),
            output_path=(
                out_dir / READER_LABELS_FILE_PATTERN.format(number=number)
            ).resolve(),
        )
        (out_dir / READER_PROMPT_FILE_PATTERN.format(number=number)).write_text(
            prompt, encoding="utf-8"
        )
    (out_dir / READER_QUEUE_KEY_FILE).write_text(
        json.dumps(key, ensure_ascii=False), encoding="utf-8"
    )


def run_queue(args: argparse.Namespace) -> None:
    """Rank the unread cards and write the first batches."""
    db_path = Path(args.live_db).expanduser().resolve()
    if not db_path.exists():
        logger.error(f"Collection not found: {db_path}")
        sys.exit(1)
    require_anki_closed(db_path)
    conn = connect_anki(db_path)
    cards = read_cards(conn)
    taxonomy = refine_taxonomy_with_evidence(
        cards, load_taxonomy(Path(args.taxonomy)), None
    )
    order = build_queue(conn, taxonomy, cards, load_card_labels(Path(args.card_labels)))
    logger.info(f"{len(order):,} unread cards are worth reading")
    members: dict[str, list[int]] = defaultdict(list)
    for card in cards:
        members[card.category].append(card.note_id)
    batches = plan_batches(
        order[: args.batches * args.batch_size],
        {card.note_id: card.category for card in cards},
        members,
        args.batch_size,
        READER_CHUNK_CARDS,
        READER_CONTEXT_CARDS,
    )[: args.batches]
    wanted = [n for entries in batches for e in entries for n in (*e.cards, *e.context)]
    write_batches(Path(args.out_dir), batches, read_texts(conn, wanted))
    queued = sum(len(entry.cards) for entries in batches for entry in entries)
    logger.info(
        f"Wrote {len(batches)} batches ({queued:,} cards to label) to {args.out_dir}; "
        f"{len(order) - queued:,} worth reading remain"
    )
    conn.close()


def read_table(path: Path) -> dict[str, list[str]]:
    """The label table as stored: note id -> [subject, second subject]."""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        table: dict[str, list[str]] = json.load(f)
    return table


def write_table(path: Path, table: Mapping[str, list[str]]) -> None:
    """Write the label table atomically, ordered by note id."""
    ordered = dict(sorted(table.items(), key=lambda item: int(item[0])))
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ordered, f, ensure_ascii=False, indent=1)
    tmp.replace(path)


def run_apply(args: argparse.Namespace) -> None:
    """Merge the readers' output files into the label table."""
    with open(args.key, encoding="utf-8") as f:
        key: dict[str, ReaderBatchKey] = json.load(f)
    note_ids = {
        card_id: note_id
        for entry in key.values()
        for card_id, note_id in entry["cards"].items()
    }
    table_path = Path(args.card_labels)
    table = read_table(table_path)
    merged: Counter[str] = Counter()
    for output in args.outputs:
        labels = parse_reader_output(Path(output).read_text(encoding="utf-8"), note_ids)
        for note_id, label in labels.items():
            table[str(note_id)] = [label.subject, label.secondary]
            merged[label.subject] += 1
        logger.info(f"{output}: {len(labels):,} cards read back")
    write_table(table_path, table)
    logger.info(
        f"Merged {sum(merged.values()):,} labels; the table now holds {len(table):,}"
    )
    for subject, count in merged.most_common():
        logger.info(f"  {count:>5,}  {subject}")


def build_parser() -> argparse.ArgumentParser:
    """The two commands and their options."""
    parser = argparse.ArgumentParser(description=PARSER_DESCRIPTION)
    commands = parser.add_subparsers(dest="command", required=True)
    queue = commands.add_parser(COMMAND_QUEUE, help="write reader batches")
    queue.add_argument("--live-db", required=True, metavar="PATH")
    queue.add_argument("--out-dir", required=True, metavar="DIR")
    queue.add_argument("--batches", type=int, default=READER_BATCHES_DEFAULT)
    queue.add_argument("--batch-size", type=int, default=READER_BATCH_SIZE)
    queue.add_argument("--taxonomy", default=TAXONOMY_PATH_DEFAULT)
    queue.add_argument("--card-labels", default=CARD_LABELS_PATH_DEFAULT)
    apply = commands.add_parser(COMMAND_APPLY, help="merge reader output files")
    apply.add_argument("--key", required=True, metavar="PATH")
    apply.add_argument("--card-labels", default=CARD_LABELS_PATH_DEFAULT)
    apply.add_argument("outputs", nargs="+", metavar="READER_OUTPUT")
    return parser


def main() -> None:
    """Main entry point."""
    args = build_parser().parse_args()
    if args.command == COMMAND_QUEUE:
        run_queue(args)
    else:
        run_apply(args)


if __name__ == "__main__":
    main()
