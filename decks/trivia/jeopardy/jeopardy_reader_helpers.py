"""Pure logic behind card_reader.py: which cards to read, in what batches, and what the
readers said.

A reader labels a card better than the rule in jeopardy_card_helpers.py but costs
tokens, so cards are read in order of how much a label would change their study
priority (`rank_by_pertinence`), grouped by category so a reader sees the whole board
(`plan_batches`, `format_batch`), and the verdicts are read back from the plain-text
format the reader protocol asks for (`parse_reader_output`). Everything here is pure
and deterministic.
"""

import html
import re
from collections.abc import Iterable, Mapping, Sequence

from decks.trivia.jeopardy.jeopardy_consts import (
    EVIDENCE_TARGET_SUBJECTS,
    READER_CODE_TO_SUBJECT,
    READER_CONTEXT_MARKER,
    READER_MATTERS_FROM_TIER,
    TIER_RANK,
)
from decks.trivia.jeopardy.jeopardy_types import (
    BatchCategory,
    ReaderBatchKey,
    ReaderLabel,
)

_TAG_RE = re.compile(r"<[^>]+>")
_CARD_LINE = "CARD"
_CARD_LINE_FIELDS = 4  # CARD | reader id | primary code | secondary code


def clean_card_text(raw: str) -> str:
    """A field as a reader should see it: no HTML, entities decoded, one line."""
    return " ".join(html.unescape(_TAG_RE.sub(" ", raw)).split())


def rank_by_pertinence(
    candidates: Iterable[int],
    current: Mapping[int, tuple[int, str]],
    predicted: Mapping[int, tuple[int, str]],
) -> list[int]:
    """Order cards by how much a label would matter to what gets studied, most first.

    A label matters to a card that it would lift into `medium` or `high`, and those
    come first, highest predicted score first: they are the topics that would
    start to be studied. Next come the cards that are already `medium` or `high`
    (studied now, whatever theme they show), by the same order. A card a label
    cannot bring into the studied tiers is left out.

    Args:
        candidates: note ids of the cards no reader has read
        current: note id -> (score, tier) as the collection would be scored today
        predicted: note id -> (score, tier) if every candidate had its likely
            subject and earned credit for it

    Returns:
        The candidates worth reading, in reading order
    """
    studied = TIER_RANK[READER_MATTERS_FROM_TIER]
    lifted: list[tuple[int, int]] = []
    visible: list[tuple[int, int]] = []
    for note_id in candidates:
        was = TIER_RANK[current[note_id][1]]
        score, tier = predicted[note_id]
        if TIER_RANK[tier] >= studied and TIER_RANK[tier] > was:
            lifted.append((score, note_id))
        elif was >= studied:
            visible.append((score, note_id))
    ordered = sorted(lifted, key=_best_first) + sorted(visible, key=_best_first)
    return [note_id for _score, note_id in ordered]


def _best_first(item: tuple[int, int]) -> tuple[int, int]:
    """Sort key: highest score first, note id as the tie-break."""
    score, note_id = item
    return (-score, note_id)


def plan_batches(
    order: Sequence[int],
    category_of: Mapping[int, str],
    members: Mapping[str, Sequence[int]],
    batch_size: int,
    chunk_cards: int,
    context_cards: int,
) -> list[list[BatchCategory]]:
    """Cut the reading order into batches that keep each category's cards together.

    Categories appear in the order of their best-ranked card, so the first batches
    hold the cards that matter most. A category with more than `chunk_cards` cards
    in the order is split, and a batch closes before it would exceed `batch_size`.

    Args:
        order: note ids to read, most pertinent first
        category_of: note id -> its category
        members: category -> every card in it (the source of context cards)
        batch_size: cards to label in one batch
        chunk_cards: the most cards of one category in one batch category
        context_cards: other cards of the category shown for context

    Returns:
        The batches, each a list of categories
    """
    by_category: dict[str, list[int]] = {}
    for note_id in order:
        by_category.setdefault(category_of[note_id], []).append(note_id)
    batches: list[list[BatchCategory]] = []
    batch: list[BatchCategory] = []
    size = 0
    for category, note_ids in by_category.items():
        for start in range(0, len(note_ids), chunk_cards):
            chunk = tuple(sorted(note_ids[start : start + chunk_cards]))
            if batch and size + len(chunk) > batch_size:
                batches.append(batch)
                batch, size = [], 0
            shown = set(chunk)
            context = [m for m in sorted(members[category]) if m not in shown]
            batch.append(BatchCategory(category, chunk, tuple(context[:context_cards])))
            size += len(chunk)
    if batch:
        batches.append(batch)
    return batches


def format_batch(
    batch_number: int,
    entries: Sequence[BatchCategory],
    texts: Mapping[int, tuple[str, str]],
) -> tuple[str, dict[str, ReaderBatchKey]]:
    """Render one batch as the reader protocol's input file, plus the key back to notes.

    Args:
        batch_number: 1-based, used in the ids the reader sees
        entries: the batch's categories
        texts: note id -> (clue, answer), already cleaned

    Returns:
        (the input file's text, category id -> its key)
    """
    lines: list[str] = []
    key: dict[str, ReaderBatchKey] = {}
    for unit, entry in enumerate(entries, 1):
        category_id = f"R{batch_number:02d}{unit:03d}"
        cards: dict[str, int] = {}
        lines.append(f"### {category_id}  CATEGORY: {entry.category}")
        for index, note_id in enumerate(entry.cards, 1):
            card_id = f"{category_id}-{index}"
            cards[card_id] = note_id
            clue, answer = texts[note_id]
            lines.append(f"[{card_id}] CLUE: {clue} || ANSWER: {answer}")
        for note_id in entry.context:
            clue, answer = texts[note_id]
            lines.append(f"{READER_CONTEXT_MARKER} CLUE: {clue} || ANSWER: {answer}")
        lines.append("")
        key[category_id] = ReaderBatchKey(category=entry.category, cards=cards)
    return "\n".join(lines), key


def parse_reader_output(
    text: str, note_ids: Mapping[str, int]
) -> dict[int, ReaderLabel]:
    """Read a reader's output file back into labels.

    Only `CARD|id|primary|secondary` lines count; category verdicts, blank lines and
    anything malformed are ignored, as are ids that are not in `note_ids` and
    primary codes the protocol does not define. A secondary that is not a content
    subject, or equals the primary, is dropped.

    Args:
        text: the reader's output file
        note_ids: reader card id -> note id, from the batch's key

    Returns:
        note id -> the reader's label, for every card line that could be read
    """
    labels: dict[int, ReaderLabel] = {}
    for line in text.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < _CARD_LINE_FIELDS or parts[0].upper() != _CARD_LINE:
            continue
        subject = READER_CODE_TO_SUBJECT.get(parts[2].upper())
        if subject is None or parts[1] not in note_ids:
            continue
        secondary = READER_CODE_TO_SUBJECT.get(parts[3].upper(), "")
        if secondary not in EVIDENCE_TARGET_SUBJECTS or secondary == subject:
            secondary = ""
        labels[note_ids[parts[1]]] = ReaderLabel(subject, secondary)
    return labels
