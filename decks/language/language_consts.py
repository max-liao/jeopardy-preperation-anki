"""Constants for the language decks."""

import re
from enum import IntEnum, StrEnum
from typing import Final

LANGUAGE_DECKS: Final[tuple[str, ...]] = ("Français", "Español", "中文")
FIELD_NAMES: Final[tuple[str, ...]] = ("Front", "Back")
NEEDS_REVIEW_TAG: Final[str] = "needs-review"
CARD_QUERY: Final[str] = 'deck:"{deck}" flag:{flag}'
EXCLUDE_NEEDS_REVIEW: Final[str] = f" -tag:{NEEDS_REVIEW_TAG}"
DECK_QUERY: Final[str] = 'deck:"{deck}"'
# Notes per read, so each request holds Anki's GUI only briefly.
READ_BATCH: Final[int] = 500

PLAN_FILE: Final[str] = "plan.json"
JOURNAL_FILE: Final[str] = "journal.jsonl"
STAGED_MEDIA_DIR: Final[str] = "media"
BACKUP_GLOB: Final[str] = "*.colpkg"
# The user's choice (2026-12-29): in use, Anki backed up every 35 to 41 minutes.
BACKUP_MAX_AGE_SECONDS: Final[int] = 3600
BACKUPS_DIR: Final[str] = "backups"
COLLECTION_FILES: Final[tuple[str, ...]] = ("collection.anki2", "collection.anki2-wal")
REPORT_FILE: Final[str] = "report.html"


class Need(IntEnum):
    """The flag that asks for each kind of edit (LANGUAGE_DECKS.md, section 1)."""

    CONTEXT = 2
    IMAGE = 3
    AUDIO = 4


class PlanAction(StrEnum):
    EDIT = "edit"
    CLEAR_FLAG_ONLY = "complete-clear-flag-only"


class Event(StrEnum):
    INTENT = "intent"
    COMMITTED = "committed"
    FAILED = "failed"
    REVERTED = "reverted"


class Outcome(StrEnum):
    APPLIED = "applied"
    REVERTED = "reverted"
    SKIPPED = "skipped"
    FAILED = "failed"


class TokenKind(StrEnum):
    TEXT = "text"
    SOUND = "sound"
    IMAGE = "image"
    BREAK = "break"
    TAG = "tag"


# A quoted attribute may contain ">", so quoted runs are matched whole.
TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<comment><!--.*?-->)"
    r"|(?P<tag></?(?P<name>[A-Za-z][A-Za-z0-9:-]*)"
    r"""(?:"[^"]*"|'[^']*'|[^'"<>])*>)"""
    r"|(?P<sound>\[sound:[^\]]*\])",
    re.DOTALL,
)
# Tags that end a visual line. A raw newline is only a soft wrap.
BREAK_TAGS: Final[frozenset[str]] = frozenset(
    "br div p li ul ol pre hr table tr h1 h2 h3 h4 h5 h6".split()
)
IMAGE_TAG: Final[str] = "img"
IMAGE_SOURCE_RE: Final[re.Pattern[str]] = re.compile(
    r"""\bsrc\s*=\s*(?P<quote>["'])(?P<name>.*?)(?P=quote)""", re.IGNORECASE
)
SOUND_PREFIX: Final[str] = "[sound:"
CJK_RE: Final[re.Pattern[str]] = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
# A headword line: CJK characters with CJK punctuation and spaces, nothing else.
PURE_CJK_RE: Final[re.Pattern[str]] = re.compile(
    r"[\s\u3000-\u303f\uff00-\uff0f\uff1a-\uff20]*"
    r"(?:[\u3400-\u4dbf\u4e00-\u9fff][\s\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff"
    r"\uff00-\uff0f\uff1a-\uff20]*)+"
)
