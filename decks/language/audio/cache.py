"""Keep every downloaded clip under its filename."""

from pathlib import Path

from decks.language.audio.audio_types import AudioEngine


def cached_audio(engine: AudioEngine, cache_dir: Path, text: str, voice: str) -> bytes:
    path = cache_dir / engine.filename(text, voice)
    if path.is_file():
        return path.read_bytes()
    data = engine.synthesize(text, voice)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Rename into place so a cut-off write is never read back as a clip.
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)
    return data
