import tempfile
import unittest
from collections.abc import Set
from pathlib import Path

from anki_common.anki_types import AnkiUnreachableError
from decks.language.engine.apply import apply_run
from decks.language.engine.journal import read_journal, read_plan
from decks.language.engine.plan import build_plan
from decks.language.engine.revert import revert_run
from decks.language.language_consts import (
    JOURNAL_FILE,
    NEEDS_REVIEW_TAG,
    STAGED_MEDIA_DIR,
    Event,
    Need,
    Outcome,
    PlanAction,
)
from decks.language.language_types import (
    CardResult,
    CardSnapshot,
    FreshBackup,
    LanguageDeckError,
    Media,
    Plan,
    Proposal,
    UserHasBackup,
)
from decks.language.tests.fake_backend import (
    AUDIO_FLAG,
    CARD_ID,
    NOTE_ID,
    FakeBackend,
)

CLIP = "clip.mp3"
BEFORE = {"Front": "dog", "Back": "chien"}
AFTER = {"Front": "dog", "Back": f"chien [sound:{CLIP}]"}


class Audio:
    def __init__(self, approved: bool = True) -> None:
        self.approved = approved

    def propose(self, card: CardSnapshot) -> Proposal:
        back = f"{card.fields['Back']} [sound:{CLIP}]"
        return Proposal(
            {**card.fields, "Back": back}, (Media(CLIP),), approved=self.approved
        )


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runs = Path(folder.name)
        self.backend = FakeBackend()
        self.backend.add(BEFORE["Front"], BEFORE["Back"])

    def plan(self, name: str = "run1", approved: bool = True) -> Plan:
        run_dir = self.runs / name
        (run_dir / STAGED_MEDIA_DIR).mkdir(parents=True)
        (run_dir / STAGED_MEDIA_DIR / CLIP).write_bytes(b"mp3")
        return build_plan(
            self.backend, "Français", Need.AUDIO, Audio(approved), run_dir
        )

    def apply(
        self,
        name: str = "run1",
        headroom: int = 1000,
        approve: Set[int] = frozenset(),
    ) -> list[CardResult]:
        return apply_run(
            self.backend, self.runs / name, UserHasBackup(), headroom, approve
        )

    def state(self) -> tuple[dict[str, str], int, tuple[str, ...]]:
        note = self.backend.notes[NOTE_ID]
        return dict(note.fields), self.backend.cards[CARD_ID].flags, note.tags

    def test_plan_writes_nothing_and_survives_a_reload(self) -> None:
        plan = self.plan()
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(
            self.backend.queries, ['deck:"Français" flag:4 -tag:needs-review']
        )
        self.assertEqual(read_plan(self.runs / "run1"), plan)

    def test_apply_then_revert(self) -> None:
        self.plan()
        self.assertEqual(self.apply()[0].outcome, Outcome.APPLIED)
        self.assertEqual(self.state(), (AFTER, 0, ()))
        self.assertEqual(self.backend.writes[-1], "set_flag")
        events = [record.event for record in read_journal(self.runs / "run1")]
        self.assertEqual(events, [Event.INTENT, Event.COMMITTED])
        result = revert_run(self.backend, self.runs / "run1")
        self.assertEqual(result[0].outcome, Outcome.REVERTED)
        self.assertEqual(self.state(), (BEFORE, AUDIO_FLAG, ()))
        with self.assertRaises(LanguageDeckError):
            revert_run(self.backend, self.runs / "run1")

    def test_renamed_media_reaches_the_note_and_journal(self) -> None:
        self.backend.media[CLIP] = b"other"
        self.plan()
        self.apply()
        back = f"chien [sound:renamed-{CLIP}]"
        self.assertEqual(self.backend.notes[NOTE_ID].fields["Back"], back)
        self.assertEqual(read_journal(self.runs / "run1")[-1].after["Back"], back)

    def test_changes_since_plan_are_skipped(self) -> None:
        self.plan()
        self.backend.add("dog", "chienne")
        self.assertEqual(self.apply()[0].detail, "edited since plan")
        self.backend.add("dog", "chien", flag=2)
        self.assertEqual(self.apply()[0].detail, "flag changed since plan")
        self.backend.add("dog", "chien")
        self.backend.selected = [NOTE_ID]
        self.assertEqual(self.apply()[0].detail, "selected in the Browser")
        self.backend.selected, self.backend.reviewing = [], CARD_ID
        self.assertEqual(self.apply()[0].detail, "being reviewed")
        self.assertEqual(self.backend.writes, [])

    def test_unapproved_items_wait_for_approval(self) -> None:
        self.plan(approved=False)
        self.assertEqual(self.apply()[0].detail, "needs approval")
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(self.apply(approve={NOTE_ID})[0].outcome, Outcome.APPLIED)

    def test_apply_refuses_growth_past_the_limit_or_a_stale_backup(self) -> None:
        self.plan()
        with self.assertRaises(LanguageDeckError):
            self.apply(headroom=1)
        with self.assertRaises(LanguageDeckError):
            apply_run(
                self.backend, self.runs / "run1", FreshBackup(self.runs, 60), 1000
            )
        self.assertEqual(self.backend.writes, [])

    def test_failure_keeps_the_flag_tags_the_note_and_reverts(self) -> None:
        self.plan()
        self.backend.refuse = {"set_flag"}
        self.assertEqual(self.apply()[0].outcome, Outcome.FAILED)
        self.assertEqual(self.state(), (AFTER, AUDIO_FLAG, (NEEDS_REVIEW_TAG,)))
        revert_run(self.backend, self.runs / "run1")
        self.assertEqual(self.state(), (BEFORE, AUDIO_FLAG, ()))

    def test_interrupted_run_only_offers_to_clear_the_flag(self) -> None:
        self.plan()

        def lost(card_id: int, flag: int) -> None:
            raise AnkiUnreachableError("closed")

        working = self.backend.set_flag
        self.backend.set_flag = lost
        with self.assertRaises(AnkiUnreachableError):
            self.apply()
        self.backend.set_flag = working
        item = self.plan("run2").items[0]
        self.assertEqual(
            (item.action, item.approved), (PlanAction.CLEAR_FLAG_ONLY, False)
        )
        self.apply("run2", approve={NOTE_ID})
        self.assertEqual(self.state(), (AFTER, 0, ()))

    def test_revert_leaves_a_later_edit_alone(self) -> None:
        self.plan()
        self.apply()
        self.backend.add("dog", "le chien", flag=0)
        result = revert_run(self.backend, self.runs / "run1")
        self.assertEqual(result[0].detail, "edited since apply")
        self.assertEqual(self.backend.notes[NOTE_ID].fields["Back"], "le chien")

    def test_cut_off_journal_line_is_dropped(self) -> None:
        self.plan()
        self.apply()
        path = self.runs / "run1" / JOURNAL_FILE
        path.write_bytes(path.read_bytes() + b'{"event": "rev')
        with self.assertLogs(level="WARNING"):
            self.assertEqual(len(read_journal(self.runs / "run1")), 2)
        with self.assertLogs(level="WARNING"):
            revert_run(self.backend, self.runs / "run1")
        self.assertEqual(len(read_journal(self.runs / "run1")), 3)
