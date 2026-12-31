#!/usr/bin/env python3
"""Order new cards: likely answers first, weak and strong topics mixed.

Answers are ranked by a fading count: every clue that asked for the answer counts,
and older clues count less. How fast they fade is the rate that would have predicted
past years best. The queue then repeats one weak category, single answers, one strong
category, single answers. Weak and strong come from the user's own first answers.
Cards left over follow in rounds of one card per answer.

Every date, span and cut-off is worked out from the clues and the review log on each
run; see `jeopardy_mix_helpers.py`.

Cards that `popular_works.py` put at the front stay there, in the same positions.
Only `due`, `mod` and `usn` of new cards change, plus `col.mod`; card ease never does.

Usage:
  python -m decks.trivia.jeopardy.new_card_order --db DB --dry-run --report R.md
  python -m decks.trivia.jeopardy.new_card_order --db DB --report R.md
"""

import argparse
import html
import logging
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final, NamedTuple

from decks.trivia.jeopardy.jeopardy_consts import (
    FIELD_ANSWER,
    FIELD_AIR_DATE,
    FIELD_CATEGORY,
    FIELD_ROUND,
    RATING_EASY,
    TSV_AIR_DATE,
    TSV_ANSWER,
    TSV_CATEGORY,
    TSV_QUESTION,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    connect_anki,
    normalize_answer,
    require_anki_closed,
    strip_html_media,
)
from decks.trivia.jeopardy.jeopardy_mix_helpers import (
    DAYS_PER_YEAR,
    MONTHS_PER_YEAR,
    STRENGTHS,
    Asked,
    MixCard,
    MixPlan,
    Strength,
    TopicRecord,
    air_day,
    best_half_life,
    cards_per_year,
    faded_counts,
    is_bible,
    known_rates,
    longest_run,
    main_topic,
    mix_cards,
    split_strengths,
    topic_labels,
    whole_categories,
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
_REPORT_CARDS: Final[int] = 40
_WORDPLAY_SUBJECT: Final[str] = "Wordplay_Language"


class QueueCard(NamedTuple):
    """A new card with everything its place in the queue depends on."""

    card: Card
    answer: str  # normalized
    keys: frozenset[str]  # every comparable spelling of the answer
    asked: float  # faded count of its answer
    priority: float
    tier: str
    subject: str
    indirect: bool  # wordplay
    broken: bool  # relies on a picture or clip not known to work
    topic: str  # the topic that decides its strength
    bible: bool
    group: tuple[str, str, str]  # air date, round, category


class OrderResult(NamedTuple):
    """The new queue: the untouched front, then the reordered rest."""

    front: list[QueueCard]
    rest: list[QueueCard]


class Evidence(NamedTuple):
    """What the data says: how fast clues fade, the pace, and the topics."""

    likely: dict[str, float]  # faded count per answer
    bible_answers: frozenset[str]  # answers asked about mostly in Bible clues
    half_life: int
    tried: dict[int, int]  # later clues found per half-life tried
    pace: int  # new cards started in the last year
    rates: dict[str, float]  # share of first answers known, per topic
    records: dict[str, TopicRecord]
    strengths: dict[str, Strength]
    full_size: int  # cards in a full category


def read_asked(tsv_path: Path) -> list[Asked]:
    """Every clue of the dataset as (day, normalized answer, about the Bible)."""
    asked = [
        Asked(air_day(row[TSV_AIR_DATE]), answer, is_bible(row[TSV_CATEGORY], clue))
        for row in read_tsv(tsv_path)
        if (answer := normalize_answer(row[TSV_QUESTION]))
        and (clue := row[TSV_ANSWER]) is not None
    ]
    if not asked:
        raise ValueError(f"No usable clues in {tsv_path}")
    return asked


def load_first_answers(
    conn: sqlite3.Connection, did: int
) -> dict[int, tuple[int, int]]:
    """When each card of the deck was first answered (ms), and with which button."""
    return {
        cid: (moment, ease)
        for cid, moment, ease in conn.execute(
            "SELECT r.cid, MIN(r.id), r.ease FROM revlog r JOIN cards c ON c.id = r.cid "
            "WHERE c.did = ? AND r.ease > 0 GROUP BY r.cid",
            (did,),
        )
    }


def load_groups(conn: sqlite3.Connection, did: int) -> dict[int, tuple[str, str, str]]:
    """Air date, round and category of every card of the deck."""
    groups: dict[int, tuple[str, str, str]] = {}
    for card_id, flds in conn.execute(
        "SELECT c.id, n.flds FROM cards c JOIN notes n ON n.id = c.nid WHERE c.did = ?",
        (did,),
    ):
        f = flds.split("\x1f")
        groups[card_id] = (
            f[FIELD_AIR_DATE].strip(),
            f[FIELD_ROUND].strip(),
            html.unescape(f[FIELD_CATEGORY]).strip(),
        )
    return groups


def gather_evidence(
    conn: sqlite3.Connection,
    did: int,
    asked: Sequence[Asked],
    records: Mapping[int, CardRecord],
    groups: Mapping[int, tuple[str, str, str]],
) -> Evidence:
    """Work out every weight and cut-off from the clues and the review log."""
    studied = {cid for cid, record in records.items() if is_studied(record)}
    known = load_answer_keys(conn, studied)
    first = load_first_answers(conn, did)
    pace = cards_per_year([moment for moment, _ in first.values()])
    skip = {clue.answer for clue in asked if clue.answer in known}
    half_life, tried = best_half_life(asked, pace, skip)
    today = max(clue.day for clue in asked)
    likely = faded_counts(asked, half_life, today)
    bible = faded_counts((clue for clue in asked if clue.bible), half_life, today)

    labels = {
        cid: topic_labels(group[2], records[cid]["subject"])
        for cid, group in groups.items()
        if cid in records
    }
    knew: Counter[str] = Counter()
    seen: Counter[str] = Counter()
    for cid, (_, button) in first.items():
        for label in labels[cid]:
            seen[label] += 1
            knew[label] += button == RATING_EASY
    topics = {label for found in labels.values() for label in found}
    topic_records = {t: TopicRecord(knew[t], seen[t]) for t in sorted(topics)}
    rates = known_rates(topic_records)
    volume: dict[str, float] = defaultdict(float)
    for cid, found in labels.items():
        years = (today - air_day(groups[cid][0])) / DAYS_PER_YEAR
        volume[main_topic(found, rates)] += 2 ** (-years / half_life)
    full_size = Counter(Counter(groups.values()).values()).most_common(1)[0][0]
    return Evidence(
        likely=likely,
        bible_answers=frozenset(a for a, n in bible.items() if n * 2 > likely[a]),
        half_life=half_life,
        tried=tried,
        pace=pace,
        rates=rates,
        records=topic_records,
        strengths=split_strengths(rates, volume),
        full_size=full_size,
    )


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


def best_card_key(
    item: QueueCard, bible_answers: frozenset[str]
) -> tuple[bool, bool, bool, float, int]:
    """Sort key that puts an answer's best card first.

    Working media, then a Bible clue for a Bible answer, then direct clues, then
    score with the weak-area boost.
    """
    wrong_sense = item.answer in bible_answers and not item.bible
    return (
        item.broken,
        wrong_sense,
        item.indirect,
        -item.priority,
        item.card.card_id,
    )


def order_by_rounds(
    cards: Iterable[QueueCard],
    studied_keys: frozenset[str],
    bible_answers: frozenset[str],
) -> list[QueueCard]:
    """Order cards in rounds of one card per answer, most-asked answers first.

    Two spellings are the same answer when they share any `answer_keys` key, so
    "John Adams" is not new after "(John) Adams". Such a card moves back a round.
    """
    by_answer: dict[str, list[QueueCard]] = defaultdict(list)
    for item in cards:
        by_answer[item.answer].append(item)
    for same in by_answer.values():
        same.sort(key=lambda q: best_card_key(q, bible_answers))
    ranked = sorted(
        by_answer.values(),
        key=lambda same: (-same[0].asked, -same[0].priority, same[0].card.card_id),
    )
    used = set(studied_keys)
    rounds: dict[int, list[QueueCard]] = defaultdict(list)
    for same in ranked:
        keys = set[str]().union(*(q.keys for q in same))
        first_round = 1 if keys & used else 0
        used |= keys
        for turn, item in enumerate(same):
            rounds[first_round + turn].append(item)
    return [item for number in sorted(rounds) for item in rounds[number]]


def build_queue(
    conn: sqlite3.Connection,
    did: int,
    records: dict[int, CardRecord],
    groups: Mapping[int, tuple[str, str, str]],
    evidence: Evidence,
) -> list[QueueCard]:
    """The current new-card queue, with what each card's place depends on."""
    subcat_stats, _ = compute_category_stats(records)
    alive = load_alive_links()
    queue: list[QueueCard] = []
    for card in sorted(load_unstudied(conn, did), key=lambda c: c.due):
        record = records[card.card_id]
        group = groups[card.card_id]
        answer = normalize_answer(card.answer)
        accuracy = subcat_stats[record["subcat"] or "Unknown"]["blended_accuracy"]
        queue.append(
            QueueCard(
                card=card,
                answer=answer,
                keys=frozenset(answer_keys(card.answer)),
                asked=evidence.likely.get(answer, 0.0),
                priority=study_priority(card.score, accuracy),
                tier=record["freq_tier"],
                subject=record["subject"],
                indirect=is_wordplay(card),
                broken=needs_missing_media(card, alive),
                topic=main_topic(
                    topic_labels(group[2], record["subject"]), evidence.rates
                ),
                bible=is_bible(group[2], card.clue),
                group=group,
            )
        )
    if not queue:
        raise ValueError("The deck holds no unstudied cards; nothing to order")
    return queue


def order_by_mix(
    cards: Sequence[QueueCard], known: frozenset[str], evidence: Evidence
) -> tuple[list[QueueCard], MixPlan]:
    """Mix whole categories and single answers; leftovers follow in rounds."""
    by_answer: dict[str, list[QueueCard]] = defaultdict(list)
    for item in cards:
        by_answer[item.answer].append(item)
    best = [
        min(same, key=lambda q: best_card_key(q, evidence.bible_answers))
        for same in by_answer.values()
    ]
    best.sort(key=lambda q: (-q.asked, -q.priority, q.card.card_id))
    facts = {item.card.card_id: to_mix_card(item) for item in cards}
    plan = mix_cards(
        [facts[item.card.card_id] for item in best],
        whole_categories(facts.values(), evidence.full_size, evidence.likely, known),
        evidence.strengths,
        known,
    )
    by_id = {item.card.card_id: item for item in cards}
    placed = [by_id.pop(card_id) for card_id, _ in plan.cards]
    used = known.union(*(q.keys for q in placed))
    return placed + order_by_rounds(by_id.values(), used, evidence.bible_answers), plan


def to_mix_card(item: QueueCard) -> MixCard:
    """The part of a queue card the mix looks at."""
    return MixCard(
        card_id=item.card.card_id,
        answer=item.answer,
        keys=item.keys,
        group=item.group,
        topic=item.topic,
        bible=item.bible,
        broken=item.broken,
        due=item.card.due,
    )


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


def describe_span(
    label: str,
    cards: Sequence[QueueCard],
    known: frozenset[str],
    slots: Mapping[int, Strength],
    strengths: Mapping[str, Strength],
) -> str:
    """One Markdown table row: repeats, likely asks, balance and Bible answers."""
    used = set(known)
    repeats = 0
    likely = 0.0
    for item in cards:
        keys = item.keys
        if keys & used:
            repeats += 1
        else:
            likely += item.asked
        used |= keys
    sequence = [slots.get(q.card.card_id, strengths[q.topic]) for q in cards]
    share = Counter(sequence)
    size = len(cards)
    balance = " / ".join(f"{share[s] / size:.0%}" for s in STRENGTHS)
    wordplay = sum(q.indirect or q.subject == _WORDPLAY_SUBJECT for q in cards)
    return (
        f"| {label} | {size:,} | {repeats / size:.0%} | {likely:,.0f} | {balance} "
        f"| {longest_run(sequence, Strength.WEAK)} | {wordplay / size:.0%} "
        f"| {sum(q.bible for q in cards)} |"
    )


def describe_evidence(evidence: Evidence, plan: MixPlan) -> list[str]:
    """Markdown lines: the values worked out from the data on this run."""
    tried = ", ".join(f"{y} years {n:,}" for y, n in evidence.tried.items())
    out = [
        "## Worked out from the data",
        "",
        f"- A clue counts half after **{evidence.half_life} years**. Later clues each "
        f"fade would have found, predicting every past year: {tried}.",
        f"- Study pace: **{evidence.pace:,}** new cards in the last year of study.",
        f"- A full category has {evidence.full_size} cards; it is shown whole when "
        "more than half are still new and playable.",
        "",
        "| Topic | Knew at first sight | Adjusted | Strength | Whole categories |",
        "|---|---|---|---|---|",
    ]
    for topic in sorted(evidence.strengths, key=lambda t: evidence.rates[t]):
        record = evidence.records[topic]
        out.append(
            f"| {topic} | {record.knew} of {record.seen} | {evidence.rates[topic]:.0%} "
            f"| {evidence.strengths[topic]} | {plan.categories[topic]:,} |"
        )
    return out


def build_report(
    before: Sequence[QueueCard],
    result: OrderResult,
    known: frozenset[str],
    evidence: Evidence,
    plan: MixPlan,
    outcome: str,
) -> str:
    """Markdown report: the outcome, before/after figures and the first cards."""
    slots = dict(plan.cards)
    out = [
        "# New-card order",
        "",
        outcome,
        "",
        f"Figures are for the cards after the {len(result.front)} popular-works picks. "
        "Likely asks: faded count of the new answers.",
        "",
        "| Span | Cards | Repeats | Likely asks | Weak / middling / strong "
        "| Longest weak run | Wordplay | Bible |",
        "|---|---|---|---|---|---|---|---|",
    ]
    month = max(evidence.pace // MONTHS_PER_YEAR, 1)
    for span, size in (("next month", month), ("next year", evidence.pace)):
        for label, cards, places in (
            ("before", before[len(result.front) :], {}),
            ("after", result.rest, slots),
        ):
            out.append(
                describe_span(
                    f"{span}, {label}", cards[:size], known, places, evidence.strengths
                )
            )
    out += ["", *describe_evidence(evidence, plan)]
    out += ["", f"## First {_REPORT_CARDS} cards after the picks", ""]
    out += [
        f"{place}. ({slots.get(q.card.card_id, 'later')}) [{q.card.category}, "
        f"{q.card.air_date[:4]}, likely {q.asked:.1f}] {q.card.clue} "
        f"-> **{q.card.answer}**"
        for place, q in enumerate(result.rest[:_REPORT_CARDS], 1)
    ]
    return "\n".join(out) + "\n"


def run(db_path: Path, tsv_path: Path, dry_run: bool, report: Path | None) -> None:
    """Order the new cards and (unless `dry_run`) write their positions."""
    require_anki_closed(db_path)
    asked = read_asked(tsv_path)
    conn = connect_anki(db_path)
    try:
        if dry_run:
            conn.execute("PRAGMA query_only = ON")
        did = deck_id(conn)
        records = load_card_stats(conn)
        merge_revlog(records, load_revlog(conn))
        groups = load_groups(conn, did)
        evidence = gather_evidence(conn, did, asked, records, groups)
        queue = build_queue(conn, did, records, groups, evidence)
        picks = leading_picks(queue, load_names())
        if picks == 0:
            logger.warning(
                "No popular-works picks at the front; run popular_works.py after this."
            )
        front, others = queue[:picks], queue[picks:]
        studied = {cid for cid, record in records.items() if is_studied(record)}
        known = load_answer_keys(conn, studied).union(*(q.keys for q in front))
        ordered, plan = order_by_mix(others, known, evidence)
        result = OrderResult(front, ordered)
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
            build_report(queue, result, known, evidence, plan, outcome),
            encoding="utf-8",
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
