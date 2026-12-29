"""Apply a plan card by card, in the order LANGUAGE_DECKS.md section 3 gives."""

import logging
from collections.abc import Set
from dataclasses import replace
from pathlib import Path

from anki_common.anki_consts import NO_FLAG
from anki_common.anki_helpers import same_fields, user_flag
from anki_common.anki_types import AnkiBackend, AnkiConnectError
from decks.language.engine.guards import current_state, open_in_anki
from decks.language.engine.journal import append_record, read_plan
from decks.language.language_consts import (
    FIELD_NAMES,
    NEEDS_REVIEW_TAG,
    STAGED_MEDIA_DIR,
    Event,
    Outcome,
    PlanAction,
)
from decks.language.language_helpers import growth_bytes, require_backup
from decks.language.language_types import (
    BackupPolicy,
    CardResult,
    JournalRecord,
    LanguageDeckError,
    PlanItem,
)

logger = logging.getLogger(__name__)


def apply_run(
    backend: AnkiBackend,
    run_dir: Path,
    backup: BackupPolicy,
    headroom: int,
    approve: Set[int] = frozenset(),
    reject: Set[int] = frozenset(),
) -> list[CardResult]:
    """`approve` and `reject` hold note ids; `headroom` is in bytes."""
    plan = read_plan(run_dir)
    planned = {item.note_id for item in plan.items}
    if unknown := (approve | reject) - planned:
        raise LanguageDeckError(f"nothing applied: not in the plan: {sorted(unknown)}")
    if not plan.items:
        raise LanguageDeckError("nothing applied: the plan has no items")
    results: list[CardResult] = []
    chosen: list[PlanItem] = []
    for item in plan.items:
        if item.note_id in reject:
            results.append(CardResult(item.note_id, Outcome.SKIPPED, "rejected"))
        elif not item.approved and item.note_id not in approve:
            results.append(CardResult(item.note_id, Outcome.SKIPPED, "needs approval"))
        else:
            chosen.append(item)
    if not chosen:
        return results
    require_backup(backup)
    growth = growth_bytes(chosen)
    if growth > headroom:
        raise LanguageDeckError(
            f"nothing applied: fields would grow {growth} bytes, "
            f"past the {headroom} left under AnkiWeb's limit"
        )
    _require_staged_media(run_dir, chosen)
    results.extend(_apply_item(backend, run_dir, item) for item in chosen)
    return results


def _require_staged_media(run_dir: Path, items: list[PlanItem]) -> None:
    missing = [
        media.filename
        for item in items
        for media in item.media
        if not (run_dir / STAGED_MEDIA_DIR / media.filename).is_file()
    ]
    if missing:
        raise LanguageDeckError(f"nothing applied: staged media missing: {missing}")


def _apply_item(backend: AnkiBackend, run_dir: Path, item: PlanItem) -> CardResult:
    def skip(reason: str) -> CardResult:
        logger.warning("note %s skipped: %s", item.note_id, reason)
        return CardResult(item.note_id, Outcome.SKIPPED, reason)

    state = current_state(backend, item.note_id, item.card_id)
    if state is None:
        return skip("note or card not found")
    note, card = state
    if set(note.fields) != set(FIELD_NAMES) or set(
        backend.model_field_names(note.model_name)
    ) != set(FIELD_NAMES):
        return skip(f"note type {note.model_name!r} is not Front/Back")
    if dict(note.fields) != dict(item.before):
        return skip("edited since plan")
    if user_flag(card.flags) != item.flag:
        return skip("flag changed since plan")
    if reason := open_in_anki(backend, item.note_id, item.card_id):
        return skip(reason)

    record = JournalRecord(
        Event.INTENT,
        item.note_id,
        item.card_id,
        item.flag,
        item.before,
        item.after,
    )
    append_record(run_dir, record)
    removed: tuple[str, ...] = ()
    try:
        if item.action is PlanAction.EDIT:
            record = _write_fields(backend, run_dir, item, record)
        if NEEDS_REVIEW_TAG in note.tags:
            backend.remove_tag(item.note_id, NEEDS_REVIEW_TAG)
            removed = (NEEDS_REVIEW_TAG,)
        backend.set_flag(item.card_id, NO_FLAG)
        after_clear = backend.cards_info([item.card_id]).get(item.card_id)
        if after_clear is None or user_flag(after_clear.flags) != NO_FLAG:
            raise AnkiConnectError("the flag is still set after clearing it")
    except AnkiConnectError as error:
        return _fail(backend, run_dir, record, note.tags, removed, str(error))
    append_record(run_dir, replace(record, event=Event.COMMITTED, tags_removed=removed))
    return CardResult(item.note_id, Outcome.APPLIED, item.action)


def _write_fields(
    backend: AnkiBackend, run_dir: Path, item: PlanItem, record: JournalRecord
) -> JournalRecord:
    after = dict(item.after)
    for media in item.media:
        data = (run_dir / STAGED_MEDIA_DIR / media.filename).read_bytes()
        stored = backend.store_media(media.filename, data)
        if stored != media.filename:
            after = {
                name: value.replace(media.filename, stored)
                for name, value in after.items()
            }
    if after != dict(item.after):
        # Journal the names Anki chose before they reach the note.
        record = replace(record, after=after)
        append_record(run_dir, record)
    backend.update_note_fields(item.note_id, after)
    written = backend.notes_info([item.note_id]).get(item.note_id)
    if written is None or not same_fields(written.fields, after):
        raise AnkiConnectError("the note does not read back as written")
    return record


def _fail(
    backend: AnkiBackend,
    run_dir: Path,
    record: JournalRecord,
    tags_before: tuple[str, ...],
    removed: tuple[str, ...],
    reason: str,
) -> CardResult:
    """The card keeps its flag and gains the needs-review tag."""
    logger.error("note %s failed: %s", record.note_id, reason)
    added: tuple[str, ...] = ()
    try:
        backend.add_tag(record.note_id, NEEDS_REVIEW_TAG)
    except AnkiConnectError as error:
        reason = f"{reason}; could not tag it {NEEDS_REVIEW_TAG}: {error}"
        logger.error("note %s: %s", record.note_id, reason)
    else:
        # The net change to the tags, which is what revert undoes.
        if NEEDS_REVIEW_TAG not in tags_before:
            added = (NEEDS_REVIEW_TAG,)
        removed = ()
    append_record(
        run_dir,
        replace(
            record,
            event=Event.FAILED,
            tags_added=added,
            tags_removed=removed,
            reason=reason,
        ),
    )
    return CardResult(record.note_id, Outcome.FAILED, reason)
