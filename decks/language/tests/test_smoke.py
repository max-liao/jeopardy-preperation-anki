import tempfile
import unittest
from pathlib import Path

from decks.language.language_types import LanguageDeckError
from decks.language.smoke_test import run_smoke
from decks.language.tests.fake_backend import FakeBackend


class SmokeTests(unittest.TestCase):
    def test_passes_on_a_working_backend_and_fails_on_a_refusal(self) -> None:
        for refuse, passes in ((set[str](), True), ({"set_flag"}, False)):
            backend = FakeBackend()
            backend.add("dog", "chien")
            backend.refuse = refuse
            with tempfile.TemporaryDirectory() as folder, self.assertLogs():
                if passes:
                    run_smoke(backend, Path(folder) / "run")
                else:
                    with self.assertRaises(LanguageDeckError):
                        run_smoke(backend, Path(folder) / "run")
