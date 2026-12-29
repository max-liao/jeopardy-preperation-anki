"""AnkiConnect client that validates every reply before returning it."""

import base64
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence

from anki_common.anki_consts import (
    ANKI_CONNECT_URL,
    ANKI_CONNECT_VERSION,
    CARD_INFO_FIELDS,
    HTTP_TIMEOUT_SECONDS,
    NOT_REVIEWING_ERRORS,
    Action,
)
from anki_common.anki_helpers import as_bool, as_dict, as_int, as_list, as_str
from anki_common.anki_types import (
    AnkiConnectError,
    AnkiUnreachableError,
    CardInfo,
    JsonValue,
    NoteInfo,
)

type Transport = Callable[[bytes], bytes]


def http_transport(body: bytes) -> bytes:
    # An empty ProxyHandler keeps a system proxy away from the loopback call.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        ANKI_CONNECT_URL, data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            payload: bytes = response.read()
    except (urllib.error.URLError, OSError) as error:
        raise AnkiUnreachableError(
            f"AnkiConnect at {ANKI_CONNECT_URL} did not answer: {error}"
        ) from error
    return payload


class AnkiConnectClient:
    def __init__(self, transport: Transport = http_transport) -> None:
        self._transport = transport

    def _call(self, action: Action, params: dict[str, JsonValue]) -> JsonValue:
        body = json.dumps(
            {"action": action, "version": ANKI_CONNECT_VERSION, "params": params}
        ).encode()
        payload = self._transport(body)
        try:
            reply: JsonValue = json.loads(payload)
        except ValueError as error:
            raise AnkiConnectError(f"{action}: reply is not JSON") from error
        envelope = as_dict(reply, action)
        if envelope.keys() != {"result", "error"}:
            raise AnkiConnectError(f"{action}: unexpected reply {envelope!r}")
        if envelope["error"] is not None:
            raise AnkiConnectError(as_str(envelope["error"], action))
        return envelope["result"]

    def _call_void(self, action: Action, params: dict[str, JsonValue]) -> None:
        result = self._call(action, params)
        if result is not None:
            raise AnkiConnectError(f"{action}: expected null, got {result!r}")

    def _ids(self, action: Action, params: dict[str, JsonValue]) -> list[int]:
        result = as_list(self._call(action, params), action)
        return [as_int(value, action) for value in result]

    def active_profile(self) -> str:
        action = Action.ACTIVE_PROFILE
        return as_str(self._call(action, {}), action)

    def find_cards(self, query: str) -> list[int]:
        return self._ids(Action.FIND_CARDS, {"query": query})

    def cards_info(self, card_ids: Sequence[int]) -> dict[int, CardInfo]:
        action = Action.CARDS_INFO
        # Naming the fields stops AnkiConnect rendering every card's HTML.
        params: dict[str, JsonValue] = {
            "cards": list(card_ids),
            "fields": list(CARD_INFO_FIELDS),
        }
        cards: dict[int, CardInfo] = {}
        for value in as_list(self._call(action, params), action):
            record = as_dict(value, action)
            if not record:
                continue
            card = CardInfo(
                card_id=as_int(record.get("cardId"), "cardId"),
                note_id=as_int(record.get("note"), "note"),
                flags=as_int(record.get("flags"), "flags"),
                deck_name=as_str(record.get("deckName"), "deckName"),
            )
            cards[card.card_id] = card
        return cards

    def notes_info(self, note_ids: Sequence[int]) -> dict[int, NoteInfo]:
        action = Action.NOTES_INFO
        result = self._call(action, {"notes": list(note_ids)})
        notes: dict[int, NoteInfo] = {}
        for value in as_list(result, action):
            record = as_dict(value, action)
            if not record:
                continue
            note = NoteInfo(
                note_id=as_int(record.get("noteId"), "noteId"),
                model_name=as_str(record.get("modelName"), "modelName"),
                fields={
                    name: as_str(as_dict(field, name).get("value"), name)
                    for name, field in as_dict(record.get("fields"), "fields").items()
                },
                tags=tuple(
                    as_str(tag, "tags") for tag in as_list(record.get("tags"), "tags")
                ),
            )
            notes[note.note_id] = note
        return notes

    def model_field_names(self, model_name: str) -> list[str]:
        action = Action.MODEL_FIELD_NAMES
        result = self._call(action, {"modelName": model_name})
        return [as_str(value, action) for value in as_list(result, action)]

    def update_note_fields(self, note_id: int, fields: Mapping[str, str]) -> None:
        note: dict[str, JsonValue] = {"id": note_id, "fields": dict(fields)}
        self._call_void(Action.UPDATE_NOTE_FIELDS, {"note": note})

    def add_tag(self, note_id: int, tag: str) -> None:
        self._call_void(Action.ADD_TAGS, {"notes": [note_id], "tags": tag})

    def remove_tag(self, note_id: int, tag: str) -> None:
        self._call_void(Action.REMOVE_TAGS, {"notes": [note_id], "tags": tag})

    def set_flag(self, card_id: int, flag: int) -> None:
        action = Action.SET_CARD_VALUE
        params: dict[str, JsonValue] = {
            "card": card_id,
            "keys": ["flags"],
            "newValues": [flag],
        }
        result = self._call(action, params)
        # Success is [true]; a refusal is false or [[false, message]].
        outcomes = as_list(result, action)
        if len(outcomes) != 1 or not isinstance(outcomes[0], bool):
            raise AnkiConnectError(f"{action}: card {card_id} refused: {result!r}")
        if not as_bool(outcomes[0], action):
            raise AnkiConnectError(f"{action}: card {card_id} refused")

    def store_media(self, filename: str, data: bytes) -> str:
        action = Action.STORE_MEDIA_FILE
        params: dict[str, JsonValue] = {
            "filename": filename,
            "data": base64.b64encode(data).decode("ascii"),
            "deleteExisting": False,
        }
        return as_str(self._call(action, params), action)

    def media_names(self, pattern: str) -> list[str]:
        action = Action.MEDIA_NAMES
        result = as_list(self._call(action, {"pattern": pattern}), action)
        return [as_str(value, action) for value in result]

    def media_dir(self) -> str:
        action = Action.MEDIA_DIR
        return as_str(self._call(action, {}), action)

    def selected_note_ids(self) -> list[int]:
        return self._ids(Action.GUI_SELECTED_NOTES, {})

    def current_card_id(self) -> int | None:
        action = Action.GUI_CURRENT_CARD
        try:
            result = self._call(action, {})
        except AnkiConnectError as error:
            if str(error) in NOT_REVIEWING_ERRORS:
                return None
            raise
        if result is None:
            return None
        return as_int(as_dict(result, action).get("cardId"), "cardId")
