"""Append-only record of each run, and JSON forms of plans and records."""

import json
import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from pathlib import Path

from anki_common.anki_helpers import (
    as_bool,
    as_dict,
    as_int,
    as_list,
    as_str,
    same_fields,
)
from anki_common.anki_types import AnkiConnectError, JsonValue
from decks.language.language_consts import (
    JOURNAL_FILE,
    PLAN_FILE,
    Event,
    Need,
    PlanAction,
)
from decks.language.language_types import (
    JournalRecord,
    LanguageDeckError,
    Media,
    Plan,
    PlanItem,
    Skipped,
)

logger = logging.getLogger(__name__)


def _fields(value: JsonValue, what: str) -> dict[str, str]:
    return {key: as_str(item, key) for key, item in as_dict(value, what).items()}


def _strings(value: JsonValue, what: str) -> tuple[str, ...]:
    return tuple(as_str(item, what) for item in as_list(value, what))


def _record(value: JsonValue) -> JournalRecord:
    data = as_dict(value, "journal record")
    return JournalRecord(
        event=Event(as_str(data.get("event"), "event")),
        note_id=as_int(data.get("note_id"), "note_id"),
        card_id=as_int(data.get("card_id"), "card_id"),
        flag=as_int(data.get("flag"), "flag"),
        before=_fields(data.get("before"), "before"),
        after=_fields(data.get("after"), "after"),
        tags_added=_strings(data.get("tags_added"), "tags_added"),
        tags_removed=_strings(data.get("tags_removed"), "tags_removed"),
        reason=as_str(data.get("reason"), "reason"),
    )


def read_journal(run_dir: Path) -> list[JournalRecord]:
    """A last line with no newline was cut off mid-write and is left out."""
    path = run_dir / JOURNAL_FILE
    if not path.exists():
        return []
    *complete, tail = path.read_bytes().split(b"\n")
    if tail:
        logger.warning("%s ends in a cut-off line; ignoring it", path)
    records: list[JournalRecord] = []
    for number, line in enumerate(complete, 1):
        try:
            records.append(_record(json.loads(line)))
        except (ValueError, AnkiConnectError) as error:
            raise LanguageDeckError(f"{path} line {number}: {error}") from error
    return records


def append_record(run_dir: Path, record: JournalRecord) -> None:
    """Write and fsync one line, dropping any cut-off line first."""
    path = run_dir / JOURNAL_FILE
    line = json.dumps(asdict(record), ensure_ascii=False).encode() + b"\n"
    with path.open("a+b") as handle:
        handle.seek(0)
        existing = handle.read()
        if existing and not existing.endswith(b"\n"):
            handle.truncate(existing.rfind(b"\n") + 1)
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def latest_by_note(records: Iterable[JournalRecord]) -> dict[int, JournalRecord]:
    return {record.note_id: record for record in records}


def unfinished_edits(runs_dir: Path) -> dict[int, list[Mapping[str, str]]]:
    """Intended fields of edits that were started and never committed."""
    found: dict[int, list[Mapping[str, str]]] = {}
    if not runs_dir.exists():
        return found
    for run_dir in sorted(path for path in runs_dir.iterdir() if path.is_dir()):
        for note_id, record in latest_by_note(read_journal(run_dir)).items():
            if record.event in (Event.INTENT, Event.FAILED) and not same_fields(
                record.before, record.after
            ):
                found.setdefault(note_id, []).append(record.after)
    return found


def write_plan(run_dir: Path, plan: Plan) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(asdict(plan), ensure_ascii=False, indent=2)
    (run_dir / PLAN_FILE).write_text(text + "\n", encoding="utf-8")


def _item(value: JsonValue) -> PlanItem:
    data = as_dict(value, "plan item")
    return PlanItem(
        action=PlanAction(as_str(data.get("action"), "action")),
        card_id=as_int(data.get("card_id"), "card_id"),
        note_id=as_int(data.get("note_id"), "note_id"),
        deck=as_str(data.get("deck"), "deck"),
        flag=as_int(data.get("flag"), "flag"),
        before=_fields(data.get("before"), "before"),
        after=_fields(data.get("after"), "after"),
        media=tuple(
            Media(as_str(as_dict(item, "media").get("filename"), "filename"))
            for item in as_list(data.get("media"), "media")
        ),
        approved=as_bool(data.get("approved"), "approved"),
    )


def read_plan(run_dir: Path) -> Plan:
    path = run_dir / PLAN_FILE
    try:
        data = as_dict(json.loads(path.read_text(encoding="utf-8")), "plan")
        skipped = [
            as_dict(item, "skipped") for item in as_list(data.get("skipped"), "skipped")
        ]
        return Plan(
            need=Need(as_int(data.get("need"), "need")),
            deck=as_str(data.get("deck"), "deck"),
            items=tuple(_item(item) for item in as_list(data.get("items"), "items")),
            skipped=tuple(
                Skipped(
                    as_int(item.get("note_id"), "note_id"),
                    as_str(item.get("reason"), "reason"),
                )
                for item in skipped
            ),
        )
    except (OSError, ValueError, AnkiConnectError) as error:
        raise LanguageDeckError(f"cannot read {path}: {error}") from error
