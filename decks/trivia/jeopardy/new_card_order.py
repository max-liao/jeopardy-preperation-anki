#!/usr/bin/env python3
"""Order new cards so each one is a new answer, most-asked answers first.

The queue is built in rounds. The first round holds one card for every answer not
yet studied, ranked by how often that answer was the response since
`ASKED_SINCE_YEAR`. The next round holds a second card for each answer, and so on; an
answer already studied starts one round later. For each answer the direct clues come
before wordplay, clues with a dead or unchecked picture come last, and the rest
follow score and personal weakness.

Cards that `popular_works.py` put at the front stay there, in the same positions.
Only `due`, `mod` and `usn` of new cards change, plus `col.mod`; card ease never does.

Usage:
  python -m decks.trivia.jeopardy.new_card_order --db DB --dry-run --report R.md
  python -m decks.trivia.jeopardy.new_card_order --db DB --report R.md
"""

import argparse
import logging
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final, NamedTuple

from decks.trivia.jeopardy.jeopardy_consts import (
    FIELD_ANSWER,
    TSV_AIR_DATE,
    TSV_QUESTION,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    connect_anki,
    normalize_answer,
    require_anki_closed,
    strip_html_media,
)
from decks.trivia.jeopardy.popular_works import (
    Card,
    Name,
    answer_keys,
    deck_id,
    is_wordplay,
    load_alive_links,
    load_names,
    load_unstudied,
    matches,
    needs_missing_media,
    write_positions,
)
from decks.trivia.jeopardy.study_optimizer import (
    CardRecord,
    compute_category_stats,
    load_card_stats,
    load_revlog,
    merge_revlog,
    study_priority,
)
from decks.trivia.jeopardy.update_collection import read_tsv

logger = logging.getLogger(__name__)

TSV_PATH: Final[Path] = Path(__file__).parent / "data" / "combined_season1-42.tsv"
ASKED_SINCE_YEAR: Final[int] = 2020  # chosen by the user, 2026-12-29
_REPORT_CARDS: Final[int] = 40
_REPORT_SPANS: Final[tuple[int, ...]] = (300, 1500)
_WORDPLAY_SUBJECT: Final[str] = "Wordplay_Language"


class QueueCard(NamedTuple):
    """A new card with everything its place in the queue depends on."""

    card: Card
    asked: int  # times its answer was the response since ASKED_SINCE_YEAR
    priority: float
    tier: str
    subject: str
    indirect: bool  # wordplay
    broken: bool  # relies on a picture or clip not known to work


class OrderResult(NamedTuple):
    """The new queue: the untouched front, then the reordered rest."""

    front: list[QueueCard]
    rest: list[QueueCard]


def count_asked(tsv_path: Path, since_year: int) -> Counter[str]:
    """Times each normalized answer was the response from `since_year` on."""
    asked: Counter[str] = Counter()
    for row in read_tsv(tsv_path):
        if int(row[TSV_AIR_DATE][:4]) >= since_year:
            asked[normalize_answer(row[TSV_QUESTION])] += 1
    if not asked:
        raise ValueError(f"No clues since {since_year} in {tsv_path}")
    return asked


def is_studied(record: CardRecord) -> bool:
    """True once a card has left the new state."""
    return record["card_type"] != 0


def leading_picks(queue: Sequence[QueueCard], names: Sequence[Name]) -> int:
    """How many cards at the start of the queue are about a popular name.

    `popular_works.py` puts its picks first, so they are the unbroken run at the
    start. Reading them off the queue keeps the picks already made, where choosing
    again would swap in fresh cards for names studied since.
    """
    for index, item in enumerate(queue):
        if not any(matches(name, item.card) for name in names):
            return index
    return len(queue)


def order_by_rounds(
    cards: Iterable[QueueCard], studied_keys: frozenset[str]
) -> list[QueueCard]:
    """Order cards in rounds of one card per answer, most-asked answers first.

    Two spellings are the same answer when they share any `answer_keys` key, so
    "John Adams" is not new after "(John) Adams". Such a card moves back a round.
    """
    by_answer: dict[str, list[QueueCard]] = defaultdict(list)
    for item in cards:
        by_answer[normalize_answer(item.card.answer)].append(item)
    for same in by_answer.values():
        same.sort(key=lambda q: (q.broken, q.indirect, -q.priority, q.card.card_id))
    ranked = sorted(
        by_answer.values(),
        key=lambda same: (-same[0].asked, -same[0].priority, same[0].card.card_id),
    )
    used = set(studied_keys)
    rounds: dict[int, list[QueueCard]] = defaultdict(list)
    for same in ranked:
        keys = set[str]().union(*(answer_keys(q.card.answer) for q in same))
        first_round = 1 if keys & used else 0
        used |= keys
        for turn, item in enumerate(same):
            rounds[first_round + turn].append(item)
    return [item for number in sorted(rounds) for item in rounds[number]]


def build_queue(
    conn: sqlite3.Connection, did: int, asked: Mapping[str, int]
) -> tuple[list[QueueCard], frozenset[str]]:
    """Load the current new-card queue and the answer keys already studied."""
    records = load_card_stats(conn)
    merge_revlog(records, load_revlog(conn))
    subcat_stats, _ = compute_category_stats(records)
    alive = load_alive_links()
    queue: list[QueueCard] = []
    for card in sorted(load_unstudied(conn, did), key=lambda c: c.due):
        record = records[card.card_id]
        accuracy = subcat_stats[record["subcat"] or "Unknown"]["blended_accuracy"]
        queue.append(
            QueueCard(
                card=card,
                asked=asked.get(normalize_answer(card.answer), 0),
                priority=study_priority(card.score, accuracy),
                tier=record["freq_tier"],
                subject=record["subject"],
                indirect=is_wordplay(card),
                broken=needs_missing_media(card, alive),
            )
        )
    if not queue:
        raise ValueError("The deck holds no unstudied cards; nothing to order")
    studied = {cid for cid, record in records.items() if is_studied(record)}
    return queue, load_answer_keys(conn, studied)


def load_answer_keys(conn: sqlite3.Connection, card_ids: set[int]) -> frozenset[str]:
    """Every comparable key of these cards' answers."""
    keys: set[str] = set()
    for card_id in card_ids:
        (flds,) = conn.execute(
            "SELECT n.flds FROM notes n JOIN cards c ON c.nid = n.id WHERE c.id = ?",
            (card_id,),
        ).fetchone()
        keys |= answer_keys(strip_html_media(flds.split("\x1f")[FIELD_ANSWER]))
    return frozenset(keys)


def assign_positions(
    conn: sqlite3.Connection, did: int, result: OrderResult
) -> dict[int, int]:
    """Due positions: the front keeps its own, the rest follow, suspended cards last."""
    last_front = result.front[-1].card.due if result.front else 0
    ordered = [item.card.card_id for item in result.rest]
    placed = {item.card.card_id for item in result.front} | set(ordered)
    ordered += [
        cid
        for (cid,) in conn.execute(
            "SELECT id FROM cards WHERE did = ? AND type = 0 ORDER BY due, id", (did,)
        )
        if cid not in placed
    ]
    return {cid: last_front + place for place, cid in enumerate(ordered, 1)}


def describe_span(label: str, cards: Sequence[QueueCard], known: frozenset[str]) -> str:
    """One Markdown table row: repeats, tiers, wordplay and coverage of a span."""
    used = set(known)
    repeats = covered = 0
    for item in cards:
        keys = answer_keys(item.card.answer)
        if keys & used:
            repeats += 1
        else:
            covered += item.asked
        used |= keys
    tiers = Counter(item.tier for item in cards)
    wordplay = sum(q.indirect or q.subject == _WORDPLAY_SUBJECT for q in cards)
    subjects = Counter(item.subject for item in cards).most_common(5)
    size = len(cards)
    mix = ", ".join(f"{name} {count / size:.0%}" for name, count in subjects)
    return (
        f"| {label} | {repeats / size:.0%} | {tiers['high'] / size:.0%} "
        f"| {(tiers['low'] + tiers['rare']) / size:.0%} | {wordplay / size:.0%} "
        f"| {covered:,} | {mix} |"
    )


def build_report(
    before: Sequence[QueueCard],
    result: OrderResult,
    studied_keys: frozenset[str],
    outcome: str,
) -> str:
    """Markdown report: the outcome, before/after figures and the first cards."""
    known = studied_keys.union(*(answer_keys(q.card.answer) for q in result.front))
    out = [
        "# New-card order",
        "",
        outcome,
        "",
        f"Figures are for the cards after the {len(result.front)} popular-works picks. "
        f"Covers: times the new answers were the response since {ASKED_SINCE_YEAR}.",
        "",
        "| Span | Repeats | High tier | Low or rare | Wordplay | Covers | Subjects |",
        "|---|---|---|---|---|---|---|",
    ]
    for size in _REPORT_SPANS:
        for label, cards in (
            ("before", before[len(result.front) :]),
            ("after", result.rest),
        ):
            out.append(describe_span(f"next {size}, {label}", cards[:size], known))

    def lines(cards: Sequence[QueueCard]) -> list[str]:
        return [
            f"{place}. [{q.card.category}, {q.card.air_date[:4]}, score {q.card.score}, "
            f"asked {q.asked}] {q.card.clue} -> **{q.card.answer}**"
            for place, q in enumerate(cards[:_REPORT_CARDS], 1)
        ]

    out += ["", f"## First {_REPORT_CARDS} cards of the queue", ""]
    out += lines([*result.front, *result.rest])
    out += ["", f"## First {_REPORT_CARDS} cards after the picks", ""]
    out += lines(result.rest)
    return "\n".join(out) + "\n"


def run(db_path: Path, tsv_path: Path, dry_run: bool, report: Path | None) -> None:
    """Order the new cards and (unless `dry_run`) write their positions."""
    require_anki_closed(db_path)
    asked = count_asked(tsv_path, ASKED_SINCE_YEAR)
    conn = connect_anki(db_path)
    try:
        if dry_run:
            conn.execute("PRAGMA query_only = ON")
        did = deck_id(conn)
        queue, studied_keys = build_queue(conn, did, asked)
        picks = leading_picks(queue, load_names())
        if picks == 0:
            logger.warning(
                "No popular-works picks at the front; run popular_works.py after this."
            )
        front, others = queue[:picks], queue[picks:]
        known = studied_keys.union(*(answer_keys(q.card.answer) for q in front))
        result = OrderResult(front, order_by_rounds(others, known))
        positions = assign_positions(conn, did, result)
        if dry_run:
            outcome = (
                f"Dry run: {len(front)} picks stay first; "
                f"{len(positions)} new cards would be ordered after them."
            )
        else:
            rows = write_positions(conn, did, positions)
            # Rewriting ~420K rows leaves free pages that can exceed AnkiWeb's limit.
            conn.execute("VACUUM")
            outcome = (
                f"{len(front)} picks kept first; {rows} card rows rewritten. Review "
                "log, notes, ease and all other card fields: identical before and "
                "after."
            )
    finally:
        conn.close()
    logger.info(outcome)
    if report:
        report.write_text(
            build_report(queue, result, studied_keys, outcome), encoding="utf-8"
        )
        logger.info("Report written to %s", report)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n")[0] if __doc__ else ""
    )
    parser.add_argument("--db", required=True, help="Path to collection.anki2")
    parser.add_argument(
        "--tsv", type=Path, default=TSV_PATH, help="Clue dataset (default: %(default)s)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Write nothing")
    parser.add_argument("--report", type=Path, help="Write a Markdown report here")
    args = parser.parse_args()
    db_path = Path(args.db).expanduser().resolve()
    for path in (db_path, args.tsv):
        if not path.exists():
            parser.error(f"File not found: {path}")
    run(db_path, args.tsv, args.dry_run, args.report)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
