"""Pure helpers: narrowing untyped JSON and comparing field text."""

import unicodedata
from collections.abc import Mapping

from anki_common.anki_consts import FLAG_MASK
from anki_common.anki_types import AnkiConnectError, JsonValue


def as_dict(value: JsonValue, what: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise AnkiConnectError(f"{what}: expected an object, got {value!r}")
    return value


def as_list(value: JsonValue, what: str) -> list[JsonValue]:
    if not isinstance(value, list):
        raise AnkiConnectError(f"{what}: expected a list, got {value!r}")
    return value


def as_str(value: JsonValue, what: str) -> str:
    if not isinstance(value, str):
        raise AnkiConnectError(f"{what}: expected a string, got {value!r}")
    return value


def as_int(value: JsonValue, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise AnkiConnectError(f"{what}: expected an integer, got {value!r}")
    return value


def as_bool(value: JsonValue, what: str) -> bool:
    if not isinstance(value, bool):
        raise AnkiConnectError(f"{what}: expected true or false, got {value!r}")
    return value


def user_flag(raw_flags: int) -> int:
    return raw_flags & FLAG_MASK


def same_fields(left: Mapping[str, str], right: Mapping[str, str]) -> bool:
    """Equal after NFC normalisation, which Anki may apply when it saves."""
    return left.keys() == right.keys() and all(
        unicodedata.normalize("NFC", left[name])
        == unicodedata.normalize("NFC", right[name])
        for name in left
    )
