"""Pure helpers: filenames, text chunks and where the headword is."""

import hashlib
import urllib.parse

from decks.language.audio.audio_consts import (
    GOOGLE_NAME_RE,
    HASH_FORMS,
    KNOWN_VOICES,
    LEGACY_PREFIX,
    TTS_CHUNK_CHARS,
    TTS_PARAMS,
    TTS_SPLIT_GROUPS,
    TTS_URL,
    SoundKind,
)
from decks.language.engine.parse import parse, sounds, visible_text
from decks.language.language_consts import SOUND_PREFIX
from decks.language.language_types import Document, Line


def _hashed_name(form: str, text: str, voice: str) -> str:
    digest = hashlib.sha1(form.format(text=text, voice=voice).encode()).hexdigest()
    parts = (digest[:8], digest[8:16], digest[16:24], digest[24:32], digest[32:])
    return f"google-{'-'.join(parts)}.mp3"


def google_filename(text: str, voice: str) -> str:
    """AwesomeTTS' name: derived from the text and voice, not the audio."""
    return _hashed_name(HASH_FORMS[0], text, voice)


def _cut(text: str) -> int:
    window = text[:TTS_CHUNK_CHARS]
    for group in TTS_SPLIT_GROUPS:
        last = max(window.rfind(mark) for mark in group)
        if last > 0:
            return last + 1
    return TTS_CHUNK_CHARS


def split_chunks(text: str) -> list[str]:
    chunks: list[str] = []
    rest = text.strip()
    while len(rest) > TTS_CHUNK_CHARS:
        cut = _cut(rest)
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        chunks.append(rest)
    return chunks


def request_url(chunk: str, voice: str, index: int, total: int) -> str:
    query = {
        **TTS_PARAMS,
        "q": chunk,
        "tl": voice,
        "total": str(total),
        "idx": str(index),
        "textlen": str(len(chunk)),
    }
    return f"{TTS_URL}?{urllib.parse.urlencode(query)}"


def sound_names(field: str) -> list[str]:
    """The file names in the field's [sound:…] references."""
    return [tag[len(SOUND_PREFIX) : -1] for tag in sounds(parse(field))]


def classify_sound(name: str) -> SoundKind:
    if GOOGLE_NAME_RE.fullmatch(name):
        return SoundKind.GOOGLE_HASH
    return SoundKind.LEGACY if name.startswith(LEGACY_PREFIX) else SoundKind.FOREIGN


def spoken_text(document: Document, line: Line) -> str:
    return " ".join(visible_text(document, line).split())


def headword(document: Document) -> tuple[Line, str] | None:
    """The first line with words in it, and those words."""
    for line in document.lines:
        if text := spoken_text(document, line):
            return line, text
    return None


def voice_of(name: str, text: str) -> str | None:
    """The known voice whose AwesomeTTS name for `text` is `name`."""
    return next(
        (
            voice
            for voice in KNOWN_VOICES
            for form in HASH_FORMS
            if _hashed_name(form, text, voice) == name
        ),
        None,
    )
