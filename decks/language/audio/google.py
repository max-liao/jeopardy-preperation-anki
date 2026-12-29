"""Google Translate speech, the voice the existing AwesomeTTS clips use.

Google's robots.txt disallows this path; the risk is recorded in
LANGUAGE_DECKS.md, section 6.
"""

import http.client
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from decks.language.audio.audio_consts import (
    AUDIO_CONTENT_TYPE,
    BACKOFF_SECONDS,
    MIN_CHUNK_BYTES,
    REQUEST_ATTEMPTS,
    REQUEST_PAUSE_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    RETRY_STATUSES,
    TTS_USER_AGENT,
)
from decks.language.audio.audio_helpers import (
    google_filename,
    request_url,
    split_chunks,
)
from decks.language.audio.audio_types import (
    AudioRejectedError,
    AudioUnavailableError,
    Fetch,
    HttpReply,
)

logger = logging.getLogger(__name__)


def http_fetch(url: str) -> HttpReply:
    request = urllib.request.Request(url, headers={"User-Agent": TTS_USER_AGENT})
    try:
        with urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT_SECONDS
        ) as response:
            body: bytes = response.read()
            status: int = response.status
            return HttpReply(status, response.headers.get_content_type(), body)
    except urllib.error.HTTPError as error:
        return HttpReply(error.code, "", b"")
    except (OSError, http.client.HTTPException) as error:
        raise AudioUnavailableError(f"Google did not answer: {error}") from error


class GoogleAudioEngine:
    def __init__(
        self,
        fetch: Fetch = http_fetch,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._fetch = fetch
        self._sleep = sleep
        self._requested = False

    def filename(self, text: str, voice: str) -> str:
        return google_filename(text, voice)

    def synthesize(self, text: str, voice: str) -> bytes:
        chunks = split_chunks(text)
        if not chunks:
            raise AudioRejectedError("there is no text to speak")
        # The chunk MP3s are joined byte for byte, as AwesomeTTS does.
        return b"".join(
            self._chunk(request_url(chunk, voice, index, len(chunks)))
            for index, chunk in enumerate(chunks)
        )

    def _chunk(self, url: str) -> bytes:
        if self._requested:
            self._sleep(REQUEST_PAUSE_SECONDS)
        self._requested = True
        reply = self._fetch(url)
        for retry in range(REQUEST_ATTEMPTS - 1):
            if reply.status not in RETRY_STATUSES:
                break
            wait = BACKOFF_SECONDS * 2**retry
            logger.warning("Google answered %s; waiting %g s", reply.status, wait)
            self._sleep(wait)
            reply = self._fetch(url)
        if reply.status in RETRY_STATUSES:
            raise AudioUnavailableError(
                f"Google answered {reply.status} {REQUEST_ATTEMPTS} times"
            )
        if reply.status == 403:
            raise AudioUnavailableError("Google refused the request (403)")
        if reply.status != 200 or reply.content_type != AUDIO_CONTENT_TYPE:
            raise AudioRejectedError(
                f"reply {reply.status} {reply.content_type!r} is not audio"
            )
        if len(reply.body) < MIN_CHUNK_BYTES:
            raise AudioRejectedError(f"audio of only {len(reply.body)} bytes")
        return reply.body
