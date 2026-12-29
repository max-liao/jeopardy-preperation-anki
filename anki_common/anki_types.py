"""Types for reading and writing notes through a backend."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

type JsonValue = (
    None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
)


class AnkiConnectError(Exception):
    """AnkiConnect answered, and refused the request or sent an unusable reply."""


class AnkiUnreachableError(Exception):
    """No reply arrived, so the outcome of the request is unknown."""


@dataclass(frozen=True)
class CardInfo:
    card_id: int
    note_id: int
    flags: int
    deck_name: str


@dataclass(frozen=True)
class NoteInfo:
    note_id: int
    model_name: str
    fields: Mapping[str, str]
    tags: tuple[str, ...]


class AnkiBackend(Protocol):
    def find_cards(self, query: str) -> list[int]: ...

    def cards_info(self, card_ids: Sequence[int]) -> dict[int, CardInfo]:
        """Cards that do not exist are left out."""
        ...

    def notes_info(self, note_ids: Sequence[int]) -> dict[int, NoteInfo]:
        """Notes that do not exist are left out."""
        ...

    def model_field_names(self, model_name: str) -> list[str]: ...

    def update_note_fields(self, note_id: int, fields: Mapping[str, str]) -> None: ...

    def add_tag(self, note_id: int, tag: str) -> None: ...

    def remove_tag(self, note_id: int, tag: str) -> None: ...

    def set_flag(self, card_id: int, flag: int) -> None: ...

    def store_media(self, filename: str, data: bytes) -> str:
        """Return the name Anki actually used, never overwriting a file."""
        ...

    def media_names(self, pattern: str) -> list[str]:
        """Names in the media folder that match the glob `pattern`."""
        ...

    def selected_note_ids(self) -> list[int]: ...

    def current_card_id(self) -> int | None: ...
