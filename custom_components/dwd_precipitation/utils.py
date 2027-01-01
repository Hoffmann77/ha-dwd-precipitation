"""Utils module."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import aiohttp

# Only DWD OpenData is a trusted origin. TLS server-certificate validation
# (enabled by default on Home Assistant's shared aiohttp session) authenticates
# the host; this allow-list plus the HTTPS requirement is a regression guard so
# a future refactor can never point a fetch at a plaintext or foreign host.
ALLOWED_HOSTS = frozenset({"opendata.dwd.de"})

# Upper bound on a single download. The largest legitimate payload is an RS/RV
# tar of 25 ODIM_H5 members (a few MB); this generous ceiling is a DoS backstop
# against a hijacked or MITM endpoint returning a huge or decompression-bomb
# body, not a tight per-product size.
DEFAULT_MAX_BYTES = 128 * 1024 * 1024

_READ_CHUNK = 64 * 1024

# Fail a stalled request, not a slow one. Without this, HA's shared session
# applies aiohttp's 300 s total: a hung fetch then occupies a whole 5-minute
# release interval. A total cap would be wrong the other way: a full RS/RV
# archive (up to ~17.5 MB when a range read falls back) over a weak uplink
# can legitimately take longer than any cap short enough to help. So bound
# the connect and the silence between reads, and nothing else.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=30)


class DownloadCache:
    """Download a URL once for every product of a config entry that asks.

    Some products read the same files on different release grids: RW's :00
    run is also one of RW's 10-minute runs, and sf_2350's file is one of SF's.
    Their coordinators fetch it within their fetch jitter of each other. A
    URL being downloaded is awaited rather than fetched again, and a finished
    download is kept for ``ttl`` seconds. Failures are not kept: the next ask
    downloads again.

    Each waiter awaits the download through a shield, so one caller being
    cancelled (an unloading entry) does not abort it for the others.

    """

    def __init__(
        self, ttl: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """Keep finished downloads for ``ttl`` seconds of ``clock``.

        Setup creates one cache per config entry and hands it to the products
        whose files overlap (RW and its 10-minute runs, SF and its daily
        total). ``clock`` defaults to a monotonic clock and can be replaced so
        tests can move time.

        """
        self._ttl = ttl
        self._clock = clock
        self._done: dict[str, tuple[float, AsyncResponse]] = {}
        self._pending: dict[str, asyncio.Task[AsyncResponse]] = {}

    async def async_get(
        self, url: str, fetch: Callable[[], Coroutine[Any, Any, AsyncResponse]]
    ) -> AsyncResponse:
        """Return ``url``'s response, downloading it with ``fetch`` only if needed.

        ``fetch`` is the download to run when nothing usable is held, usually a
        call of async_get. A download already running for the same URL is
        awaited instead of started again, and a finished one is reused until
        its time to live runs out. A failed download raises to every waiter and
        is not kept.

        """
        now = self._clock()
        self._done = {u: hit for u, hit in self._done.items() if hit[0] > now}
        if (hit := self._done.get(url)) is not None:
            return hit[1]
        task = self._pending.get(url)
        if task is None:
            task = asyncio.get_running_loop().create_task(fetch())
            self._pending[url] = task
            task.add_done_callback(partial(self._finished, url))
        return await asyncio.shield(task)

    def _finished(self, url: str, task: asyncio.Task[AsyncResponse]) -> None:
        """Keep a successful download; forget a failed or cancelled one.

        Runs when the download task ends, whoever is still waiting for it. Only
        a successful response is kept, with its expiry time, so the next ask
        after a failure downloads again.

        """
        self._pending.pop(url, None)
        if not task.cancelled() and task.exception() is None:
            self._done[url] = (self._clock() + self._ttl, task.result())


class FailureLatch:
    """Whether a run of failures is going on, so it is reported once.

    ``fail()`` is True only for the first failure of a run and ``ok()`` only
    for the first success after one: log on those, and the failures in
    between stay quiet.

    """

    def __init__(self) -> None:
        """Start with nothing failing.

        The first failure recorded after this starts a run of failures, which
        the caller then reports once.

        """
        self.failing = False

    def fail(self) -> bool:
        """Record a failure; return whether it starts a run.

        Callers log only when this is True, so a long outage gives one message
        instead of one per attempt. Every further failure returns False until a
        success (ok) ends the run.

        """
        first = not self.failing
        self.failing = True
        return first

    def ok(self) -> bool:
        """Record a success; return whether it ends a run.

        True only for the first success after one or more failures, so callers
        can log the recovery once; False when nothing was failing.

        """
        ended = self.failing
        self.failing = False
        return ended


@dataclass
class AsyncResponse:
    """Minimal HTTP response wrapper returned by async_get."""

    content: bytes
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)


def is_outage(err: Exception) -> bool:
    """Return whether a failed fetch means DWD is not serving, not just one file.

    True for a connection error, a timeout and every HTTP error but 404 and
    410: the next file would most likely fail too. False when only this file is
    the problem: DWD does not have it, or it arrived and could not be read.

    """
    if isinstance(err, aiohttp.ClientResponseError):
        return err.status not in (404, 410)
    return isinstance(err, (aiohttp.ClientError, TimeoutError))


def _validate_url(url: str) -> None:
    """Reject any URL that is not HTTPS on a trusted DWD host.

    Raises ValueError otherwise. A guard against a future change pointing a
    fetch at a plaintext or foreign host: only https://opendata.dwd.de passes,
    and TLS certificate checks then authenticate the server.

    """
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError(f"Refusing non-HTTPS DWD URL: {url!r}")
    if parts.hostname not in ALLOWED_HOSTS:
        raise ValueError(
            f"Refusing DWD URL with untrusted host {parts.hostname!r}: {url!r}"
        )


async def _read_capped(response: aiohttp.ClientResponse, max_bytes: int) -> bytes:
    """Read the body, refusing to buffer more than ``max_bytes``.

    Checks the declared Content-Length first (cheap early rejection), then caps
    the streamed read as well, since the header may be absent or untruthful.
    Raises ValueError when the cap is exceeded, so a huge or endless body
    cannot fill the memory of a small Home Assistant host.

    """
    declared = response.content_length
    if declared is not None and declared > max_bytes:
        raise ValueError(
            f"DWD response too large: Content-Length {declared} exceeds "
            f"{max_bytes}-byte cap"
        )

    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(_READ_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"DWD response exceeded {max_bytes}-byte cap")
        chunks.append(chunk)

    return b"".join(chunks)


async def async_get(
    url: str,
    session: aiohttp.ClientSession,
    attempts: int = 2,
    max_bytes: int = DEFAULT_MAX_BYTES,
    headers: Mapping[str, str] | None = None,
    partial_max_bytes: int | None = None,
) -> AsyncResponse:
    """Download a DWD file with the integration's safety checks.

    Every product fetch goes through here. It allows HTTPS to DWD OpenData
    only, refuses redirects, caps the size of the body and gives up on a
    stalled request. A connection error is retried (once by default); an HTTP
    error status (a 404 for a file DWD has not published yet, say) raises at
    once as aiohttp.ClientResponseError, so the coordinator's retry ramp takes
    over. ``headers`` are sent as they are (a Range request, say), and a 206
    answer can be held to its own, smaller cap (``partial_max_bytes``).

    """
    _validate_url(url)
    for attempt in range(attempts):
        try:
            async with session.get(
                url, allow_redirects=False, headers=headers, timeout=REQUEST_TIMEOUT
            ) as response:
                response.raise_for_status()
                if 300 <= response.status < 400:
                    raise ValueError(
                        f"DWD returned an unexpected redirect "
                        f"(HTTP {response.status}) for {url!r}"
                    )
                cap = (
                    partial_max_bytes
                    if response.status == 206 and partial_max_bytes is not None
                    else max_bytes
                )
                return AsyncResponse(
                    content=await _read_capped(response, cap),
                    status=response.status,
                    headers=response.headers,
                )
        except aiohttp.ClientResponseError:
            raise
        except aiohttp.ClientConnectionError as err:
            if attempt < attempts - 1:
                await asyncio.sleep((attempt + 1) * 0.1)
                continue
            raise err
    raise ValueError(f"attempts must be at least 1, not {attempts}")
