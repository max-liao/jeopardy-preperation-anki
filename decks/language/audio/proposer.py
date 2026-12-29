"""Propose pronunciation audio for a blue-flagged card."""

from pathlib import Path

from anki_common.anki_types import AnkiBackend
from decks.language.audio.audio_helpers import classify_sound, headword, sound_names
from decks.language.audio.audio_types import AudioEngine, AudioRejectedError
from decks.language.audio.cache import cached_audio
from decks.language.engine.parse import parse
from decks.language.engine.render import render
from decks.language.language_consts import CJK_RE, SOUND_PREFIX, STAGED_MEDIA_DIR
from decks.language.language_types import (
    CardSnapshot,
    LanguageProfile,
    Media,
    Proposal,
    Skip,
    Splice,
)


class AudioProposer:
    def __init__(
        self,
        profile: LanguageProfile,
        engine: AudioEngine,
        backend: AnkiBackend,
        cache_dir: Path,
        run_dir: Path,
        replace_audio: bool = False,
    ) -> None:
        self._profile = profile
        self._engine = engine
        self._backend = backend
        self._cache_dir = cache_dir
        self._media_dir = run_dir / STAGED_MEDIA_DIR
        self._replace_audio = replace_audio

    def propose(self, card: CardSnapshot) -> Proposal | Skip:
        existing = [
            name for value in card.fields.values() for name in sound_names(value)
        ]
        if len(existing) > 1:
            return Skip("multiple-audio")
        if existing and not self._replace_audio:
            return Skip(f"has-audio ({classify_sound(existing[0])}: {existing[0]})")
        back = card.fields["Back"]
        document = parse(back)
        found = headword(document)
        if found is None:
            return Skip("no text in Back to speak")
        line, text = found
        if CJK_RE.search(text):
            return Skip("Chinese text in the headword line (misfiled note?)")
        name = self._engine.filename(text, self._profile.voice)
        tag = f"{SOUND_PREFIX}{name}]"
        if existing:
            old = f"{SOUND_PREFIX}{existing[0]}]"
            if existing[0] == name:
                return Skip("already has this audio")
            if old not in back:
                return Skip("the sound to replace is not in Back")
            changed = back.replace(old, tag)
        else:
            changed = render(document, [Splice(line.end, f" {tag}")])
        after = {**card.fields, "Back": changed}
        if name in self._backend.media_names(name):
            return Proposal(after)
        try:
            data = cached_audio(
                self._engine, self._cache_dir, text, self._profile.voice
            )
        except AudioRejectedError as error:
            return Skip(f"no audio: {error}")
        self._media_dir.mkdir(parents=True, exist_ok=True)
        (self._media_dir / name).write_bytes(data)
        return Proposal(after, (Media(name),))
