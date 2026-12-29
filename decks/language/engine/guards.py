"""Checks shared by apply and revert before they touch a note."""

from anki_common.anki_types import AnkiBackend, CardInfo, NoteInfo


def open_in_anki(backend: AnkiBackend, note_id: int, card_id: int) -> str | None:
    """Why the note must be left alone now, if Anki is showing it."""
    if note_id in backend.selected_note_ids():
        return "selected in the Browser"
    if backend.current_card_id() == card_id:
        return "being reviewed"
    return None


def current_state(
    backend: AnkiBackend, note_id: int, card_id: int
) -> tuple[NoteInfo, CardInfo] | None:
    note = backend.notes_info([note_id]).get(note_id)
    card = backend.cards_info([card_id]).get(card_id)
    if note is None or card is None or card.note_id != note_id:
        return None
    return note, card
