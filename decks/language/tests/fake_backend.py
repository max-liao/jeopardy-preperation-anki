"""An in-memory AnkiBackend."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from fnmatch import fnmatch

from anki_common.anki_consts import FLAG_MASK
from anki_common.anki_types import AnkiConnectError, CardInfo, NoteInfo

NOTE_ID = 100
CARD_ID = 200
AUDIO_FLAG = 4
MODEL = "Basic"


class FakeBackend:
    def __init__(self) -> None:
        self.notes: dict[int, NoteInfo] = {}
        self.cards: dict[int, CardInfo] = {}
        self.media: dict[str, bytes] = {}
        self.selected: list[int] = []
        self.reviewing: int | None = None
        self.queries: list[str] = []
        self.writes: list[str] = []
        # Names of methods that refuse the next time they are called.
        self.refuse: set[str] = set()

    def add(
        self,
        front: str,
        back: str,
        note_id: int = NOTE_ID,
        card_id: int = CARD_ID,
        flag: int = AUDIO_FLAG,
        tags: tuple[str, ...] = (),
    ) -> None:
        fields = {"Front": front, "Back": back}
        self.notes[note_id] = NoteInfo(note_id, MODEL, fields, tags)
        self.cards[card_id] = CardInfo(card_id, note_id, flag, "Français")

    def _write(self, method: str) -> None:
        if method in self.refuse:
            self.refuse.remove(method)
            raise AnkiConnectError(f"{method} refused")
        self.writes.append(method)

    def find_cards(self, query: str) -> list[int]:
        self.queries.append(query)
        return [card.card_id for card in self.cards.values() if card.flags]

    def cards_info(self, card_ids: Sequence[int]) -> dict[int, CardInfo]:
        return {key: self.cards[key] for key in card_ids if key in self.cards}

    def notes_info(self, note_ids: Sequence[int]) -> dict[int, NoteInfo]:
        return {key: self.notes[key] for key in note_ids if key in self.notes}

    def model_field_names(self, model_name: str) -> list[str]:
        return ["Front", "Back"]

    def update_note_fields(self, note_id: int, fields: Mapping[str, str]) -> None:
        self._write("update_note_fields")
        self.notes[note_id] = replace(self.notes[note_id], fields=dict(fields))

    def add_tag(self, note_id: int, tag: str) -> None:
        self._write("add_tag")
        note = self.notes[note_id]
        self.notes[note_id] = replace(note, tags=tuple({*note.tags, tag}))

    def remove_tag(self, note_id: int, tag: str) -> None:
        self._write("remove_tag")
        note = self.notes[note_id]
        kept = tuple(value for value in note.tags if value != tag)
        self.notes[note_id] = replace(note, tags=kept)

    def set_flag(self, card_id: int, flag: int) -> None:
        self._write("set_flag")
        card = self.cards[card_id]
        self.cards[card_id] = replace(card, flags=card.flags & ~FLAG_MASK | flag)

    def store_media(self, filename: str, data: bytes) -> str:
        self._write("store_media")
        stored = f"renamed-{filename}" if filename in self.media else filename
        self.media[stored] = data
        return stored

    def media_names(self, pattern: str) -> list[str]:
        return [name for name in self.media if fnmatch(name, pattern)]

    def selected_note_ids(self) -> list[int]:
        return self.selected

    def current_card_id(self) -> int | None:
        return self.reviewing
