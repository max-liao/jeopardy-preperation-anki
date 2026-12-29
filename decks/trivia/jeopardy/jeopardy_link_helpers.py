"""Pure logic for finding and marking dead media links (no network, no database).

A clue that came with a picture, clip or recording carries it twice: as an
`<a href="URL">word</a>` anchor inside the clue, and as the bare URL in the Links
field. A dead link is taken out of both and marked for replacement:

  clue   the anchor is dropped and its words are kept, so the clue reads the same
  Links  the URL becomes `[needs replacement: file-name]`, shown on the card back
  tags   the note gains `link:needs-replacement`, so the notes can be searched
"""

import re
from collections.abc import Collection, Mapping
from urllib.parse import urlparse

from decks.trivia.jeopardy.jeopardy_consts import (
    LINK_DEAD_HTTP_STATUSES,
    LINK_MARKER_TEMPLATE,
    LINK_MEDIA_HOST,
    LINK_PAGE_CONTENT_TYPE,
    LINK_STATUS_OK,
    LINK_VERDICT_ALIVE,
    LINK_VERDICT_DEAD,
    LINK_VERDICT_UNKNOWN,
)
from decks.trivia.jeopardy.jeopardy_types import LinkRecord

# A URL ends at whitespace, a tag, a quote or a comma: seven Final Jeopardy notes
# list their two links as "URL1, URL2".
_URL_RE = re.compile(r"https?://[^\s<>\"',]+")
_ANCHOR_RE = re.compile(
    r"<a\b[^>]*\bhref=\"([^\"]*)\"[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL
)


def find_urls(links: str) -> list[str]:
    """Every http(s) URL in a Links field, in order."""
    return _URL_RE.findall(links)


def find_anchor_urls(question: str) -> list[str]:
    """The http(s) target of every `<a href>` anchor in a clue, in order."""
    return [
        match.group(1)
        for match in _ANCHOR_RE.finditer(question)
        if _URL_RE.fullmatch(match.group(1))
    ]


def is_media_url(url: str) -> bool:
    """Whether the URL points at J-Archive (the host whose files have gone missing)."""
    host = urlparse(url).hostname or ""
    return host == LINK_MEDIA_HOST or host.endswith("." + LINK_MEDIA_HOST)


def classify_response(status: int, content_type: str) -> str:
    """Turn an HTTP answer into a verdict.

    Only a 404/410 is "dead" and only a 200 that is not a web page is "alive":
    anything else (a timeout, a server error, a 200 page standing in for the
    missing file) proves nothing, so the URL is asked again in a later batch.
    """
    if status in LINK_DEAD_HTTP_STATUSES:
        return LINK_VERDICT_DEAD
    if status == LINK_STATUS_OK and not content_type.lower().startswith(
        LINK_PAGE_CONTENT_TYPE
    ):
        return LINK_VERDICT_ALIVE
    return LINK_VERDICT_UNKNOWN


def select_batch(
    newest_air_date: Mapping[str, str],
    known: Mapping[str, LinkRecord],
    size: int,
) -> list[str]:
    """The next URLs to ask the site about.

    URLs with no settled verdict, never-tried ones first. Within those, J-Archive
    links come before other sites' and newer clues before older: from 2009 on about
    nine links in ten are dead, so a batch of recent links finds the most to fix.

    Args:
        newest_air_date: URL -> air date (YYYY-MM-DD) of the newest clue using it
        known: what earlier batches learned, by URL
        size: how many URLs to return at most
    """
    pending = [
        url
        for url in newest_air_date
        if url not in known or known[url]["verdict"] == LINK_VERDICT_UNKNOWN
    ]
    pending.sort(key=lambda url: newest_air_date[url], reverse=True)
    pending.sort(
        key=lambda url: (
            known[url]["attempts"] if url in known else 0,
            not is_media_url(url),
        )
    )
    return pending[:size]


def dead_urls(known: Mapping[str, LinkRecord]) -> frozenset[str]:
    """Every URL a batch has confirmed dead."""
    return frozenset(
        url for url, record in known.items() if record["verdict"] == LINK_VERDICT_DEAD
    )


def mark_dead_links(
    question: str, links: str, dead: Collection[str]
) -> tuple[str, str]:
    """Take dead links out of a clue and its Links field.

    Args:
        question: the clue (Question field), with `<a href>` anchors
        links: the Links field
        dead: URLs confirmed dead

    Returns:
        (clue, links) with each dead anchor reduced to its words and each dead URL
        replaced by a "needs replacement" marker. Unchanged when nothing is dead, and
        unchanged again on a second pass (markers are not URLs).
    """

    def unlink(match: re.Match[str]) -> str:
        return match.group(2) if match.group(1) in dead else match.group(0)

    def mark(match: re.Match[str]) -> str:
        url = match.group(0)
        if url not in dead:
            return url
        return LINK_MARKER_TEMPLATE.format(name=url.rsplit("/", 1)[-1])

    return _ANCHOR_RE.sub(unlink, question), _URL_RE.sub(mark, links)


def add_tag(tags: str, tag: str) -> str:
    """Anki's space-padded tag string with `tag` added once."""
    present = tags.split()
    if tag in present:
        return tags
    return " " + " ".join([*present, tag]) + " "
