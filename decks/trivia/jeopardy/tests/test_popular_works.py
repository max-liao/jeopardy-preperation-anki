"""Tests for moving the most-asked works and people to the front of the queue."""

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from decks.trivia.jeopardy import popular_works as pw
from decks.trivia.jeopardy.jeopardy_consts import (
    DECK_TARGET_NAME,
    FIELD_ANSWER,
    FIELD_QUESTION,
    TOTAL_FIELDS,
)
from decks.trivia.jeopardy.tests.db_fixtures import create_collection_schema

DECK_ID = 7


def make_name(
    name: str, rank: int = 1, kind: str = "opera", **extra: object
) -> pw.Name:
    entry: pw.Name = {
        "name": name,
        "type": kind,
        "aliases": [name],
        "context_aliases": [],
        "since_2015": 1,
        "total": 1,
        "mentions": 0,
        "rank": rank,
    }
    entry.update(extra)  # type: ignore[typeddict-item]
    return entry


def make_card(
    card_id: int, clue: str, answer: str = "Salome", **extra: object
) -> pw.Card:
    card = pw.Card(card_id, card_id, answer, clue, "CLUES", "2020-01-01", 50, "", "")
    return card._replace(**extra)


def test_aliases_match_variants_but_not_bare_surnames() -> None:
    boheme = make_name("La Bohème")
    warhol = make_name("Andy Warhol", kind="artist")
    miller = make_name("Arthur Miller", kind="author")
    assert pw.matches(boheme, make_card(1, "x", "La Boheme"))
    assert pw.matches(warhol, make_card(1, "x", "(Andy) Warhol"))
    assert pw.matches(miller, make_card(1, "x", "(Arthur) Miller"))
    assert not pw.matches(miller, make_card(1, "x", "Miller"))


def test_ambiguous_name_needs_context() -> None:
    up = make_name("Up", kind="film", aliases=[], context_aliases=["Up"])
    assert pw.matches(up, make_card(1, "This Pixar movie has balloons", "Up"))
    assert not pw.matches(up, make_card(1, "Opposite of down", "Up"))


def test_picks_direct_distinct_high_scoring_clues() -> None:
    cards = [
        make_card(1, "Herod's stepdaughter danced for the Baptist's head", score=90),
        make_card(
            2, "Herod's stepdaughter danced for the head of the Baptist", score=80
        ),
        make_card(3, "Strauss shocked Dresden in 1905 with this work", score=40),
        make_card(4, "Rhyming puzzle", score=99, category="RHYME TIME"),
    ]
    assert [c.card_id for c in pw.pick_cards(make_name("Salome"), cards)] == [1, 3]


def test_angles_take_one_card_each() -> None:
    cards = [
        make_card(1, "A biblical dancer", score=99),
        make_card(2, "Oscar Wilde wrote this play in French", score=20),
        make_card(3, "Richard Strauss set it to music", score=10),
    ]
    name = make_name("Salome", angles=["opera|strauss", "wilde|play"])
    assert [c.card_id for c in pw.pick_cards(name, cards)] == [3, 2]


def test_missing_media_is_skipped_unless_link_works() -> None:
    url = "http://www.j-archive.com/media/a.jpg"
    linked = make_card(1, "this place", links=url)
    assert pw.needs_missing_media(linked, frozenset())
    assert not pw.needs_missing_media(linked, frozenset({url}))
    assert pw.needs_missing_media(make_card(2, "The man seen here"), frozenset())


def test_order_spaces_pairs_mixes_types_and_leads_with_top_ranks() -> None:
    picked = [
        (
            make_name(f"{kind}{rank}", rank, kind),
            [make_card(k * 1000 + rank * 10 + i, "c") for i in range(2)],
        )
        for k, kind in enumerate(
            [
                "opera",
                "film",
                "book",
                "play",
                "author",
                "director",
                "composer",
                "artist",
            ]
        )
        for rank in range(1, 26)
    ]
    ordered = pw.order_cards(picked)
    assert len(ordered) == 400
    assert len({n["type"] for n, _ in ordered[:8]}) == 8
    assert all(n["rank"] == 1 for n, _ in ordered[:8])
    seen: dict[str, int] = {}
    for position, (name, _) in enumerate(ordered):
        if name["name"] in seen:
            assert position - seen[name["name"]] >= pw.MIN_PAIR_GAP
        seen[name["name"]] = position


def test_positions_keep_other_order_and_shift_only_without_room() -> None:
    roomy = pw.new_positions([9, 8], [(1, 100), (2, 105)])
    assert roomy == {9: 98, 8: 99, 1: 100, 2: 105}
    tight = pw.new_positions([9, 8], [(1, 1), (2, 5)])
    assert tight == {9: 1, 8: 2, 1: 3, 2: 7}


def build_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    create_collection_schema(conn)
    conn.execute("CREATE TABLE decks (id INTEGER, name TEXT)")
    conn.execute("CREATE TABLE col (mod INTEGER)")
    conn.execute("INSERT INTO col VALUES (0)")
    conn.execute("INSERT INTO decks VALUES (?, ?)", (DECK_ID, DECK_TARGET_NAME))
    rows = [(1, "Other", DECK_ID), (2, "Salome", DECK_ID), (3, "Salome", 99)]
    for nid, answer, did in rows:
        fields = [""] * (TOTAL_FIELDS + 2)
        fields[FIELD_ANSWER], fields[FIELD_QUESTION] = answer, f"clue {nid}"
        conn.execute(
            "INSERT INTO notes (id, tags, flds) VALUES (?, '', ?)",
            (nid, "\x1f".join(fields)),
        )
        conn.execute(
            "INSERT INTO cards (id, nid, did, mod, usn, type, queue, due, reps) "
            "VALUES (?, ?, ?, 0, 0, 0, 0, ?, 0)",
            (nid, nid, did, 10 * nid),
        )
    conn.commit()
    conn.close()


def test_run_moves_only_new_positions_and_repeats_identically(tmp_path: Path) -> None:
    with patch.object(pw, "load_names", lambda: [make_name("Salome")]):
        db = tmp_path / "collection.anki2"
        build_db(db)
        query = "SELECT id, due, mod, usn FROM cards ORDER BY id"

        pw.run(db, dry_run=False, report=tmp_path / "report.md")
        with closing(sqlite3.connect(db)) as conn:
            first = conn.execute(query).fetchall()
        pw.run(db, dry_run=False, report=None)
        with closing(sqlite3.connect(db)) as conn:
            second = conn.execute(query).fetchall()

    assert first[0] == (1, 10, 0, 0)  # other new card untouched
    assert first[1][1] == 9 and first[1][3] == -1
    assert first[2] == (3, 30, 0, 0)  # another deck untouched
    assert second == first


def test_exclude_rules_out_a_namesake() -> None:
    leonardo = make_name(
        "Leonardo da Vinci",
        kind="artist",
        aliases=[],
        context_aliases=["Leonardo"],
        exclude="DiCaprio",
    )
    assert pw.matches(leonardo, make_card(1, "He painted it", "Leonardo"))
    assert not pw.matches(leonardo, make_card(1, "Art", "Leonardo (DiCaprio)"))
