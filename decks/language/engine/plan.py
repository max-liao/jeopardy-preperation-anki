"""Read flagged cards and propose edits. Writes nothing to Anki."""

from pathlib import Path

from anki_common.anki_helpers import same_fields, user_flag
from anki_common.anki_types import AnkiBackend
from decks.language.engine.journal import unfinished_edits, write_plan
from decks.language.language_consts import (
    CARD_QUERY,
    EXCLUDE_NEEDS_REVIEW,
    LANGUAGE_DECKS,
    Need,
    PlanAction,
)
from decks.language.language_types import (
    CardSnapshot,
    LanguageDeckError,
    Plan,
    PlanItem,
    Proposer,
    Skip,
    Skipped,
)


def build_plan(
    backend: AnkiBackend,
    deck: str,
    need: Need,
    proposer: Proposer,
    run_dir: Path,
    include_needs_review: bool = False,
) -> Plan:
    """Write `run_dir/plan.json`; `run_dir`'s siblings are the earlier runs."""
    if deck not in LANGUAGE_DECKS:
        raise LanguageDeckError(f"{deck!r} is not one of {LANGUAGE_DECKS}")
    query = CARD_QUERY.format(deck=deck, flag=need.value)
    if not include_needs_review:
        query += EXCLUDE_NEEDS_REVIEW
    cards = backend.cards_info(backend.find_cards(query))
    notes = backend.notes_info([card.note_id for card in cards.values()])
    unfinished = unfinished_edits(run_dir.parent)
    items: list[PlanItem] = []
    skipped: list[Skipped] = []
    for card in cards.values():
        note = notes.get(card.note_id)
        if note is None:
            skipped.append(Skipped(card.note_id, "note not found"))
            continue
        flag = user_flag(card.flags)
        snapshot = CardSnapshot(card.card_id, card.note_id, deck, flag, note.fields)
        if any(
            same_fields(note.fields, after)
            for after in unfinished.get(card.note_id, [])
        ):
            # An earlier run wrote the fields and stopped before the flag.
            items.append(
                PlanItem(
                    PlanAction.CLEAR_FLAG_ONLY,
                    card.card_id,
                    card.note_id,
                    deck,
                    flag,
                    note.fields,
                    note.fields,
                    (),
                    approved=False,
                )
            )
            continue
        proposal = proposer.propose(snapshot)
        if isinstance(proposal, Skip):
            skipped.append(Skipped(card.note_id, proposal.reason))
            continue
        if proposal.after.keys() != note.fields.keys():
            raise LanguageDeckError(
                f"note {card.note_id}: proposed fields {sorted(proposal.after)} "
                f"do not match {sorted(note.fields)}"
            )
        items.append(
            PlanItem(
                PlanAction.EDIT,
                card.card_id,
                card.note_id,
                deck,
                flag,
                note.fields,
                proposal.after,
                proposal.media,
                proposal.approved,
            )
        )
    plan = Plan(need, deck, tuple(items), tuple(skipped))
    write_plan(run_dir, plan)
    return plan
