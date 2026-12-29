"""Read-only counts and lint for the language decks."""

from collections.abc import Iterator, Sequence, Set
from itertools import batched

from anki_common.anki_types import AnkiBackend, NoteInfo
from decks.language.audio.audio_helpers import (
    classify_sound,
    headword,
    sound_names,
    voice_of,
)
from decks.language.audio.audio_consts import SoundKind
from decks.language.engine.parse import parse, token_text
from decks.language.language_consts import (
    CARD_QUERY,
    CJK_RE,
    DECK_QUERY,
    IMAGE_SOURCE_RE,
    NEEDS_REVIEW_TAG,
    READ_BATCH,
    Need,
    TokenKind,
)
from decks.language.language_types import LanguageProfile


def flag_counts(backend: AnkiBackend, deck: str) -> dict[Need, int]:
    return {
        need: len(backend.find_cards(CARD_QUERY.format(deck=deck, flag=need.value)))
        for need in Need
    }


def deck_notes(backend: AnkiBackend, deck: str) -> Iterator[NoteInfo]:
    cards = backend.find_cards(DECK_QUERY.format(deck=deck))
    for batch in batched(cards, READ_BATCH):
        note_ids = [card.note_id for card in backend.cards_info(batch).values()]
        yield from backend.notes_info(note_ids).values()


def _image_names(field: str) -> list[str]:
    document = parse(field)
    names: list[str] = []
    for token in document.tokens:
        if token.kind is TokenKind.IMAGE:
            found = IMAGE_SOURCE_RE.search(token_text(document, token))
            # A linked image is not a file in the media folder.
            if found and "://" not in found["name"]:
                names.append(found["name"])
    return names


def lint_note(
    note: NoteInfo, profile: LanguageProfile | None, media: Set[str]
) -> list[str]:
    """`profile` is None for 中文, whose language is not checked yet."""
    values: Sequence[str] = tuple(note.fields.values())
    findings = [
        f"missing media {name}"
        for value in values
        for name in (*sound_names(value), *_image_names(value))
        if name not in media
    ]
    if NEEDS_REVIEW_TAG in note.tags:
        findings.append(f"tagged {NEEDS_REVIEW_TAG}")
    if profile is None:
        return findings
    found = headword(parse(note.fields.get("Back", "")))
    if found is None:
        return findings
    text = found[1]
    if CJK_RE.search(text):
        findings.append("misfiled: Chinese headword")
    for name in sound_names(note.fields["Back"]):
        if classify_sound(name) is SoundKind.GOOGLE_HASH:
            voice = voice_of(name, text)
            if voice not in (None, profile.voice):
                findings.append(f"wrong-voice audio ({voice})")
    return findings
