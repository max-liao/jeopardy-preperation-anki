"""Pure logic behind recheck_other.py: what to re-ask, in what batches, and what to trust.

classify_categories.py judges a category from its NAME alone, and its answer is not
stable: asked again, it places many categories it had left in `Other` (A PLACE IN
HISTORY, STEVEN SPIELBERG) under a real subject. One extra run is no more reliable
than the first, so a category moves only when every pass agrees on the same real
subject. Everything here is pure and deterministic.
"""

import random
from collections.abc import Collection, Mapping, Sequence

from decks.trivia.jeopardy.jeopardy_consts import SUBJECT_OTHER
from decks.trivia.jeopardy.jeopardy_types import RecheckPass, TaxonomyEntry


def recheck_candidates(
    taxonomy: Mapping[str, TaxonomyEntry], protected: Collection[str]
) -> list[str]:
    """The categories the name-only pass left in `Other`, minus the pinned ones.

    Args:
        taxonomy: category -> (subject, sub_category, secondary_subject)
        protected: categories a human has pinned (MANUAL_OVERRIDES); a pinned
            grab-bag such as POTPOURRI is `Other` on purpose

    Returns:
        The candidates, in name order
    """
    return sorted(
        category
        for category, entry in taxonomy.items()
        if entry[0] == SUBJECT_OTHER and category not in protected
    )


def pass_batches(
    pending: Sequence[str], pass_number: int, batch_size: int
) -> list[list[str]]:
    """Split the categories still to ask about into this pass's batches.

    The order is a shuffle seeded by the pass number, so a category meets different
    neighbours in each pass and the passes can disagree for real.

    Args:
        pending: the categories this pass has not answered yet
        pass_number: which pass this is (any int; the same number gives the same order)
        batch_size: categories per batch

    Returns:
        The batches, each of at most `batch_size`
    """
    order = sorted(pending)
    random.Random(pass_number).shuffle(order)
    return [order[i : i + batch_size] for i in range(0, len(order), batch_size)]


def agreed_moves(passes: Sequence[RecheckPass]) -> dict[str, TaxonomyEntry]:
    """The categories every pass put under the same real subject.

    The sub-category is the first pass's (the passes name them freely, and the
    consolidation step canonicalizes). The secondary subject is kept only where every
    pass names the same one: it is a second claim on top of the first.

    Args:
        passes: one result per pass, each category -> what that pass said. A category
            a pass never answered (a failed batch) counts as not agreeing.

    Returns:
        category -> its entry, for the categories that qualify; empty without passes
    """
    if not passes:
        return {}
    first, rest = passes[0], passes[1:]
    moves: dict[str, TaxonomyEntry] = {}
    for category, (subject, sub_category, secondary) in first.items():
        if subject == SUBJECT_OTHER:
            continue
        others = [later.get(category) for later in rest]
        if any(entry is None or entry[0] != subject for entry in others):
            continue
        agreed = all(entry is not None and entry[2] == secondary for entry in others)
        moves[category] = (subject, sub_category, secondary if agreed else "")
    return moves
