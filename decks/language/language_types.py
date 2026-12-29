"""Types for parsed fields, plans, the journal and run results."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from decks.language.language_consts import (
    Event,
    Need,
    Outcome,
    PlanAction,
    TokenKind,
)


class LanguageDeckError(Exception):
    """A run cannot continue; the message says what stopped it."""


@dataclass(frozen=True)
class LanguageProfile:
    deck: str
    voice: str


@dataclass(frozen=True)
class Token:
    kind: TokenKind
    start: int
    end: int


@dataclass(frozen=True)
class Line:
    """The span between two line breaks; `end` is where an append goes."""

    start: int
    end: int
    tokens: tuple[Token, ...]


@dataclass(frozen=True)
class Document:
    source: str
    tokens: tuple[Token, ...]
    lines: tuple[Line, ...]
    # Outermost balanced {…} blocks, as (start, end) offsets.
    definitions: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Splice:
    """Insert `text` at `offset` of the original field."""

    offset: int
    text: str


@dataclass(frozen=True)
class Media:
    """A staged file in the run's media folder, named as the edit refers to it."""

    filename: str


@dataclass(frozen=True)
class CardSnapshot:
    card_id: int
    note_id: int
    deck: str
    flag: int
    fields: Mapping[str, str]


@dataclass(frozen=True)
class Proposal:
    after: Mapping[str, str]
    media: tuple[Media, ...] = ()
    # False for drafted content, which needs an explicit approval.
    approved: bool = True


@dataclass(frozen=True)
class Skip:
    reason: str


class Proposer(Protocol):
    """One per need; the audio, context and image slices implement it."""

    def propose(self, card: CardSnapshot) -> Proposal | Skip: ...


@dataclass(frozen=True)
class PlanItem:
    action: PlanAction
    card_id: int
    note_id: int
    deck: str
    flag: int
    before: Mapping[str, str]
    after: Mapping[str, str]
    media: tuple[Media, ...]
    approved: bool


@dataclass(frozen=True)
class Skipped:
    note_id: int
    reason: str


@dataclass(frozen=True)
class Plan:
    need: Need
    deck: str
    items: tuple[PlanItem, ...]
    skipped: tuple[Skipped, ...]


@dataclass(frozen=True)
class JournalRecord:
    event: Event
    note_id: int
    card_id: int
    flag: int
    before: Mapping[str, str]
    after: Mapping[str, str]
    tags_added: tuple[str, ...] = ()
    tags_removed: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class CardResult:
    note_id: int
    outcome: Outcome
    detail: str = ""


@dataclass(frozen=True)
class FreshBackup:
    """Require an Anki backup no older than `max_age_seconds`."""

    directory: Path
    max_age_seconds: float


@dataclass(frozen=True)
class UserHasBackup:
    """The user states a backup exists (`--i-have-a-backup`)."""


type BackupPolicy = FreshBackup | UserHasBackup
