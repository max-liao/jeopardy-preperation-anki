import tempfile
import unittest
from pathlib import Path

from decks.language.audio.audio_consts import (
    REQUEST_ATTEMPTS,
    TTS_CHUNK_CHARS,
    SoundKind,
)
from decks.language.audio.audio_helpers import (
    classify_sound,
    google_filename,
    split_chunks,
    voice_of,
)
from decks.language.audio.audio_types import (
    AudioRejectedError,
    AudioUnavailableError,
    HttpReply,
)
from decks.language.audio.google import GoogleAudioEngine
from decks.language.audio.proposer import AudioProposer
from decks.language.french.profile import PROFILE
from decks.language.language_consts import STAGED_MEDIA_DIR, Need, PlanAction
from decks.language.language_types import (
    CardSnapshot,
    Media,
    Plan,
    PlanItem,
    Proposal,
    Skip,
    Skipped,
)
from decks.language.report import render_report
from decks.language.status import lint_note
from decks.language.tests.fake_backend import CARD_ID, NOTE_ID, FakeBackend

CLIP = b"m" * 2000


class Engine:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    def filename(self, text: str, voice: str) -> str:
        return google_filename(text, voice)

    def synthesize(self, text: str, voice: str) -> bytes:
        self.spoken.append(text)
        return CLIP


class HelperTests(unittest.TestCase):
    def test_filename_matches_awesometts(self) -> None:
        self.assertEqual(
            google_filename("悬崖", "zh-CN"),
            "google-8ca9f33a-3e27a639-df013ab6-f3e5ffb2-83ac0a61.mp3",
        )

    def test_older_filename_form_is_recognised(self) -> None:
        # A live 2019 clip for "volaille".
        name = "google-e19e8f03-d4f741ce-5cda33dd-6fde0076-1ffd7565.mp3"
        self.assertEqual(voice_of(name, "volaille"), "fr")

    def test_chunks_cut_at_sentence_then_space_then_hard(self) -> None:
        first = "a " * 30 + "end."
        second = "b " * 30
        self.assertEqual(split_chunks(f"{first} {second}"), [first, second.strip()])
        long = "x" * (TTS_CHUNK_CHARS + 5)
        self.assertEqual(split_chunks(long), ["x" * TTS_CHUNK_CHARS, "xxxxx"])

    def test_sound_kinds(self) -> None:
        self.assertEqual(
            classify_sound(google_filename("a", "fr")), SoundKind.GOOGLE_HASH
        )
        self.assertEqual(classify_sound("googletts-1.mp3"), SoundKind.LEGACY)
        self.assertEqual(classify_sound("reporter.mp3"), SoundKind.FOREIGN)


class GoogleTests(unittest.TestCase):
    def engine(self, *replies: HttpReply) -> GoogleAudioEngine:
        queue = list(replies)
        self.waits: list[float] = []
        return GoogleAudioEngine(lambda url: queue.pop(0), self.waits.append)

    def test_retries_then_succeeds(self) -> None:
        engine = self.engine(
            HttpReply(429, "", b""), HttpReply(200, "audio/mpeg", CLIP)
        )
        self.assertEqual(engine.synthesize("chien", "fr"), CLIP)
        self.assertEqual(self.waits, [5.0])

    def test_gives_up_after_the_bound(self) -> None:
        engine = self.engine(*[HttpReply(503, "", b"")] * REQUEST_ATTEMPTS)
        with self.assertRaises(AudioUnavailableError):
            engine.synthesize("chien", "fr")

    def test_rejects_what_is_not_audio(self) -> None:
        for reply in (
            HttpReply(200, "text/html", CLIP),
            HttpReply(200, "audio/mpeg", b"short"),
        ):
            with self.assertRaises(AudioRejectedError):
                self.engine(reply).synthesize("chien", "fr")


class ProposerTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.engine = Engine()
        self.backend = FakeBackend()

    def propose(
        self, back: str, front: str = "dog", replace: bool = False
    ) -> Proposal | Skip:
        proposer = AudioProposer(
            PROFILE,
            self.engine,
            self.backend,
            self.root / "cache",
            self.root / "run",
            replace,
        )
        fields = {"Front": front, "Back": back}
        return proposer.propose(CardSnapshot(CARD_ID, NOTE_ID, PROFILE.deck, 4, fields))

    def test_sound_goes_at_the_end_of_the_headword_line(self) -> None:
        name = google_filename("le chien", "fr")
        result = self.propose(
            '<img src="a.jpg"><br><b>le</b>&nbsp;chien<br>Le chien dort.'
        )
        assert isinstance(result, Proposal)
        self.assertEqual(
            result.after["Back"],
            f'<img src="a.jpg"><br><b>le</b>&nbsp;chien [sound:{name}]'
            "<br>Le chien dort.",
        )
        self.assertEqual(result.media, (Media(name),))
        staged = self.root / "run" / STAGED_MEDIA_DIR / name
        self.assertEqual(staged.read_bytes(), CLIP)
        self.assertEqual(self.engine.spoken, ["le chien"])

    def test_cached_clip_is_not_downloaded_again(self) -> None:
        self.propose("chien")
        self.propose("chien")
        self.assertEqual(self.engine.spoken, ["chien"])

    def test_clip_already_in_anki_is_only_referenced(self) -> None:
        self.backend.media[google_filename("chien", "fr")] = CLIP
        result = self.propose("chien")
        assert isinstance(result, Proposal)
        self.assertEqual(result.media, ())
        self.assertEqual(self.engine.spoken, [])

    def test_skips(self) -> None:
        for back, front, reason in (
            ("chien [sound:a.mp3]", "dog", "has-audio"),
            ("chien", "dog [sound:a.mp3]", "has-audio"),
            ("a [sound:a.mp3][sound:b.mp3]", "dog", "multiple-audio"),
            ('<img src="a.jpg">', "dog", "no text"),
            ("悬崖", "cliff", "Chinese"),
        ):
            result = self.propose(back, front)
            assert isinstance(result, Skip), back
            self.assertIn(reason, result.reason)

    def test_replace_swaps_the_tag_in_place(self) -> None:
        result = self.propose("chien [sound:a.mp3]<br>x", replace=True)
        assert isinstance(result, Proposal)
        name = google_filename("chien", "fr")
        self.assertEqual(result.after["Back"], f"chien [sound:{name}]<br>x")


class ReportAndLintTests(unittest.TestCase):
    def test_report_escapes_and_links_staged_audio(self) -> None:
        item = PlanItem(
            PlanAction.EDIT,
            CARD_ID,
            NOTE_ID,
            "Français",
            4,
            {"Front": "dog", "Back": "<b>chien</b>"},
            {"Front": "dog", "Back": "<b>chien</b> [sound:c.mp3]"},
            (Media("c.mp3"),),
            True,
        )
        plan = Plan(Need.AUDIO, "Français", (item,), (Skipped(7, "<why>"),))
        page = render_report(plan, "run", Path("/media"))
        self.assertIn("&lt;b&gt;chien", page)
        self.assertIn('src="media/c.mp3"', page)
        self.assertIn("&lt;why&gt;", page)

    def test_lint(self) -> None:
        backend = FakeBackend()
        name = google_filename("chien", "es")
        backend.add('<img src="gone.jpg">', f"chien [sound:{name}]")
        findings = lint_note(backend.notes[NOTE_ID], PROFILE, {name})
        self.assertEqual(findings, ["missing media gone.jpg", "wrong-voice audio (es)"])


if __name__ == "__main__":
    unittest.main()
