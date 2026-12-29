"""Per-card subjects for cards whose category names no subject.

jeopardy_taxonomy_helpers.py judges a whole CATEGORY from the answers of its cards.
That cannot help a grab-bag ("POTPOURRI"), whose five clues test five different
things, nor a category whose clues share a subject but whose answers point
elsewhere: "George Loveless was sent to this distant place in 1834" is a history
clue in a category whose answers (Australia, New Guinea, the Philippines) are
mostly places. Both kept showing "Frequently asked theme: Other".

This module judges one CARD from two independent signals:

1. The clue's words: the naive Bayes clue model built in
   jeopardy_taxonomy_helpers.py, applied to this clue alone.
2. The answer: the share of the classified categories the answer appears in that
   belong to each subject. "Australia" votes for Geography, which is why the answer
   alone would misfile the Loveless card.

The two are added as a product of experts (see CARD_SUBJECT_ANSWER_WEIGHT). The best
subject is shown only when it leads the runner-up by enough (a card with no
evidence stays "Other"), and never when the clue itself reads as wordplay. As in
the category rules, everything here is pure and deterministic.

A card's own subject changes only what the card shows. Categories pinned in
MANUAL_OVERRIDES keep their label, and that includes the grab-bags pinned as
"Other" (POTPOURRI, HODGEPODGE...): a pin says the CATEGORY has no subject, which
is exactly when a card's own evidence is wanted. A category whose card-by-card
subjects were reviewed and rejected is listed in NO_CARD_SUBJECTS instead.

The rule reaches only the cards where the clue and the answer agree strongly. A
READER's verdict (an LLM that saw the card's category name, clue and answer; see
card_reader.py) is more reliable and, where one exists, replaces the rule's label.
"""

import math
from collections import Counter
from collections.abc import Collection, Iterable, Mapping

from decks.trivia.jeopardy.jeopardy_consts import (
    CARD_SUBJECT_ANSWER_SMOOTHING,
    CARD_SUBJECT_ANSWER_WEIGHT,
    CARD_SUBJECT_MIN_GAP_BY_SOURCE,
    CARD_SUBJECT_NEVER_SHOWN,
    EVIDENCE_FLOAT_TOLERANCE,
    EVIDENCE_TARGET_SUBJECTS,
    SUBJECT_OTHER,
    SUBJECT_WORDPLAY,
)
from decks.trivia.jeopardy.jeopardy_taxonomy_helpers import (
    AnswerVotes,
    answer_shares,
    category_subject,
    clue_log_likelihood,
    clue_words,
)
from decks.trivia.jeopardy.jeopardy_types import (
    CardSubject,
    CardText,
    ClueVocabulary,
    ReaderLabel,
    TaxonomyEntry,
)


def card_source_subject(
    category: str, taxonomy: Mapping[str, TaxonomyEntry]
) -> str | None:
    """The category label a card is labeled from, if its category qualifies.

    Args:
        category: normalized (uppercased) on-air category
        taxonomy: category -> (subject, sub_category, secondary_subject)

    Returns:
        A key of CARD_SUBJECT_MIN_GAP_BY_SOURCE (a category missing from the
        taxonomy counts as "Other"), or None when the card keeps its category's
        subject
    """
    subject = category_subject(category, taxonomy)
    return subject if subject in CARD_SUBJECT_MIN_GAP_BY_SOURCE else None


def card_subject_scores(
    words: Mapping[str, int],
    answer_key: str,
    votes: AnswerVotes,
    vocabulary: ClueVocabulary,
    subjects: Iterable[str],
) -> dict[str, float]:
    """Score each subject for one card: what the clue and the answer both say.

    Args:
        words: word -> occurrences in the card's clue
        answer_key: the card's normalized answer ("" if unusable)
        votes: output of `build_answer_votes`
        vocabulary: output of `build_clue_vocabulary`
        subjects: the subjects to score

    Returns:
        subject -> clue log-likelihood + CARD_SUBJECT_ANSWER_WEIGHT * ln(the
        answer's share of that subject + CARD_SUBJECT_ANSWER_SMOOTHING). An answer
        with too few votes to judge has no shares, which shifts every subject
        alike.
    """
    shares = answer_shares(votes.get(answer_key, {}))
    return {
        subject: clue_log_likelihood(words, subject, vocabulary)
        + CARD_SUBJECT_ANSWER_WEIGHT
        * math.log(shares.get(subject, 0.0) + CARD_SUBJECT_ANSWER_SMOOTHING)
        for subject in subjects
    }


def label_card(
    card: CardText,
    source: str,
    votes: AnswerVotes,
    vocabulary: ClueVocabulary,
) -> CardSubject | None:
    """The subject a card's own clue and answer agree on, if they are decisive.

    Subjects with no clue words at all are skipped, for the same reason
    `clue_subject` skips them: smoothing would rate every word alike for them,
    which is not evidence of anything.

    Args:
        card: the card to label
        source: the card's category label, a key of CARD_SUBJECT_MIN_GAP_BY_SOURCE
        votes: output of `build_answer_votes`
        vocabulary: output of `build_clue_vocabulary`

    Returns:
        The label, or None when the best subject is one that is never shown
        (CARD_SUBJECT_NEVER_SHOWN), does not lead the runner-up by
        CARD_SUBJECT_MIN_GAP_BY_SOURCE[source], or the clue's words read as
        wordplay more than as the best subject
    """
    subjects = [s for s in EVIDENCE_TARGET_SUBJECTS if vocabulary.totals[s] > 0]
    if len(subjects) < 2:
        return None
    words = Counter(clue_words(card.clue))
    scores = card_subject_scores(words, card.answer_key, votes, vocabulary, subjects)
    best, runner_up = sorted(subjects, key=lambda subject: -scores[subject])[:2]
    gap = scores[best] - scores[runner_up]
    threshold = CARD_SUBJECT_MIN_GAP_BY_SOURCE[source]
    if best in CARD_SUBJECT_NEVER_SHOWN or gap < threshold - EVIDENCE_FLOAT_TOLERANCE:
        return None
    if vocabulary.totals[SUBJECT_WORDPLAY] > 0 and clue_log_likelihood(
        words, SUBJECT_WORDPLAY, vocabulary
    ) > clue_log_likelihood(words, best, vocabulary):
        return None
    return CardSubject(
        note_id=card.note_id,
        category=card.category,
        source_subject=source,
        subject=best,
        gap=gap,
        runner_up=runner_up,
    )


def label_cards(
    cards: Iterable[CardText],
    taxonomy: Mapping[str, TaxonomyEntry],
    exempt: Collection[str],
    votes: AnswerVotes,
    vocabulary: ClueVocabulary,
) -> list[CardSubject]:
    """Find the cards of subject-less categories whose own evidence is decisive.

    Args:
        cards: every Jeopardy card in the deck
        taxonomy: category -> (subject, sub_category, secondary_subject), after the
            category rules have run, so the moved categories vote
        exempt: categories whose cards keep their category's subject
            (NO_CARD_SUBJECTS)
        votes: output of `build_answer_votes`, built from `taxonomy`
        vocabulary: output of `build_clue_vocabulary`, built from `taxonomy`

    Returns:
        The labeled cards, in category then note order
    """
    labeled: list[CardSubject] = []
    for card in cards:
        source = card_source_subject(card.category, taxonomy)
        if source is None or card.category in exempt:
            continue
        label = label_card(card, source, votes, vocabulary)
        if label is not None:
            labeled.append(label)
    labeled.sort(key=lambda item: (item["category"], item["note_id"]))
    return labeled


def predicted_subject(
    card: CardText, votes: AnswerVotes, vocabulary: ClueVocabulary
) -> str | None:
    """The subject the rule would most likely give a card, however narrow its lead.

    Used only to estimate what a card's study priority would become once it earns
    subject credit, so that the cards a label helps most are read first. Subjects
    that are never shown are skipped, and neither the gap nor the wordplay check
    applies.

    Args:
        card: the card to judge
        votes: output of `build_answer_votes`
        vocabulary: output of `build_clue_vocabulary`

    Returns:
        The best-scoring subject that may be shown, or None when the clue model has
        fewer than two subjects to choose between
    """
    subjects = [s for s in EVIDENCE_TARGET_SUBJECTS if vocabulary.totals[s] > 0]
    if len(subjects) < 2:
        return None
    scores = card_subject_scores(
        Counter(clue_words(card.clue)), card.answer_key, votes, vocabulary, subjects
    )
    shown = [s for s in subjects if s not in CARD_SUBJECT_NEVER_SHOWN]
    return max(shown, key=lambda subject: scores[subject], default=None)


def apply_reader_labels(
    subjects: Mapping[int, str],
    cards: Iterable[CardText],
    exempt: Collection[str],
    reader_labels: Mapping[int, ReaderLabel],
) -> dict[int, str]:
    """Let a reader's verdict replace the label the card would otherwise show.

    A verdict names a content subject, in which case the card shows it, or says the
    card has no single subject or is a language item, in which case the card shows
    "Other" even if its category or the rule had picked a subject. A verdict is the
    most informed label a card can have (the reader saw this card's clue and answer,
    not just its category's name), so it applies wherever the card's category is not
    listed in NO_CARD_SUBJECTS, including a category the category rules or the
    name-only recheck have since moved out of `Other`.

    Args:
        subjects: note id -> the subject the rule gives the card
        cards: every Jeopardy card in the deck
        exempt: categories whose cards keep their category's subject
            (NO_CARD_SUBJECTS)
        reader_labels: note id -> the reader's verdict

    Returns:
        note id -> the subject the card shows instead of its category's
    """
    merged = dict(subjects)
    for card in cards:
        label = reader_labels.get(card.note_id)
        if label is None or card.category in exempt:
            continue
        if label.subject in EVIDENCE_TARGET_SUBJECTS:
            merged[card.note_id] = label.subject
        else:
            merged[card.note_id] = SUBJECT_OTHER
    return merged


def shown_secondary_subject(
    shown_subject: str,
    category_subject: str,
    category_secondary: str,
    card_secondary: str,
) -> str:
    """The second subject printed beside a card's theme on its back.

    A reader's second subject for the card wins. Otherwise the category's own second
    subject shows, but only while the card still shows its category's subject (a card
    that was given another subject is not what the category's second subject was
    chosen for) and both subjects are content subjects: wordplay categories keep
    theirs for scoring and the `subcat2:` tag but do not print it.

    Args:
        shown_subject: the subject the card shows
        category_subject: the subject its category has
        category_secondary: the second subject its category has, or ""
        card_secondary: the second subject a reader named for the card, or ""

    Returns:
        The subject to print after "also", or "" for none
    """
    if card_secondary:
        return card_secondary
    if (
        shown_subject == category_subject
        and shown_subject in EVIDENCE_TARGET_SUBJECTS
        and category_secondary in EVIDENCE_TARGET_SUBJECTS
        and category_secondary != shown_subject
    ):
        return category_secondary
    return ""


def card_secondary_subjects(
    subjects: Mapping[int, str], reader_labels: Mapping[int, ReaderLabel]
) -> dict[int, str]:
    """The second subject a reader named, for the cards that show the reader's subject.

    Args:
        subjects: note id -> the subject each card shows (`apply_reader_labels`)
        reader_labels: note id -> the reader's verdict

    Returns:
        note id -> the reader's second subject, only where it is a content subject
        different from the first
    """
    return {
        note_id: label.secondary
        for note_id, label in reader_labels.items()
        if subjects.get(note_id) == label.subject
        and label.secondary in EVIDENCE_TARGET_SUBJECTS
        and label.secondary != label.subject
    }
