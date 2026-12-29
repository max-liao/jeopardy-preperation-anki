"""Constants for AnkiConnect and the collection format."""

from enum import StrEnum
from typing import Final

ANKI_CONNECT_URL: Final[str] = "http://127.0.0.1:8765"
ANKI_CONNECT_VERSION: Final[int] = 6
# AnkiConnect waits up to 30 s (LEGACY_WAIT_SECONDS) for a busy collection before
# it answers; the client waits twice that so it never gives up first.
HTTP_TIMEOUT_SECONDS: Final[int] = 60

# `guiCurrentCard` answers with an error, not null, when nothing is being reviewed.
NOT_REVIEWING_ERRORS: Final[frozenset[str]] = frozenset(
    {"reviewer is not available", "Gui review is not currently active."}
)

FLAG_MASK: Final[int] = 0b111
NO_FLAG: Final[int] = 0
CARD_INFO_FIELDS: Final[tuple[str, ...]] = ("cardId", "note", "flags", "deckName")
ANKIWEB_COLLECTION_LIMIT_BYTES: Final[int] = 314_572_800


class Action(StrEnum):
    ACTIVE_PROFILE = "getActiveProfile"
    FIND_CARDS = "findCards"
    CARDS_INFO = "cardsInfo"
    NOTES_INFO = "notesInfo"
    MODEL_FIELD_NAMES = "modelFieldNames"
    UPDATE_NOTE_FIELDS = "updateNoteFields"
    ADD_TAGS = "addTags"
    REMOVE_TAGS = "removeTags"
    SET_CARD_VALUE = "setSpecificValueOfCard"
    STORE_MEDIA_FILE = "storeMediaFile"
    GUI_SELECTED_NOTES = "guiSelectedNotes"
    GUI_CURRENT_CARD = "guiCurrentCard"
    MEDIA_NAMES = "getMediaFilesNames"
    MEDIA_DIR = "getMediaDirPath"
