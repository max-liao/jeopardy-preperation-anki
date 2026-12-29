#!/usr/bin/env python3
"""Find the Jeopardy cards whose media links are dead, a batch at a time, and mark them.

Most clues from 2009 on link a picture, clip or recording on j-archive.com/media/,
and about nine in ten of those files are gone. Which ones is not guessable (the
live ones are scattered between the dead), so every URL has to be asked. J-Archive
asks generic agents for a 20 second pause between requests, which makes the full
list of ~25,000 URLs a matter of days. Hence batches: each `check` run asks the
next N URLs, newest clues first, and keeps every answer in data/link_status.json, so
runs resume where the last stopped. `apply` marks the links confirmed dead so far.

  check  ask the site about the next N unchecked URLs (read-only on the collection)
  apply  take the confirmed-dead links out of the clues and mark them for replacement

A dead link becomes plain text and the clue keeps its words:
  clue   <a href="URL">this</a>  ->  this
  Links  URL                     ->  [needs replacement: 2014-03-14_J_24.jpg]
  tags   + link:needs-replacement

Usage:
  python -m decks.trivia.jeopardy.link_checker check [--db PATH] [--batch N]
      [--delay SECONDS] [--status-file PATH]
  python -m decks.trivia.jeopardy.link_checker apply [--db PATH] [--dry-run]
      [--status-file PATH] [--no-backup]

`apply` writes to the collection, so Anki must be closed; it first copies the
collection to <db>.pre-link-marking (once; an existing restore point is kept).
Verdicts are only ever "dead" (404/410), "alive" (200, not a web page) or "unknown"
(anything else: asked again later). Nothing is marked on a guess.
"""

import argparse
import http.client
import json
import logging
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from decks.trivia.jeopardy.jeopardy_consts import (
    ANKI_COLLECTION_PATH,
    FIELD_AIR_DATE,
    FIELD_LINKS,
    FIELD_QUESTION,
    JEOPARDY_NOTETYPE_ID,
    LINK_BACKOFF_HTTP_STATUSES,
    LINK_CHECK_BATCH_DEFAULT,
    LINK_CHECK_DELAY_SECONDS,
    LINK_CHECK_TIMEOUT_SECONDS,
    LINK_CHECK_USER_AGENT,
    LINK_NEEDS_REPLACEMENT_TAG,
    LINK_RESTORE_POINT_SUFFIX,
    LINK_STATUS_NO_RESPONSE,
    LINK_STATUS_PATH_DEFAULT,
    LINK_VERDICT_ALIVE,
    LINK_VERDICT_DEAD,
    LINK_VERDICT_UNKNOWN,
    USN_PENDING,
)
from decks.trivia.jeopardy.jeopardy_db_helpers import (
    connect_anki,
    require_anki_closed,
)
from decks.trivia.jeopardy.jeopardy_link_helpers import (
    add_tag,
    classify_response,
    dead_urls,
    find_anchor_urls,
    find_urls,
    mark_dead_links,
    select_batch,
)
from decks.trivia.jeopardy.jeopardy_types import LinkRecord

logger = logging.getLogger(__name__)

COMMAND_CHECK: Final[str] = "check"
COMMAND_APPLY: Final[str] = "apply"
FIELD_SEPARATOR: Final[str] = "\x1f"
# Pre-filter: only notes that mention a URL are parsed.
URL_MARKER: Final[str] = "http"


def load_link_status(path: Path) -> dict[str, LinkRecord]:
    """The verdicts earlier batches saved (empty before the first batch)."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        known: dict[str, LinkRecord] = json.load(f)
    return known


def save_link_status(path: Path, known: Mapping[str, LinkRecord]) -> None:
    """Write the verdicts atomically, one URL per line so the git diff stays readable."""
    lines = [
        f"{json.dumps(url)}: {json.dumps(known[url], sort_keys=True)}"
        for url in sorted(known)
    ]
    temp = path.with_name(path.name + ".tmp")
    temp.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
    os.replace(temp, path)


def open_read_only(db_path: Path) -> sqlite3.Connection:
    """Open the collection so that nothing can be written, not even a WAL checkpoint."""
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def read_link_dates(db_path: Path) -> dict[str, str]:
    """Every URL a Jeopardy note links, with the newest air date of a clue using it.

    Reads the Links field and the clue's anchors. Read-only, so it is safe with Anki
    running.
    """
    newest: dict[str, str] = {}
    conn = open_read_only(db_path)
    try:
        rows = conn.execute(
            "SELECT flds FROM notes WHERE mid = ? AND flds LIKE ?",
            (JEOPARDY_NOTETYPE_ID, f"%{URL_MARKER}%"),
        )
        for (flds,) in rows:
            fields = flds.split(FIELD_SEPARATOR)
            urls = find_urls(fields[FIELD_LINKS]) + find_anchor_urls(
                fields[FIELD_QUESTION]
            )
            for url in urls:
                newest[url] = max(newest.get(url, ""), fields[FIELD_AIR_DATE])
    finally:
        conn.close()
    return newest


def fetch_status(url: str, timeout: float) -> tuple[int, str]:
    """Ask the site for the URL's headers: (HTTP status, Content-Type).

    Redirects are followed (J-Archive sends http://www. to https://), so the status
    is that of the file itself. No answer at all is status 0.
    """
    request = urllib.request.Request(
        url, method="HEAD", headers={"User-Agent": LINK_CHECK_USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), str(response.headers.get("Content-Type", ""))
    except urllib.error.HTTPError as error:
        return error.code, str(error.headers.get("Content-Type", ""))
    except (OSError, http.client.HTTPException):
        return LINK_STATUS_NO_RESPONSE, ""


def summarize(known: Mapping[str, LinkRecord], total: int) -> str:
    """One line of progress: how many URLs have a verdict, and how they split."""
    counts = Counter(record["verdict"] for record in known.values())
    settled = counts[LINK_VERDICT_ALIVE] + counts[LINK_VERDICT_DEAD]
    return (
        f"{settled:,} of {total:,} URLs settled: {counts[LINK_VERDICT_DEAD]:,} dead, "
        f"{counts[LINK_VERDICT_ALIVE]:,} alive, {counts[LINK_VERDICT_UNKNOWN]:,} "
        "unanswered"
    )


def run_check(args: argparse.Namespace) -> None:
    """Ask the site about the next batch of URLs, saving after every answer."""
    status_path = Path(args.status_file).expanduser()
    known = load_link_status(status_path)
    newest = read_link_dates(Path(args.db).expanduser().resolve())
    batch = select_batch(newest, known, args.batch)
    logger.info(
        "%s. Checking %d URLs, %.0f s apart (about %.0f minutes).",
        summarize(known, len(newest)),
        len(batch),
        args.delay,
        len(batch) * args.delay / 60,
    )
    answered = Counter[str]()
    for position, url in enumerate(batch):
        if position:
            time.sleep(args.delay)
        status, content_type = fetch_status(url, LINK_CHECK_TIMEOUT_SECONDS)
        if status in LINK_BACKOFF_HTTP_STATUSES:
            logger.error(
                "HTTP %d from %s: the site wants us to stop. Ending.", status, url
            )
            raise SystemExit(1)
        verdict = classify_response(status, content_type)
        attempts = known[url]["attempts"] if url in known else 0
        known[url] = LinkRecord(
            verdict=verdict,
            status=status,
            checked=datetime.now(tz=UTC).date().isoformat(),
            attempts=attempts + 1 if verdict == LINK_VERDICT_UNKNOWN else 0,
        )
        save_link_status(status_path, known)
        answered[verdict] += 1
        logger.info("%-7s %3d  %s", verdict, status, url)
    logger.info("Batch done: %s", dict(answered))
    logger.info(summarize(known, len(newest)))


def plan_marking(
    conn: sqlite3.Connection, dead: frozenset[str]
) -> list[tuple[int, str, str]]:
    """(note id, new flds, new tags) for each Jeopardy note with a dead link."""
    changes: list[tuple[int, str, str]] = []
    for note_id, flds, tags in conn.execute(
        "SELECT id, flds, tags FROM notes WHERE mid = ? AND flds LIKE ?",
        (JEOPARDY_NOTETYPE_ID, f"%{URL_MARKER}%"),
    ):
        fields = flds.split(FIELD_SEPARATOR)
        question, links = mark_dead_links(
            fields[FIELD_QUESTION], fields[FIELD_LINKS], dead
        )
        if (question, links) == (fields[FIELD_QUESTION], fields[FIELD_LINKS]):
            continue
        # The tag goes with the marker: a clue that only lost an anchor (its Links
        # field names no such file) was repaired by hand and needs nothing.
        marked = links != fields[FIELD_LINKS]
        fields[FIELD_QUESTION], fields[FIELD_LINKS] = question, links
        changes.append(
            (
                int(note_id),
                FIELD_SEPARATOR.join(fields),
                add_tag(tags, LINK_NEEDS_REPLACEMENT_TAG) if marked else tags,
            )
        )
    return changes


def run_apply(args: argparse.Namespace) -> None:
    """Mark every link confirmed dead so far."""
    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        logger.error("Database not found: %s", db_path)
        sys.exit(1)
    dead = dead_urls(load_link_status(Path(args.status_file).expanduser()))
    logger.info("%d URLs confirmed dead.", len(dead))
    if not args.dry_run:
        require_anki_closed(db_path)
        restore_point = db_path.with_name(db_path.name + LINK_RESTORE_POINT_SUFFIX)
        if not args.no_backup and not restore_point.exists():
            shutil.copy2(db_path, restore_point)
            logger.info("Restore point: %s", restore_point)

    conn = open_read_only(db_path) if args.dry_run else connect_anki(db_path)
    changes = plan_marking(conn, dead)
    logger.info("%d notes carry a dead link.", len(changes))
    if args.dry_run or not changes:
        conn.close()
        return
    now = int(time.time())
    with conn:
        conn.executemany(
            "UPDATE notes SET flds = ?, tags = ?, mod = ?, usn = ? WHERE id = ?",
            [(flds, tags, now, USN_PENDING, nid) for nid, flds, tags in changes],
        )
        conn.execute("UPDATE col SET mod = ?", (now * 1000,))
    conn.close()
    logger.info("✓ Marked %d notes.", len(changes))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, summary in (
        (COMMAND_CHECK, "ask the site about the next batch of URLs"),
        (COMMAND_APPLY, "mark the links confirmed dead"),
    ):
        command = commands.add_parser(name, help=summary)
        command.add_argument("--db", default=ANKI_COLLECTION_PATH)
        command.add_argument("--status-file", default=LINK_STATUS_PATH_DEFAULT)
        if name == COMMAND_CHECK:
            command.add_argument("--batch", type=int, default=LINK_CHECK_BATCH_DEFAULT)
            command.add_argument(
                "--delay",
                type=float,
                default=LINK_CHECK_DELAY_SECONDS,
                help="seconds between requests; J-Archive asks for 20",
            )
        else:
            command.add_argument(
                "--dry-run", action="store_true", help="report without writing"
            )
            command.add_argument("--no-backup", action="store_true")
    return parser


def main() -> None:
    """Main entry point."""
    args = build_parser().parse_args()
    if args.command == COMMAND_CHECK:
        run_check(args)
    else:
        run_apply(args)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
