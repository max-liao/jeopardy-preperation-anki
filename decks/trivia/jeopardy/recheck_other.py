"""Re-ask the name-only classifier about the categories it left in `Other`.

classify_categories.py judges a category from its name alone, and a run leaves many
categories that plainly name a subject (A PLACE IN HISTORY, CIVIL WAR GENERALS,
STEVEN SPIELBERG) in `Other`: asked again, the same model places them. Its answers
are not stable from run to run, so this asks several times, each time with the
categories shuffled into different batches, and moves a category only when EVERY
pass puts it under the same real subject (see jeopardy_recheck_helpers.py).

Each pass is checkpointed after every batch, so an interrupted run resumes where it
stopped and `--apply` can be run later without asking the model anything again.

Usage:
  python -m decks.trivia.jeopardy.recheck_other [--taxonomy PATH] [--passes-file PATH]
      [--passes N] [--batch-size N] [--workers N] [--model haiku] [--limit N] [--apply]

Without --apply the taxonomy is not touched: the run reports what would move. With
it, the agreed moves are written to the taxonomy (sub-categories normalized by
consolidate_taxonomy.py). Categories pinned in MANUAL_OVERRIDES are never asked about.
Then refresh as usual: smart_prep.py picks the taxonomy up.
"""

import argparse
import json
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from decks.trivia.jeopardy.classify_categories import classify_batch, get_claude_bin
from decks.trivia.jeopardy.consolidate_taxonomy import MANUAL_OVERRIDES, consolidate
from decks.trivia.jeopardy.jeopardy_consts import (
    CLASSIFY_MODEL_DEFAULT,
    CLASSIFY_WORKERS,
    EVIDENCE_REPORT_TOP_N,
    RECHECK_BATCH_SIZE,
    RECHECK_PASSES,
    RECHECK_PASSES_PATH_DEFAULT,
    TAXONOMY_PATH_DEFAULT,
)
from decks.trivia.jeopardy.jeopardy_recheck_helpers import (
    agreed_moves,
    pass_batches,
    recheck_candidates,
)
from decks.trivia.jeopardy.jeopardy_types import RecheckPass, TaxonomyEntry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s — %(levelname)s — %(message)s",
)
logger = logging.getLogger(__name__)

# One category as the taxonomy JSON stores it: subject / sub_category / secondary_subject.
RawTaxonomy = dict[str, dict[str, str]]
PASSES_KEY = "passes"
TAXONOMY_JSON_INDENT = 2
PASSES_JSON_INDENT = 1


def write_json(path: Path, payload: object, indent: int) -> None:
    """Write `payload` as JSON atomically, so a crash never leaves a half-written file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=indent)
    tmp.replace(path)


def load_taxonomy(path: Path) -> RawTaxonomy:
    """Read the taxonomy exactly as stored (no defaults filled in)."""
    with open(path, encoding="utf-8") as f:
        raw: RawTaxonomy = json.load(f)
    return raw


def taxonomy_entries(raw: RawTaxonomy) -> dict[str, TaxonomyEntry]:
    """The taxonomy as (subject, sub_category, secondary_subject) tuples."""
    return {
        category: (
            info["subject"],
            info["sub_category"],
            info.get("secondary_subject", ""),
        )
        for category, info in raw.items()
    }


def load_passes(path: Path) -> list[RecheckPass]:
    """Read the checkpointed passes (none if the file does not exist yet)."""
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        raw: dict[str, list[dict[str, list[str]]]] = json.load(f)
    return [
        {category: (e[0], e[1], e[2]) for category, e in one_pass.items()}
        for one_pass in raw[PASSES_KEY]
    ]


def save_passes(path: Path, passes: list[RecheckPass]) -> None:
    """Checkpoint every pass so far."""
    write_json(path, {PASSES_KEY: passes}, PASSES_JSON_INDENT)


def run_pass(
    number: int,
    candidates: list[str],
    passes: list[RecheckPass],
    passes_path: Path,
    batch_size: int,
    workers: int,
    model: str,
) -> None:
    """Ask the model about every candidate this pass has not answered yet.

    A batch that fails for good (see `classify_batch`) is left unanswered, so the next
    run asks again; a category the model skipped or left in `Other` is an answer of
    `Other`, which simply does not agree with anything.

    Args:
        number: which pass this is, counting from 0 (also seeds the batch order)
        candidates: every category being rechecked
        passes: the passes so far; this pass's result is added in place
        passes_path: where each batch is checkpointed
        batch_size: categories per model call
        workers: concurrent model calls
        model: model alias or ID
    """
    while len(passes) <= number:
        passes.append({})
    this_pass = passes[number]
    pending = [category for category in candidates if category not in this_pass]
    batches = pass_batches(pending, number, batch_size)
    logger.info(
        f"Pass {number + 1}: {len(pending)} categories to ask about "
        f"({len(candidates) - len(pending)} already answered), {len(batches)} batches"
    )
    claude_bin = get_claude_bin()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(classify_batch, b, model, claude_bin) for b in batches]
        for done, future in enumerate(as_completed(futures), start=1):
            for category, found in future.result().items():
                this_pass[category] = (
                    found["subject"],
                    found["sub_category"],
                    found["secondary_subject"],
                )
            save_passes(passes_path, passes)
            logger.info(f"Pass {number + 1}: batch {done}/{len(batches)} done")


def apply_moves(
    raw: RawTaxonomy, moves: dict[str, TaxonomyEntry]
) -> tuple[RawTaxonomy, dict[str, str]]:
    """Move each agreed category in the taxonomy, normalizing its sub-category.

    The consolidation step is run on the moved entries only: the rest of the taxonomy
    is left byte for byte as it was, and the file's order is kept, so a git diff shows
    exactly the categories that moved.

    Args:
        raw: the taxonomy as stored
        moves: output of `agreed_moves`

    Returns:
        (a new taxonomy; the sub-category renames consolidation applied)
    """
    moved: RawTaxonomy = {
        category: {
            "subject": subject,
            "sub_category": sub_category,
            "secondary_subject": secondary,
        }
        for category, (subject, sub_category, secondary) in moves.items()
    }
    consolidated, merge_log = consolidate(moved)
    return {**raw, **consolidated}, merge_log


def log_moves(candidates: int, moves: dict[str, TaxonomyEntry]) -> None:
    """Summarize what the passes agreed on, by subject."""
    logger.info(
        f"{len(moves)} of {candidates} Other categories agreed on a real subject "
        f"({100 * len(moves) / max(candidates, 1):.1f}%)"
    )
    for subject, count in Counter(entry[0] for entry in moves.values()).most_common():
        logger.info(f"  {count:>5} -> {subject}")
    for category in sorted(moves)[:EVIDENCE_REPORT_TOP_N]:
        logger.info(f"  e.g. {category}: {moves[category][0]} / {moves[category][1]}")


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Re-ask the name-only classifier about categories left in Other"
    )
    parser.add_argument("--taxonomy", default=TAXONOMY_PATH_DEFAULT)
    parser.add_argument("--passes-file", default=RECHECK_PASSES_PATH_DEFAULT)
    parser.add_argument("--passes", type=int, default=RECHECK_PASSES)
    parser.add_argument("--batch-size", type=int, default=RECHECK_BATCH_SIZE)
    parser.add_argument("--workers", type=int, default=CLASSIFY_WORKERS)
    parser.add_argument("--model", default=CLASSIFY_MODEL_DEFAULT)
    parser.add_argument("--limit", type=int, help="Only recheck the first N (testing)")
    parser.add_argument(
        "--apply", action="store_true", help="Write the agreed moves to the taxonomy"
    )
    args = parser.parse_args()

    taxonomy_path = Path(args.taxonomy)
    passes_path = Path(args.passes_file)
    raw = load_taxonomy(taxonomy_path)
    candidates = recheck_candidates(taxonomy_entries(raw), MANUAL_OVERRIDES.keys())
    if args.limit:
        candidates = candidates[: args.limit]
    logger.info(f"{len(candidates)} categories are in Other and not pinned")

    passes = load_passes(passes_path)
    for number in range(args.passes):
        run_pass(
            number,
            candidates,
            passes,
            passes_path,
            args.batch_size,
            args.workers,
            args.model,
        )
    unanswered = sum(
        1 for one_pass in passes[: args.passes] for c in candidates if c not in one_pass
    )
    if unanswered:
        logger.warning(f"{unanswered} answers are missing (failed batches): run again")

    asked = set(candidates)
    moves = {
        category: entry
        for category, entry in agreed_moves(passes[: args.passes]).items()
        if category in asked
    }
    log_moves(len(candidates), moves)
    if not args.apply:
        logger.info("Not applied (pass --apply to write the taxonomy)")
        return
    updated, merge_log = apply_moves(raw, moves)
    write_json(taxonomy_path, updated, TAXONOMY_JSON_INDENT)
    logger.info(
        f"✓ Moved {len(moves)} categories in {taxonomy_path} "
        f"({len(merge_log)} sub-category labels normalized)"
    )


if __name__ == "__main__":
    main()
