"""Constants for audio: the Google request, filenames and pacing."""

import re
from enum import StrEnum
from typing import Final

# The request AwesomeTTS makes (LANGUAGE_DECKS.md, section 6).
TTS_URL: Final[str] = "https://translate.google.com/translate_tts"
TTS_PARAMS: Final[dict[str, str]] = {
    "ie": "UTF-8",
    "ttsspeed": "1.0",
    "client": "tw-ob",
}
TTS_USER_AGENT: Final[str] = "Mozilla/5.0"
TTS_CHUNK_CHARS: Final[int] = 100
# Preferred places to cut a long text, best first.
TTS_SPLIT_GROUPS: Final[tuple[str, ...]] = (".?!。", ",;:、", " ", "-")
AUDIO_CONTENT_TYPE: Final[str] = "audio/mpeg"
MIN_CHUNK_BYTES: Final[int] = 1024

# Section 6 asks for 1-2 s between requests.
REQUEST_PAUSE_SECONDS: Final[float] = 1.5
RETRY_STATUSES: Final[frozenset[int]] = frozenset({429, 503})
# Not from the spec: a bounded retry that waits 5 s, then 10 s.
REQUEST_ATTEMPTS: Final[int] = 3
BACKOFF_SECONDS: Final[float] = 5.0
REQUEST_TIMEOUT_SECONDS: Final[float] = 30.0

GOOGLE_NAME_RE: Final[re.Pattern[str]] = re.compile(r"google(?:-[0-9a-f]{8}){5}\.mp3")
LEGACY_PREFIX: Final[str] = "googletts-"
# What AwesomeTTS hashes; the second form is on clips from 2019, without a speed.
HASH_FORMS: Final[tuple[str, ...]] = (
    "{text}/google/speed=1.0;voice={voice}",
    "{text}/google/voice={voice}",
)
# Voices found in the existing clips, for telling which one made a file.
KNOWN_VOICES: Final[tuple[str, ...]] = ("fr", "es", "zh-CN", "zh-TW", "zh-Hans")

CACHE_DIR: Final[str] = "audio_cache"


class SoundKind(StrEnum):
    GOOGLE_HASH = "google-hash"
    LEGACY = "legacy-googletts"
    FOREIGN = "foreign-name"
