"""Command line: status, plan, apply, revert.

Usage: python -m decks.language <command> (with Anki open)
"""

import argparse
import logging
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Final

from anki_common.anki_connect import AnkiConnectClient
from anki_common.anki_types import AnkiConnectError, AnkiUnreachableError
from decks.language.audio.audio_consts import CACHE_DIR
from decks.language.audio.google import GoogleAudioEngine
from decks.language.audio.proposer import AudioProposer
from decks.language.engine.apply import apply_run
from decks.language.engine.plan import build_plan
from decks.language.engine.revert import revert_run
from decks.language.french.profile import PROFILE as FRENCH
from decks.language.language_consts import (
    BACKUP_MAX_AGE_SECONDS,
    BACKUPS_DIR,
    COLLECTION_FILES,
    LANGUAGE_DECKS,
    PLAN_FILE,
    REPORT_FILE,
    Need,
)
from decks.language.language_helpers import headroom_bytes
from decks.language.language_types import (
    BackupPolicy,
    CardResult,
    FreshBackup,
    LanguageDeckError,
    LanguageProfile,
    UserHasBackup,
)
from decks.language.report import render_report
from decks.language.spanish.profile import PROFILE as SPANISH
from decks.language.status import deck_notes, flag_counts, lint_note

logger = logging.getLogger(__name__)

PACKAGE_DIR: Final[Path] = Path(__file__).parent
RUNS_DIR: Final[Path] = PACKAGE_DIR / "runs"
CACHE_PATH: Final[Path] = PACKAGE_DIR / "data" / CACHE_DIR
PROFILES: Final[dict[str, LanguageProfile]] = {
    profile.deck: profile for profile in (FRENCH, SPANISH)
}


def _profile_dir(client: AnkiConnectClient) -> Path:
    return Path(client.media_dir()).parent


def _headroom(client: AnkiConnectClient) -> int:
    paths = [_profile_dir(client) / name for name in COLLECTION_FILES]
    if not paths[0].is_file():
        raise LanguageDeckError(f"no collection at {paths[0]}")
    return headroom_bytes(sum(path.stat().st_size for path in paths if path.exists()))


def _run_dir(run: str) -> Path:
    run_dir = RUNS_DIR / run
    if Path(run).name != run or not (run_dir / PLAN_FILE).is_file():
        raise LanguageDeckError(f"no run {run!r} with a plan in {RUNS_DIR}")
    return run_dir


def _report_results(results: list[CardResult]) -> None:
    for result in results:
        logger.info("note %s %s %s", result.note_id, result.outcome, result.detail)
    counts = Counter(result.outcome.value for result in results)
    logger.info("total: %s", dict(counts))


def status(client: AnkiConnectClient, args: argparse.Namespace) -> None:
    logger.info("profile: %s", client.active_profile())
    logger.info("AnkiWeb headroom: %d bytes", _headroom(client))
    media = frozenset(client.media_names("*"))
    for deck in LANGUAGE_DECKS:
        counts = flag_counts(client, deck)
        logger.info(
            "%s flags: %s",
            deck,
            ", ".join(f"{need.name.lower()}={count}" for need, count in counts.items()),
        )
        findings = [
            (note.note_id, finding)
            for note in deck_notes(client, deck)
            for finding in lint_note(note, PROFILES.get(deck), media)
        ]
        logger.info("%s lint: %d findings", deck, len(findings))
        for note_id, finding in findings:
            logger.info("  note %d: %s", note_id, finding)


def plan(client: AnkiConnectClient, args: argparse.Namespace) -> None:
    profile = PROFILES[args.deck]
    need = Need[args.need.upper()]
    run = f"{time.strftime('%Y%m%d-%H%M%S')}-{profile.voice}-{args.need}"
    run_dir = RUNS_DIR / run
    proposer = AudioProposer(
        profile,
        GoogleAudioEngine(),
        client,
        CACHE_PATH,
        run_dir,
        args.replace_audio,
    )
    made = build_plan(
        client, profile.deck, need, proposer, run_dir, args.include_needs_review
    )
    report = run_dir / REPORT_FILE
    media_dir = Path(client.media_dir())
    report.write_text(render_report(made, run, media_dir), encoding="utf-8")
    logger.info(
        "%s: %d flagged, %d planned, %d skipped",
        profile.deck,
        len(made.items) + len(made.skipped),
        len(made.items),
        len(made.skipped),
    )
    for reason, count in Counter(skip.reason for skip in made.skipped).items():
        logger.info("  skipped %d: %s", count, reason)
    logger.info("nothing was written to Anki. Run: %s\nreport: %s", run, report)


def apply(client: AnkiConnectClient, args: argparse.Namespace) -> None:
    run_dir = _run_dir(args.run)
    backup: BackupPolicy = (
        UserHasBackup()
        if args.i_have_a_backup
        else FreshBackup(_profile_dir(client) / BACKUPS_DIR, BACKUP_MAX_AGE_SECONDS)
    )
    _report_results(
        apply_run(
            client,
            run_dir,
            backup,
            _headroom(client),
            frozenset(args.approve),
            frozenset(args.reject),
        )
    )


def revert(client: AnkiConnectClient, args: argparse.Namespace) -> None:
    _report_results(revert_run(client, _run_dir(args.run)))


def _note_ids(text: str) -> list[int]:
    return [int(part) for part in text.split(",")]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m decks.language")
    commands = parser.add_subparsers(required=True)

    commands.add_parser("status").set_defaults(command=status)

    planning = commands.add_parser("plan")
    planning.add_argument("--deck", required=True, choices=sorted(PROFILES))
    planning.add_argument("--need", required=True, choices=[Need.AUDIO.name.lower()])
    planning.add_argument("--replace-audio", action="store_true")
    planning.add_argument("--include-needs-review", action="store_true")
    planning.set_defaults(command=plan)

    applying = commands.add_parser("apply")
    applying.add_argument("--run", required=True)
    applying.add_argument("--approve", type=_note_ids, default=[])
    applying.add_argument("--reject", type=_note_ids, default=[])
    applying.add_argument("--i-have-a-backup", action="store_true")
    applying.set_defaults(command=apply)

    reverting = commands.add_parser("revert")
    reverting.add_argument("--run", required=True)
    reverting.set_defaults(command=revert)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        args.command(AnkiConnectClient(), args)
    except (AnkiConnectError, AnkiUnreachableError, LanguageDeckError) as error:
        logger.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
