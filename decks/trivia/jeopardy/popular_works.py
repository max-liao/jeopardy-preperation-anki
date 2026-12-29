#!/usr/bin/env python3
"""Move cards about the most-asked works and people to the front of the new queue.

`data/popular_works.json` lists the most-asked operas, films, books, plays,
authors, directors, composers and visual artists. For each name, two unstudied
cards of the Smart Prep deck (testing different facts) are placed ahead of every
other new card, most-asked names first. All other new cards keep their relative
order. Only `due`, `mod` and `usn` of new cards in that deck change, plus
`col.mod`.

`study_optimizer.py` rewrites `due` for every new card, so rerun this after it.

Usage:
  python -m decks.trivia.jeopardy.popular_works --db DB --dry-run --report R.md
  python -m decks.trivia.jeopardy.popular_works --db DB --report R.md
"""

import argparse
import json
import logging
import re
import sqlite3
import time
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Final, NamedTuple, NotRequired, TypedDict

from decks.trivia.jeopardy.jeopardy_consts import (
    DECK_TARGET_NAME,
    FIELD_AIR_DATE,
    FIELD_ANSWER,
    FIELD_CATEGORY,
    FIELD_LINKS,
    FIELD_QUESTION,
    LINK_NEEDS_REPLACEMENT_TAG,
    LINK_STATUS_PATH_DEFAULT,
    LINK_VERDICT_ALIVE,
    USN_PENDING,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    connect_anki,
    normalize_answer,
    require_anki_closed,
    strip_html_media,
)
from decks.trivia.jeopardy.verify_refresh import hash_rows

logger = logging.getLogger(__name__)

LISTS_PATH: Final[Path] = Path(__file__).parent / "data" / "popular_works.json"
CARDS_PER_NAME: Final[int] = 2
MIN_PAIR_GAP: Final[int] = 50
# Within-type ranks emitted together (first cards, then second cards): large
# enough that a name's two cards end up at least MIN_PAIR_GAP apart.
RANKS_PER_WAVE: Final[int] = 8
# Two clues sharing this much of the shorter one's content words test one fact.
SAME_FACT_OVERLAP: Final[float] = 0.3
_FREQ_FIELD: Final[int] = 14
_SCORE_RE: Final[re.Pattern[str]] = re.compile(r'class="fq [^"]*">(\d+)<')
_MISSING_MEDIA_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:seen|heard|shown|pictured) here\b|\bhere'?s a (?:clip|picture)\b", re.I
)
_WORDPLAY_CATEGORY_RE: Final[re.Pattern[str]] = re.compile(
    r'["&]|rhym|anagram|before|hidden|letter|puns?\b|word|crossword|starts? with', re.I
)
_WORDPLAY_TAG: Final[str] = "subject:Wordplay_Language"
_STOPWORDS: Final[frozenset[str]] = frozenset(
    "this that these those with from about into over after before when where which "
    "whose what who his her its their was were has have had the and for not but "
    "one two name named title titled called here".split()
)

# Words that show a clue is about the work or person, for ambiguous names.
CONTEXTS: Final[dict[str, re.Pattern[str]]] = {
    kind: re.compile(pattern, re.I)
    for kind, pattern in {
        "opera": r"opera|aria\b|libretto|soprano|tenor|baritone|composer|overture"
        r"|verdi|puccini|mozart|wagner|rossini|bizet|gilbert|sullivan|britten"
        r"|gounod|bellini|donizetti",
        "film": r"\bfilm|movie|flick|cinema|oscar|director|directed|\bstarr|\bstars?\b"
        r"|screen|hollywood|box.office|sequel|remake|spielberg|disney|pixar|animated",
        "book": r"novel|\bbook|author|wrote|written|writer|literar|chapter|publish"
        r"|bible|testament|dickens|poem|hero\b|narrat",
        "play": r"\bplay|drama|broadway|stage\b|musical|\bact\b|\btony\b|theat"
        r"|shakespear|tragedy|comedy|opera|ballet|ibsen|shaw|composer|lyric",
        "author": r"poet|poem|wrote|writ|author|novel|story|stories",
        "director": r"direct|\bfilm|movie|oscar",
        "composer": r"compos|music|symphon|opera|concerto|sonata|ragtime|fugue",
        "artist": r"paint|artist|sculpt|portrait|canvas|museum|mural|\bart\b|fresco"
        r"|draw|etching|engrav",
    }.items()
}


class Name(TypedDict):
    """One reviewed entry of `popular_works.json`."""

    name: str
    type: str
    aliases: list[str]
    context_aliases: list[str]  # counted only when the clue matches CONTEXTS[type]
    since_2015: int
    total: int
    mentions: int
    rank: int
    angles: NotRequired[list[str]]  # regexes: take one card per angle
    extra: NotRequired[bool]  # included although below the top 25
    exclude: NotRequired[str]  # regex that rules a context alias out
    namesakes: NotRequired[str]  # regex: responses that are someone else


class Card(NamedTuple):
    """An unstudied Smart Prep card."""

    card_id: int
    due: int
    answer: str
    clue: str
    category: str
    air_date: str
    score: int
    links: str
    tags: str


def fold(text: str) -> str:
    """Casefold, strip accents and straighten quotes."""
    decomposed = unicodedata.normalize("NFKD", text.replace("’", "'"))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def answer_keys(text: str) -> set[str]:
    """Comparable keys for a response.

    "(Arthur) Miller" yields both "miller" and "arthur miller", so a full-name
    alias matches it without ever matching a bare surname alias by accident.
    """
    keys: set[str] = set()
    for variant in (text, text.replace("(", "").replace(")", "")):
        key = normalize_answer(fold(variant)).replace("&", "and")
        key = " ".join(re.sub(r"[\"“”]", "", key).replace("-", " ").split())
        if key:
            keys.add(key)
    return keys


def matches(name: Name, card: Card) -> bool:
    """True when the card's response is this name, in this name's sense."""
    namesakes = name.get("namesakes")
    if namesakes and re.search(namesakes, card.answer, re.I):
        return False
    keys = answer_keys(card.answer)
    if keys & set().union(*(answer_keys(a) for a in name["aliases"])):
        return True
    strict = set().union(*(answer_keys(a) for a in name["context_aliases"]))
    return bool(keys & strict) and in_context(name, card)


def in_context(name: Name, card: Card) -> bool:
    """True when the clue is about the name's work or person, not a namesake."""
    text = f"{card.category} {card.clue}"
    exclude = name.get("exclude")
    if exclude and re.search(exclude, f"{card.answer} {text}", re.I):
        return False
    return bool(CONTEXTS[name["type"]].search(text))


def needs_missing_media(card: Card, alive_links: frozenset[str]) -> bool:
    """True when the clue relies on a picture or clip not known to still exist."""
    if LINK_NEEDS_REPLACEMENT_TAG in card.tags.split():
        return True
    urls = re.findall(r"https?://[^\s\"'<>,\]]+", card.links)
    if urls:
        return not all(url in alive_links for url in urls)
    return bool(_MISSING_MEDIA_RE.search(card.clue))


def is_wordplay(card: Card) -> bool:
    """True when the clue reads as a word puzzle rather than a direct question."""
    return _WORDPLAY_TAG in card.tags.split() or bool(
        _WORDPLAY_CATEGORY_RE.search(card.category)
    )


def _content_words(clue: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", fold(clue))
    return {w[:5] for w in words if len(w) > 2 and w not in _STOPWORDS}


def same_fact(a: str, b: str) -> bool:
    """True when two clues share so many content words they test one fact."""
    words_a, words_b = _content_words(a), _content_words(b)
    shorter = min(len(words_a), len(words_b))
    return shorter == 0 or len(words_a & words_b) / shorter >= SAME_FACT_OVERLAP


def pick_cards(name: Name, candidates: Sequence[Card]) -> list[Card]:
    """Choose up to two cards for a name that test different facts.

    Direct clues beat wordplay, then higher Frequency Score, then newer date.
    A name with `angles` takes one card per angle first.
    """
    ranked = sorted(candidates, key=lambda c: c.card_id)
    ranked.sort(key=lambda c: c.air_date, reverse=True)
    ranked.sort(key=lambda c: (is_wordplay(c), -c.score))
    picks: list[Card] = []

    def take(pool: Sequence[Card]) -> None:
        for card in pool:
            if len(picks) < CARDS_PER_NAME and all(
                card.card_id != p.card_id and not same_fact(card.clue, p.clue)
                for p in picks
            ):
                picks.append(card)
                return

    for angle in name.get("angles", []):
        pattern = re.compile(angle, re.I)
        take([c for c in ranked if pattern.search(f"{c.category} {c.clue}")])
    for _ in range(CARDS_PER_NAME - len(picks)):
        take(ranked)
    return picks


def order_cards(picked: Sequence[tuple[Name, list[Card]]]) -> list[tuple[Name, Card]]:
    """Order the picks: most-asked first, types mixed, pairs far apart.

    Names go in waves of `RANKS_PER_WAVE` ranks, round-robin across types. A wave
    lists every name's first card, then every name's second card in the same
    order. A short last wave is merged into the one before it.
    """
    types = list(dict.fromkeys(name["type"] for name, _ in picked))
    with_cards = sorted(
        (p for p in picked if p[1]),
        key=lambda p: (p[0]["rank"], types.index(p[0]["type"])),
    )
    waves: list[list[tuple[Name, list[Card]]]] = []
    for entry in with_cards:
        number = (entry[0]["rank"] - 1) // RANKS_PER_WAVE
        while len(waves) <= number:
            waves.append([])
        waves[number].append(entry)
    waves = [w for w in waves if w]
    if len(waves) > 1 and len(waves[-1]) < MIN_PAIR_GAP + len(types):
        last = waves.pop()
        waves[-1].extend(last)
    ordered: list[tuple[Name, Card]] = []
    for wave in waves:
        for turn in range(CARDS_PER_NAME):
            ordered += [(n, cards[turn]) for n, cards in wave if len(cards) > turn]
    return ordered


def new_positions(
    front: Sequence[int], others: Sequence[tuple[int, int]]
) -> dict[int, int]:
    """Due positions that put `front` ahead of every other new card.

    The front cards take the free positions just below the first other card. Only
    when there is no room are the others shifted up, all by the same amount.

    Args:
        front: card ids, in the order they should be studied
        others: (card id, due) of every other new card in the deck

    Returns:
        card id -> due, for every card in `front` and `others`
    """
    first_other = min((due for _, due in others), default=len(front) + 1)
    start = first_other - len(front)
    shift = max(0, 1 - start)
    positions = {cid: start + shift + i for i, cid in enumerate(front)}
    positions.update({cid: due + shift for cid, due in others})
    return positions


def deck_id(conn: sqlite3.Connection) -> int:
    """Id of the Smart Prep deck (exact name, so never Archive or another deck)."""
    for did, name in conn.execute("SELECT id, name FROM decks"):
        if name == DECK_TARGET_NAME:
            return int(did)
    raise ValueError(f"Deck not found: {DECK_TARGET_NAME}")


def load_unstudied(conn: sqlite3.Connection, did: int) -> list[Card]:
    """Unstudied, unsuspended cards of the deck."""
    cursor = conn.execute(
        "SELECT c.id, c.due, n.flds, n.tags FROM cards c JOIN notes n ON n.id = c.nid "
        "WHERE c.did = ? AND c.type = 0 AND c.queue = 0 AND c.reps = 0",
        (did,),
    )
    cards: list[Card] = []
    for card_id, due, flds, tags in cursor:
        f = flds.split("\x1f")
        score = _SCORE_RE.search(f[_FREQ_FIELD]) if len(f) > _FREQ_FIELD else None
        cards.append(
            Card(
                card_id=card_id,
                due=due,
                answer=strip_html_media(f[FIELD_ANSWER]),
                clue=strip_html_media(f[FIELD_QUESTION]),
                category=f[FIELD_CATEGORY],
                air_date=f[FIELD_AIR_DATE],
                score=int(score.group(1)) if score else 0,
                links=f"{f[FIELD_LINKS]} {f[FIELD_QUESTION]}",
                tags=tags,
            )
        )
    return cards


def select(
    names: Sequence[Name], cards: Sequence[Card], alive_links: frozenset[str]
) -> list[tuple[Name, list[Card]]]:
    """Pick cards for every name; a card serves at most one name."""
    by_key: dict[str, list[Card]] = {}
    for card in cards:
        for key in answer_keys(card.answer):
            by_key.setdefault(key, []).append(card)
    used: set[int] = set()
    picked: list[tuple[Name, list[Card]]] = []
    for name in names:
        keys = set().union(
            *(answer_keys(a) for a in name["aliases"] + name["context_aliases"])
        )
        pool = {c.card_id: c for k in keys for c in by_key.get(k, [])}
        usable = [
            c
            for c in pool.values()
            if c.card_id not in used
            and matches(name, c)
            and not needs_missing_media(c, alive_links)
        ]
        chosen = pick_cards(name, usable)
        used.update(c.card_id for c in chosen)
        picked.append((name, chosen))
    return picked


def protected_fingerprint(conn: sqlite3.Connection, did: int) -> dict[str, str]:
    """Hash everything this script must not change.

    That is the review log, the notes, and every card column except
    `due`, `mod` and `usn` of the deck's new cards.
    """
    columns = [row[1] for row in conn.execute("PRAGMA table_info(cards)")]
    masked = [
        f"CASE WHEN did = {int(did)} AND type = 0 THEN NULL ELSE {c} END"
        if c in ("due", "mod", "usn")
        else c
        for c in columns
    ]
    queries = {
        "revlog": "SELECT * FROM revlog ORDER BY id",
        "notes": "SELECT * FROM notes ORDER BY id",
        "cards": f"SELECT {', '.join(masked)} FROM cards ORDER BY id",
    }
    return {name: hash_rows(conn.execute(sql)) for name, sql in queries.items()}


def write_positions(
    conn: sqlite3.Connection, did: int, positions: dict[int, int]
) -> int:
    """Write changed positions in one transaction, rolled back if anything else moved.

    Returns:
        Number of card rows rewritten
    """
    current = dict(
        conn.execute("SELECT id, due FROM cards WHERE did = ? AND type = 0", (did,))
    )
    changed = [(due, cid) for cid, due in positions.items() if current[cid] != due]
    if not changed:
        return 0
    now = int(time.time())
    before = protected_fingerprint(conn, did)
    with conn:
        conn.executemany(
            "UPDATE cards SET due = ?, mod = ?, usn = ? WHERE id = ?",
            [(due, now, USN_PENDING, cid) for due, cid in changed],
        )
        conn.execute("UPDATE col SET mod = ?", (int(time.time() * 1000),))
        if protected_fingerprint(conn, did) != before:
            raise RuntimeError("Protected study data changed; rolled back")
    return len(changed)


def load_names(path: Path = LISTS_PATH) -> list[Name]:
    """Read the reviewed lists."""
    return json.loads(path.read_text(encoding="utf-8"))["names"]


def load_alive_links(path: Path = Path(LINK_STATUS_PATH_DEFAULT)) -> frozenset[str]:
    """URLs the link checker found working."""
    if not path.exists():
        return frozenset()
    status = json.loads(path.read_text(encoding="utf-8"))
    return frozenset(
        url for url, info in status.items() if info["verdict"] == LINK_VERDICT_ALIVE
    )


def build_report(
    picked: Sequence[tuple[Name, list[Card]]],
    ordered: Sequence[tuple[Name, Card]],
    outcome: str,
) -> str:
    """Markdown report: lists, the first 40 cards, the Salome cards and the outcome."""

    def line(card: Card) -> str:
        return (
            f"[{card.category}, {card.air_date[:4]}, score {card.score}] "
            f"{card.clue} -> **{card.answer}**"
        )

    out = ["# Most-asked works and people", "", outcome, ""]
    for kind in dict.fromkeys(n["type"] for n, _ in picked):
        out += [
            f"## {kind}",
            "",
            "| rank | name | since 2015 | all time | mentions | cards |",
            "|---|---|---|---|---|---|",
        ]
        out += [
            f"| {n['rank']}{' (extra)' if n.get('extra') else ''} | {n['name']} "
            f"| {n['since_2015']} | {n['total']} | {n['mentions']} | {len(c)} |"
            for n, c in picked
            if n["type"] == kind
        ]
        out.append("")
    out += ["## First 40 cards", ""]
    out += [f"{i}. {n['name']}: {line(c)}" for i, (n, c) in enumerate(ordered[:40], 1)]
    out += ["", "## Salome", ""]
    out += [
        f"- position {i}: {line(c)}"
        for i, (n, c) in enumerate(ordered, 1)
        if n["name"] == "Salome"
    ]
    out += ["", "## All picks", ""]
    out += [f"{i}. {n['name']}: {line(c)}" for i, (n, c) in enumerate(ordered, 1)]
    return "\n".join(out) + "\n"


def run(db_path: Path, dry_run: bool, report: Path | None) -> None:
    """Pick, order and (unless `dry_run`) write the front of the new-card queue."""
    if dry_run:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
        conn.create_collation("unicase", lambda a, b: (a > b) - (a < b))
    else:
        require_anki_closed(db_path)
        conn = connect_anki(db_path)
    try:
        did = deck_id(conn)
        picked = select(load_names(), load_unstudied(conn, did), load_alive_links())
        ordered = order_cards(picked)
        front = [card.card_id for _, card in ordered]
        chosen = set(front)
        others = [
            (cid, due)
            for cid, due in conn.execute(
                "SELECT id, due FROM cards WHERE did = ? AND type = 0", (did,)
            )
            if cid not in chosen
        ]
        positions = new_positions(front, others)
        if dry_run:
            outcome = f"Dry run: {len(front)} cards would move to the front."
        else:
            rows = write_positions(conn, did, positions)
            outcome = (
                f"{len(front)} cards at the front; {rows} card rows rewritten. "
                "Review log, notes and all other card fields: identical before and "
                "after."
            )
    finally:
        conn.close()
    logger.info(outcome)
    if report:
        report.write_text(build_report(picked, ordered, outcome), encoding="utf-8")
        logger.info("Report written to %s", report)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n")[0] if __doc__ else ""
    )
    parser.add_argument("--db", required=True, help="Path to collection.anki2")
    parser.add_argument("--dry-run", action="store_true", help="Write nothing")
    parser.add_argument("--report", type=Path, help="Write a Markdown report here")
    args = parser.parse_args()
    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        parser.error(f"Database not found: {db_path}")
    run(db_path, args.dry_run, args.report)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
