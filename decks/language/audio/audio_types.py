"""Types for speech engines."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from decks.language.language_types import LanguageDeckError


class AudioUnavailableError(LanguageDeckError):
    """The service cannot be used now, so no further request should be made."""


class AudioRejectedError(Exception):
    """The service answered for this text with something that is not audio."""


@dataclass(frozen=True)
class HttpReply:
    status: int
    content_type: str
    body: bytes


type Fetch = Callable[[str], HttpReply]


class AudioEngine(Protocol):
    def filename(self, text: str, voice: str) -> str: ...

    def synthesize(self, text: str, voice: str) -> bytes: ...
