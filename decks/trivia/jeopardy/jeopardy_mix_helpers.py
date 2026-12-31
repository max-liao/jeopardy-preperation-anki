"""Pure logic behind `new_card_order.py`: what is likely to be asked, and the mix.

No year, cut-off or count is written down here. The fade, the study pace, the weak
and strong topics and the block sizes are all worked out from the clues and the
review log on every run.
"""

import functools
import heapq
import itertools
import math
import re
from collections import Counter, defaultdict, deque
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from enum import StrEnum
from typing import Final, NamedTuple

DAYS_PER_YEAR: Final[float] = 365.25
MS_PER_YEAR: Final[float] = DAYS_PER_YEAR * 24 * 60 * 60 * 1000
MONTHS_PER_YEAR: Final[int] = 12


class Strength(StrEnum):
    """How well the user knows a topic, compared with the others."""

    WEAK = "weak"
    MIDDLING = "middling"
    STRONG = "strong"


STRENGTHS: Final[tuple[Strength, ...]] = tuple(Strength)
# Single answers after a category start with the other strengths, so that two weak
# stretches rarely meet.
TURNS_AFTER: Final[dict[Strength, tuple[Strength, ...]]] = {
    Strength.WEAK: (Strength.STRONG, Strength.MIDDLING, Strength.WEAK),
    Strength.STRONG: (Strength.WEAK, Strength.MIDDLING, Strength.STRONG),
}

BIBLE_TOPIC: Final[str] = "Bible"
# Never drilled as whole categories (the user, 2026-12-30); single answers still appear.
TOPICS_WITHOUT_CATEGORIES: Final[frozenset[str]] = frozenset({BIBLE_TOPIC})
TOPIC_PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    topic: re.compile(pattern)
    for topic, pattern in {
        "Shakespeare": r"SHAKESPEAR|\bTHE BARD\b|HAMLET|MACBETH",
        "US presidents": r"PRESIDENT",
        "Royalty": r"ROYAL|\bKINGS?\b|QUEENS?\b|MONARCH|EMPEROR",
        BIBLE_TOPIC: r"BIBL|TESTAMENT|SCRIPTURE",
        "Mythology": r"MYTH",
        "Opera": r"\bOPERA",
        "Classical music": r"CLASSICAL|COMPOSER|SYMPHON",
        "Theater": r"BROADWAY|THEAT(ER|RE)|MUSICALS?\b|PLAYWRIGHT",
        "Novels & authors": r"NOVEL|AUTHOR|LITERAT|BOOKS?\b|FICTION|WRITER",
        "Poetry": r"POET|POEM|VERSE",
        "Children's books": r"CHILDREN'S (LIT|BOOK)|KID(S'?|DIE) LIT|FAIRY TALE",
        "Movies": r"MOVIE|FILM|CINEMA|OSCAR|ACTOR|ACTRESS|DIRECTOR",
        "TV": r"\bTV\b|TELEVISION|SITCOM",
        "Pop songs & bands": r"SONG|\bROCK\b|\bPOP\b|BAND|HIP.HOP|COUNTRY MUSIC|ALBUM",
        "Artists": r"\bART\b|ARTIST|PAINT|SCULPT|MUSEUM",
        "World capitals": r"CAPITAL",
        "Rivers & seas": r"RIVER|LAKE|\bSEAS?\b|BODIES OF WATER|OCEAN",
        "US states & cities": r"\bSTATES?\b|U\.?S\.? CITIES|AMERICAN CITIES",
        "World geography": r"GEOGRAPH|COUNTR(Y|IES)|ISLAND|WORLD CITIES|MOUNTAIN",
        "US history": r"AMERICAN HISTORY|U\.?S\.? HISTORY",
        "World history": r"WORLD HISTORY|HISTORIC|ANCIENT|CENTUR",
        "Wars & military": r"\bWARS?\b|MILITARY|BATTLE",
        "Medicine & body": r"MEDIC|ANATOMY|\bBODY\b|HEALTH",
        "Animals": r"ANIMAL|BIRD|MAMMAL|FISH|\bDOGS?\b",
        "Food & drink": r"FOOD|DRINK|COOK|CUISINE|\bWINE",
        "Sports": r"SPORT|BASEBALL|FOOTBALL|BASKETBALL|OLYMPI|GOLF|TENNIS",
        "Before & After, rhymes": r"BEFORE (&|AND) AFTER|RHYM|ANAGRAM|CROSSWORD",
    }.items()
}
_BIBLE_CLUE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(bible|biblical|(old|new) testament|genesis \d|exodus \d|leviticus"
    r"|deuteronomy|epistles?|psalms?|apostles?|gospel (of|according)"
    r"|book of (genesis|exodus|job|ruth|judges|daniel|jonah|revelation|acts|numbers"
    r"|esther|proverbs|isaiah|joshua|kings))\b",
    re.I,
)


class Asked(NamedTuple):
    """One clue of the dataset: when its answer was asked, and whether about the Bible."""

    day: int
    answer: str
    bible: bool


class MixCard(NamedTuple):
    """What the mix needs to know about one new card."""

    card_id: int
    answer: str  # normalized
    keys: frozenset[str]  # every comparable spelling of the answer
    group: tuple[str, str, str]  # air date, round, category
    topic: str
    bible: bool
    broken: bool
    due: int


class TopicRecord(NamedTuple):
    """First answers in one topic: how many were known, out of how many."""

    knew: int
    seen: int


class MixPlan(NamedTuple):
    """The cards placed by the mix, each with the strength of the slot it fills."""

    cards: list[tuple[int, Strength]]
    categories: Counter[str]  # whole categories shown, by topic


def air_day(air_date: str) -> int:
    """Day number of a YYYY-MM-DD date."""
    return date.fromisoformat(air_date).toordinal()


def is_bible(category: str, clue: str) -> bool:
    """True when the clue is about the Bible."""
    return bool(
        TOPIC_PATTERNS[BIBLE_TOPIC].search(category.upper())
        or _BIBLE_CLUE_RE.search(clue)
    )


def faded_counts(
    asked: Iterable[Asked], half_life_years: float, today: int
) -> dict[str, float]:
    """Times each answer was asked; a clue `half_life_years` old counts half."""
    counts: dict[str, float] = defaultdict(float)
    for clue in asked:
        years = (today - clue.day) / DAYS_PER_YEAR
        counts[clue.answer] += 2 ** (-years / half_life_years)
    return dict(counts)


def later_clues_found(
    by_year: Sequence[Sequence[Asked]],
    half_life_years: float,
    pace: int,
    skip: Collection[str],
) -> int:
    """Clues covered when each year is predicted from the years before it.

    For every year, the `pace` answers with the highest faded count so far are
    "studied"; the result adds up how often they were the response in that year.
    """
    counts: dict[str, float] = defaultdict(float)
    start = by_year[0][0].day
    found = 0
    for year in by_year:
        if counts:
            # Comparing with the last studied answer avoids ranking every answer.
            last_studied = heapq.nlargest(pace, counts.values())[-1]
            found += sum(counts.get(c.answer, 0.0) >= last_studied for c in year)
        for clue in year:
            if clue.answer not in skip:
                # Growing weights rank the same as fading ones, without rescaling.
                years = (clue.day - start) / DAYS_PER_YEAR
                counts[clue.answer] += 2 ** (years / half_life_years)
    return found


def split_years(asked: Iterable[Asked]) -> list[list[Asked]]:
    """Clues in year-long slices counted back from the newest clue, oldest first."""
    clues = sorted(asked, key=lambda clue: clue.day)
    if not clues:
        raise ValueError("The dataset holds no usable clues")
    newest = clues[-1].day
    return [
        list(same)
        for _, same in itertools.groupby(
            clues, key=lambda clue: int((newest - clue.day) / DAYS_PER_YEAR)
        )
    ]


def best_half_life(
    asked: Sequence[Asked], pace: int, skip: Collection[str]
) -> tuple[int, dict[int, int]]:
    """The fade, in whole years, that would have predicted the past best.

    Doubles from one year while that helps, then closes in by halving the step.

    Returns:
        The best half-life and the later clues each tried half-life found
    """
    by_year = split_years(asked)
    longest = len(by_year)
    found: dict[int, int] = {}

    def score(years: int) -> int:
        if years not in found:
            found[years] = later_clues_found(by_year, years, pace, skip)
        return found[years]

    best = 1
    while best * 2 <= longest and score(best * 2) > score(best):
        best *= 2
    step = best // 2
    while step:
        for years in (best - step, best + step):
            if years <= longest and score(years) > score(best):
                best = years
                break
        step //= 2
    return best, dict(sorted(found.items()))


def known_rates(records: Mapping[str, TopicRecord]) -> dict[str, float]:
    """Share of first answers known per topic, pulled toward the overall share.

    How hard a topic is pulled depends on its number of answers and on how much
    topics really differ, estimated from their spread beyond chance.
    """
    seen = sum(r.seen for r in records.values())
    if not seen:
        raise ValueError("No reviewed cards; weak and strong topics are unknown")
    overall = sum(r.knew for r in records.values()) / seen
    chance = overall * (1 - overall)
    spread = sum(
        r.seen * (r.knew / r.seen - overall) ** 2 for r in records.values() if r.seen
    )
    topics = sum(r.seen > 0 for r in records.values())
    scale = seen - sum(r.seen**2 for r in records.values()) / seen
    real = (spread - (topics - 1) * chance) / scale if scale else 0.0
    if real <= 0:
        raise ValueError("Topics differ no more than chance; none is weak or strong")
    pull = max(chance / real - 1, 0.0)
    return {
        topic: (r.knew + pull * overall) / (r.seen + pull)
        for topic, r in records.items()
    }


@functools.cache
def topic_labels(category: str, subject: str) -> tuple[str, ...]:
    """Every topic a card belongs to: its subject and the topics its category names."""
    name = category.upper()
    return (subject, *(t for t, rx in TOPIC_PATTERNS.items() if rx.search(name)))


def main_topic(labels: Sequence[str], rates: Mapping[str, float]) -> str:
    """The topic that decides a card's strength: Bible if named, else the weakest."""
    if BIBLE_TOPIC in labels:
        return BIBLE_TOPIC
    return min(labels, key=lambda label: (rates.get(label, math.inf), label))


def split_strengths(
    rates: Mapping[str, float], volume: Mapping[str, float]
) -> dict[str, Strength]:
    """Weak, middling and strong topics: three equal shares of what gets asked.

    A topic goes where the middle of its share falls.
    """
    ranked = sorted(volume, key=lambda t: (rates.get(t, math.inf), t))
    total = sum(volume.values())
    if not total:
        raise ValueError("No topic has been asked about; nothing to split")
    strengths: dict[str, Strength] = {}
    passed = 0.0
    for topic in ranked:
        middle = (passed + volume[topic] / 2) / total
        strengths[topic] = STRENGTHS[int(middle * len(STRENGTHS))]
        passed += volume[topic]
    return strengths


class _Category(NamedTuple):
    likely: float
    topic: str
    cards: tuple[MixCard, ...]


def whole_categories(
    cards: Iterable[MixCard],
    full_size: int,
    likely: Mapping[str, float],
    known: Collection[str],
) -> dict[str, deque[_Category]]:
    """One-game categories to study whole, by topic, most likely answers first.

    A category counts as whole when more than half of a full one is still new and
    playable, and none of its answers has been studied.
    """
    groups: dict[tuple[str, str, str], list[MixCard]] = defaultdict(list)
    for card in cards:
        if not card.broken:
            groups[card.group].append(card)
    by_topic: dict[str, list[_Category]] = defaultdict(list)
    for same in groups.values():
        if len(same) * 2 <= full_size:
            continue
        if any(not card.keys.isdisjoint(known) for card in same):
            continue
        topic = Counter(card.topic for card in same).most_common(1)[0][0]
        if topic in TOPICS_WITHOUT_CATEGORIES:
            continue
        if sum(card.bible for card in same) * 2 > len(same):
            continue
        value = sum(likely.get(a, 0.0) for a in {card.answer for card in same})
        ordered = tuple(sorted(same, key=lambda card: (card.due, card.card_id)))
        by_topic[topic].append(_Category(value / len(same), topic, ordered))
    return {
        topic: deque(sorted(found, key=lambda c: (-c.likely, c.cards[0].group)))
        for topic, found in by_topic.items()
    }


def mix_cards(
    singles: Sequence[MixCard],
    categories: Mapping[str, deque[_Category]],
    strengths: Mapping[str, Strength],
    known: Collection[str],
) -> MixPlan:
    """One weak category, single answers, one strong category, single answers, repeat.

    Each run of single answers is as long as the category before it, and takes turns
    between strong, middling and weak topics. Weak topics take turns too. An answer is
    never shown twice, except inside one category.

    Args:
        singles: The best card of every answer, most likely answers first
        categories: From `whole_categories`; consumed
        strengths: Strength of every topic
        known: Keys of the answers already studied
    """
    used = set(known)
    placed: list[tuple[int, Strength]] = []
    shown: Counter[str] = Counter()
    queues: dict[Strength, deque[MixCard]] = {s: deque() for s in STRENGTHS}
    for card in singles:
        queues[strengths[card.topic]].append(card)
    turns: dict[Strength, deque[str]] = {
        s: deque(sorted(t for t in categories if strengths[t] == s))
        for s in (Strength.WEAK, Strength.STRONG)
    }

    def fits(category: _Category) -> bool:
        return all(card.keys.isdisjoint(used) for card in category.cards)

    def head(topic: str) -> _Category | None:
        waiting = categories[topic]
        while waiting and not fits(waiting[0]):
            waiting.popleft()
        return waiting[0] if waiting else None

    def next_category(strength: Strength) -> _Category | None:
        topics = turns[strength]
        heads = {topic: found for topic in topics if (found := head(topic))}
        turns[strength] = topics = deque(t for t in topics if t in heads)
        if not topics:
            return None
        if strength == Strength.WEAK:
            topic = topics[0]
            topics.rotate(-1)
        else:
            topic = max(topics, key=lambda t: heads[t].likely)
        return categories[topic].popleft()

    def next_single(strength: Strength) -> MixCard | None:
        waiting = queues[strength]
        while waiting:
            card = waiting.popleft()
            if card.keys.isdisjoint(used):
                return card
        return None

    slots: tuple[Strength, ...] = (Strength.WEAK, Strength.STRONG)
    while True:
        progressed = False
        for slot in slots:
            category = next_category(slot)
            if category is None:
                continue
            progressed = True
            shown[category.topic] += 1
            for card in category.cards:
                placed.append((card.card_id, slot))
                used |= card.keys
            for turn in itertools.islice(
                itertools.cycle(TURNS_AFTER[slot]), len(category.cards)
            ):
                single = next_single(turn)
                if single:
                    placed.append((single.card_id, turn))
                    used |= single.keys
        if not progressed:
            break
    # Categories have run out: the remaining answers simply take turns.
    active = [s for s in TURNS_AFTER[Strength.WEAK] if queues[s]]
    while active:
        for turn in list(active):
            single = next_single(turn)
            if single is None:
                active.remove(turn)
            else:
                placed.append((single.card_id, turn))
                used |= single.keys
    return MixPlan(placed, shown)


def longest_run(strengths: Iterable[Strength], wanted: Strength) -> int:
    """Longest stretch of consecutive cards of one strength."""
    return max(
        (
            sum(1 for _ in same)
            for strength, same in itertools.groupby(strengths)
            if strength == wanted
        ),
        default=0,
    )


def cards_per_year(first_answers: Sequence[int]) -> int:
    """New cards started in the year up to the newest one: the user's own pace.

    Args:
        first_answers: When each studied card was first answered, in milliseconds
    """
    if not first_answers:
        raise ValueError("No card has been studied yet; the study pace is unknown")
    newest = max(first_answers)
    return sum(newest - moment < MS_PER_YEAR for moment in first_answers)
