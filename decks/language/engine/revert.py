"""Undo a run from its journal, leaving anything edited since alone."""

import logging
from dataclasses import replace
from pathlib import Path

from anki_common.anki_consts import NO_FLAG
from anki_common.anki_helpers import same_fields, user_flag
from anki_common.anki_types import AnkiBackend, AnkiConnectError
from decks.language.engine.guards import current_state, open_in_anki
from decks.language.engine.journal import append_record, latest_by_note, read_journal
from decks.language.language_consts import Event, Outcome
from decks.language.language_types import (
    CardResult,
    JournalRecord,
    LanguageDeckError,
)

logger = logging.getLogger(__name__)


def revert_run(backend: AnkiBackend, run_dir: Path) -> list[CardResult]:
    pending = [
        record
        for record in latest_by_note(read_journal(run_dir)).values()
        if record.event is not Event.REVERTED
    ]
    if not pending:
        raise LanguageDeckError(f"nothing to revert in {run_dir}")
    return [_revert_note(backend, run_dir, record) for record in reversed(pending)]


def _revert_note(
    backend: AnkiBackend, run_dir: Path, record: JournalRecord
) -> CardResult:
    def left(outcome: Outcome, reason: str) -> CardResult:
        logger.warning("note %s not reverted: %s", record.note_id, reason)
        return CardResult(record.note_id, outcome, reason)

    state = current_state(backend, record.note_id, record.card_id)
    if state is None:
        return left(Outcome.SKIPPED, "note or card not found")
    note, card = state
    written = same_fields(note.fields, record.after)
    if not written and not same_fields(note.fields, record.before):
        return left(Outcome.SKIPPED, "edited since apply")
    if reason := open_in_anki(backend, record.note_id, record.card_id):
        return left(Outcome.SKIPPED, reason)
    detail = ""
    try:
        if not same_fields(note.fields, record.before):
            backend.update_note_fields(record.note_id, record.before)
            restored = backend.notes_info([record.note_id]).get(record.note_id)
            if restored is None or not same_fields(restored.fields, record.before):
                raise AnkiConnectError("the note does not read back as restored")
        for tag in record.tags_added:
            backend.remove_tag(record.note_id, tag)
        for tag in record.tags_removed:
            backend.add_tag(record.note_id, tag)
        flag = user_flag(card.flags)
        if flag == NO_FLAG:
            backend.set_flag(record.card_id, record.flag)
        elif flag != record.flag:
            detail = f"flag {flag} was set since apply and is kept"
    except AnkiConnectError as error:
        return left(Outcome.FAILED, str(error))
    append_record(run_dir, replace(record, event=Event.REVERTED))
    return CardResult(record.note_id, Outcome.REVERTED, detail)
