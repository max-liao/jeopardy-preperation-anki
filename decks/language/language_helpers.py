"""Pure helpers for the language engine, and the backup check."""

import time
from collections.abc import Mapping

from anki_common.anki_consts import ANKIWEB_COLLECTION_LIMIT_BYTES
from decks.language.language_consts import BACKUP_GLOB
from decks.language.language_types import (
    BackupPolicy,
    FreshBackup,
    LanguageDeckError,
    PlanItem,
)


def headroom_bytes(collection_bytes: int) -> int:
    return ANKIWEB_COLLECTION_LIMIT_BYTES - collection_bytes


def field_bytes(fields: Mapping[str, str]) -> int:
    return sum(len(value.encode()) for value in fields.values())


def growth_bytes(items: list[PlanItem]) -> int:
    return sum(field_bytes(item.after) - field_bytes(item.before) for item in items)


def require_backup(policy: BackupPolicy, now: float | None = None) -> None:
    if not isinstance(policy, FreshBackup):
        return
    newest = max(
        (path.stat().st_mtime for path in policy.directory.glob(BACKUP_GLOB)),
        default=None,
    )
    moment = time.time() if now is None else now
    if newest is None or moment - newest > policy.max_age_seconds:
        raise LanguageDeckError(
            f"nothing applied: no backup in {policy.directory} younger than "
            f"{policy.max_age_seconds / 3600:g} hours (in Anki use File > Create Backup, "
            "or pass --i-have-a-backup)"
        )
