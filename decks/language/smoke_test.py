"""Step 0: run plan, apply and revert against a real, disposable Anki profile.

Refuses to run unless the open profile is "SmokeTest". That profile needs a deck
"Français" holding one Basic note whose card is flagged blue.

Usage: python -m decks.language.smoke_test
"""

import logging
import sys
import time
from pathlib import Path
from typing import Final

from anki_common.anki_connect import AnkiConnectClient
from anki_common.anki_consts import NO_FLAG
from anki_common.anki_helpers import same_fields, user_flag
from anki_common.anki_types import (
    AnkiBackend,
    AnkiConnectError,
    AnkiUnreachableError,
)
from decks.language.engine.apply import apply_run
from decks.language.engine.plan import build_plan
from decks.language.engine.revert import revert_run
from decks.language.language_consts import (
    NEEDS_REVIEW_TAG,
    STAGED_MEDIA_DIR,
    Need,
    Outcome,
)
from decks.language.language_helpers import headroom_bytes
from decks.language.language_types import (
    CardResult,
    CardSnapshot,
    LanguageDeckError,
    Media,
    PlanItem,
    Proposal,
    UserHasBackup,
)

logger = logging.getLogger(__name__)

SCRATCH_PROFILE: Final[str] = "SmokeTest"
SMOKE_DECK: Final[str] = "Français"
SMOKE_MEDIA: Final[str] = "smoke-test.mp3"
RUNS_DIR: Final[Path] = Path(__file__).parent / "runs"


class SmokeProposer:
    def propose(self, card: CardSnapshot) -> Proposal:
        back = f"{card.fields['Back']} [sound:{SMOKE_MEDIA}]"
        return Proposal({**card.fields, "Back": back}, (Media(SMOKE_MEDIA),))


def _check(passed: bool, step: str) -> None:
    if not passed:
        raise LanguageDeckError(f"FAIL: {step}")
    logger.info("ok: %s", step)


def _state(backend: AnkiBackend, item: PlanItem) -> tuple[dict[str, str], int]:
    note = backend.notes_info([item.note_id])[item.note_id]
    card = backend.cards_info([item.card_id])[item.card_id]
    return dict(note.fields), user_flag(card.flags)


def _expect(results: list[CardResult], outcome: Outcome, step: str) -> None:
    detail = ", ".join(result.detail for result in results)
    _check(
        [result.outcome for result in results] == [outcome],
        f"{step} ({detail})" if detail else step,
    )


def run_smoke(backend: AnkiBackend, run_dir: Path) -> None:
    (run_dir / STAGED_MEDIA_DIR).mkdir(parents=True)
    (run_dir / STAGED_MEDIA_DIR / SMOKE_MEDIA).write_bytes(b"smoke test")
    plan = build_plan(backend, SMOKE_DECK, Need.AUDIO, SmokeProposer(), run_dir)
    _check(len(plan.items) == 1, f"one blue card to plan, found {len(plan.items)}")
    item = plan.items[0]

    backend.add_tag(item.note_id, NEEDS_REVIEW_TAG)
    tags = backend.notes_info([item.note_id])[item.note_id].tags
    _check(NEEDS_REVIEW_TAG in tags, "add a tag")
    backend.remove_tag(item.note_id, NEEDS_REVIEW_TAG)
    tags = backend.notes_info([item.note_id])[item.note_id].tags
    _check(NEEDS_REVIEW_TAG not in tags, "remove a tag")

    applied = apply_run(backend, run_dir, UserHasBackup(), headroom_bytes(0))
    _expect(applied, Outcome.APPLIED, "apply")
    fields, flag = _state(backend, item)
    _check("[sound:" in fields["Back"] and flag == NO_FLAG, "note edited, flag clear")

    _expect(revert_run(backend, run_dir), Outcome.REVERTED, "revert")
    fields, flag = _state(backend, item)
    _check(same_fields(fields, item.before) and flag == item.flag, "note restored")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    client = AnkiConnectClient()
    try:
        profile = client.active_profile()
        _check(
            profile == SCRATCH_PROFILE,
            f"open profile is {profile!r}, must be {SCRATCH_PROFILE!r}",
        )
        run_smoke(client, RUNS_DIR / f"smoke-{time.strftime('%Y%m%d-%H%M%S')}")
    except (AnkiConnectError, AnkiUnreachableError, LanguageDeckError) as error:
        logger.error("%s", error)
        return 1
    logger.info("Step 0 passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
