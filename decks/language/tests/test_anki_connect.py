import json
import unittest

from anki_common.anki_connect import AnkiConnectClient
from anki_common.anki_types import AnkiConnectError, JsonValue


def client(result: JsonValue, error: str | None = None) -> AnkiConnectClient:
    payload = json.dumps({"result": result, "error": error}).encode()
    return AnkiConnectClient(lambda body: payload)


class AnkiConnectTests(unittest.TestCase):
    def test_notes_info_parses_and_drops_missing_notes(self) -> None:
        note = {
            "noteId": 1,
            "modelName": "Basic",
            "fields": {"Front": {"value": "a", "order": 0}},
            "tags": ["t"],
        }
        notes = client([note, {}]).notes_info([1, 2])
        self.assertEqual(list(notes), [1])
        self.assertEqual(notes[1].fields, {"Front": "a"})

    def test_refusals_and_wrong_shapes_raise(self) -> None:
        for bad in (client(None, "nope"), client({"a": 1}), client(["1"])):
            with self.assertRaises(AnkiConnectError):
                bad.find_cards("x")

    def test_set_flag_checks_the_result(self) -> None:
        client([True]).set_flag(1, 0)
        refused: tuple[JsonValue, ...] = ([[False, "msg"]], False, [False])
        for result in refused:
            with self.assertRaises(AnkiConnectError):
                client(result).set_flag(1, 0)

    def test_current_card_is_none_outside_a_review(self) -> None:
        idle = client(None, "Gui review is not currently active.")
        self.assertIsNone(idle.current_card_id())
        with self.assertRaises(AnkiConnectError):
            client(None, "collection is not available").current_card_id()

    def test_store_media_never_replaces_a_file(self) -> None:
        sent: list[bytes] = []

        def record(body: bytes) -> bytes:
            sent.append(body)
            return b'{"result": "a.mp3", "error": null}'

        AnkiConnectClient(record).store_media("a.mp3", b"x")
        self.assertIs(json.loads(sent[0])["params"]["deleteExisting"], False)
