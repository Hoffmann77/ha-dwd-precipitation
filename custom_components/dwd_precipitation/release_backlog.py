"""The releases a feature still needs, fetched in the background.

The running total, the dry streak and the hourly history all have to catch up
on releases missed while Home Assistant was down or DWD failed. Each says which
releases it needs and what to do with a fetched one; how they are fetched is
the same for all and lives here:

- One round at a time, one release after the other, newest first. A release
  leaves the list only once it was fetched, so a failure loses nothing.
- A release DWD does not have (a 404), or whose file cannot be read, is
  skipped: it says nothing about the others, and stopping there would keep
  every older one from ever being fetched. Anything else means DWD is not
  serving right now, and ends the round, so an outage costs one request.
- A skipped release is asked for again once a newer release is due, not with
  every round. The newest one due is the exception: it is most likely only late.
- OpenData keeps a fixed number of releases; older ones are given up on.

"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from .release_grid import ReleaseGrid
from .utils import is_outage

if TYPE_CHECKING:
    from .coordinator import BaseProductUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


def split_fetchable(
    grid: ReleaseGrid,
    releases: Iterable[datetime],
    latest: datetime,
    limit: int,
) -> tuple[list[datetime], list[datetime]]:
    """Split missed releases into (still fetchable, given up), oldest first.

    Fetchable means ``latest`` or among the ``limit`` releases before it, which
    is what DWD keeps on OpenData. Counted on the grid, so a local-time
    product's DST days count as one release each.

    """
    oldest = grid.back(latest, limit)
    ordered = sorted(set(releases))

    return [r for r in ordered if r >= oldest], [r for r in ordered if r < oldest]


@dataclass(frozen=True)
class Round:
    """What a round did: how many releases it got, and its first failure."""

    fetched: int
    failure: tuple[datetime, Exception] | None


class ReleaseBacklog[T]:
    """Releases of one product still to fetch, and the rounds that fetch them."""

    def __init__(
        self,
        source: BaseProductUpdateCoordinator,
        kept: int,
        *,
        fetch: Callable[[datetime], Awaitable[T]],
        take: Callable[[datetime, T], None],
        finished: Callable[[Round], None],
        name: Callable[[], str],
    ) -> None:
        """Start empty; nothing is fetched before start().

        ``source`` is the product: its release grid and its background tasks
        are used. ``kept`` is how many releases before the latest OpenData
        keeps. ``fetch`` gets one release and must raise if it cannot,
        ``take`` is handed each one fetched, and ``finished`` is called once
        per round, also one cut short by the entry unloading. ``name`` says
        what this is in the log and the task list.

        """
        self._source = source
        self._kept = kept
        self._fetch = fetch
        self._take = take
        self._finished = finished
        self._name = name
        # What is still needed, oldest first; owners store and restore it.
        self.releases: list[datetime] = []
        # The latest release known when a skipped release was asked for.
        self._skipped: dict[datetime, datetime] = {}
        self._latest: datetime | None = None
        self._running = False
        self.task: asyncio.Task[None] | None = None

    def add(self, releases: Iterable[datetime]) -> None:
        """Need these releases as well; a running round picks them up."""
        self.releases = sorted({*self.releases, *releases})

    def discard(self, release: datetime) -> None:
        """Need ``release`` no longer (it arrived some other way)."""
        if release in self.releases:
            self.releases.remove(release)

    def start(self, latest: datetime) -> list[datetime]:
        """Fetch what is needed up to ``latest``; return the releases given up.

        ``latest`` is the newest release DWD should have published. Releases
        OpenData no longer keeps are dropped and returned, for the owner to
        log; later ones wait for a later start. Starts a background task unless
        a round is running, which then goes on with the new list, or nothing is
        worth asking for.

        """
        self.releases, gone = split_fetchable(
            self._source.schedule.grid, self.releases, latest, self._kept
        )
        self._skipped = {r: at for r, at in self._skipped.items() if r in self.releases}
        self._latest = latest

        if not self._running and self._next(set()) is not None:
            self._running = True
            self.task = self._source.async_run_in_background(
                self._async_round(), self._name()
            )
        return gone

    def _next(self, tried: set[datetime]) -> datetime | None:
        """Return the newest release worth asking for now, or None.

        Not one this round has ``tried``, one newer than the latest, or one
        that was skipped and for which nothing has changed since.

        """
        latest = self._latest
        return next(
            (
                r
                for r in reversed(self.releases)
                if latest is not None
                and r <= latest
                and r not in tried
                and (r == latest or self._skipped.get(r) != latest)
            ),
            None,
        )

    async def _async_round(self) -> None:
        """Fetch each release once, newest first, until done or DWD is out."""
        tried: set[datetime] = set()
        fetched = 0
        failure: tuple[datetime, Exception] | None = None
        try:
            while (release := self._next(tried)) is not None:
                tried.add(release)
                try:
                    result = await self._fetch(release)
                except Exception as err:  # noqa: BLE001 - it stays on the list
                    _LOGGER.debug(
                        "%s: could not fetch %s: %s",
                        self._name(),
                        release.isoformat(),
                        err or type(err).__name__,
                    )
                    failure = failure or (release, err)
                    if is_outage(err):
                        break
                    if self._latest is not None:
                        self._skipped[release] = self._latest
                    continue

                if release not in self.releases:
                    continue  # given up on, or got elsewhere, in the meantime
                self.releases.remove(release)
                self._take(release, result)
                fetched += 1
        finally:
            self._running = False
            self._finished(Round(fetched, failure))
