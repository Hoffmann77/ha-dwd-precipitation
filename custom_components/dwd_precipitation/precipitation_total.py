"""Domain logic for the cumulative "Precipitation total" sensors.

A total adds up a RADOLAN accumulation product one release at a time: RW for an
hourly-updated total, sf_2350 for a daily one. Each release is a window that
starts where the previous one ended, so summing every release exactly once gives
the rain that fell over the whole period. The sensors are TOTAL_INCREASING, so
Home Assistant's long-term statistics and utility_meter turn them into daily,
monthly and yearly sums.

Everything is keyed on the release timestamp rather than on value changes: two
equally wet hours in a row are two releases and must both be counted, and a
release seen twice (a refresh, a restart) must be counted once.

Holds the persisted payload, the pure helpers, and RunningTotal, which keeps the
total and decides in which order things happen to it; the entity in sensor.py
hands it releases and shows the result.

"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.restore_state import ExtraStoredData

from .const import KEY_AMOUNT
from .release_grid import ReleaseGrid
from .radar.isotime import iso, parse_utc

if TYPE_CHECKING:
    from .coordinator import BaseProductUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass
class PrecipitationTotalExtraData(ExtraStoredData):
    """Persisted running total, the newest release counted in it, and the
    older releases still missing from it (to be fetched and added).

    """

    total: float | None
    last_release: datetime | None
    pending: list[datetime] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Serialize the total for restore_state.

        The total (mm), the newest release counted in it and the older releases
        still to be fetched and added (``pending``), with the timestamps as ISO
        strings. Home Assistant stores this with the entity's state and hands
        it back after a restart (see from_dict).

        """
        return {
            "total": self.total,
            "last_release": iso(self.last_release),
            "pending": [iso(release) for release in self.pending],
        }

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> "PrecipitationTotalExtraData":
        """Rebuild the total from a restored dict, forcing UTC-awareness.

        The counterpart of as_dict. A timestamp that cannot be read is dropped
        (or restores as None), and a total stored before ``pending`` existed
        restores with an empty list.

        """
        total = restored.get("total")

        return cls(
            total=float(total) if total is not None else None,
            last_release=parse_utc(restored.get("last_release")),
            pending=sorted(
                ts
                for raw in restored.get("pending") or ()
                if (ts := parse_utc(raw)) is not None
            ),
        )


def countable(value: Any) -> float | None:
    """Return a reading as mm to add to the total, or None if it is unusable.

    ``value`` is the amount a release reported for the location. None and NaN
    mark a cell without data (outside radar coverage, a radar outage); such a
    release adds nothing. Negative values cannot be rain, and adding one would
    make a TOTAL_INCREASING sensor look like it was reset.

    """
    if value is None:
        return None

    value = float(value)
    if math.isnan(value) or value < 0:
        return None

    return value


def counted_on_grid(grid: ReleaseGrid, last_counted: datetime) -> datetime:
    """Return the release on ``grid`` that a stored ``last_counted`` stands for.

    A release on the grid stands for itself. One from an older grid (RW's HH:50
    run, before 2026.11.0) maps to the new-grid release before the first window
    wholly after it, so ten minutes are left out once instead of fifty counted
    twice (ADR 0002). Applied once, when the total is restored, so the counting
    continues on the current grid.

    """
    if grid.at_or_before(last_counted) == last_counted:
        return last_counted

    return grid.at_or_before(grid.next_after(last_counted))


def missed_releases(
    grid: ReleaseGrid,
    last_counted: datetime,
    current: datetime,
    limit: int,
) -> tuple[list[datetime], tuple[datetime, datetime] | None]:
    """Return the uncounted releases still fetchable, and the stretch that is not.

    The releases after ``last_counted`` and before ``current`` were missed:
    Home Assistant was down, or the product failed. Only the ``limit`` newest
    are still on OpenData, so only they come back, oldest first, for the sensor
    to fetch and add. An older stretch comes back as its (first, last) release,
    for the caller to log; None when nothing is lost. Walked on the grid, so a
    DST day counts as one release.

    """
    first = grid.next_after(last_counted)
    oldest = grid.back(current, limit)
    lost = (first, grid.previous(oldest)) if first < oldest else None

    return grid.walk(max(first, oldest), current), lost


def split_fetchable(
    grid: ReleaseGrid,
    pending: list[datetime],
    current: datetime,
    limit: int,
) -> tuple[list[datetime], list[datetime]]:
    """Split pending releases into (still fetchable, given up), oldest first.

    ``pending`` are missed releases not yet added. Fetchable means among the
    ``limit`` releases before ``current``: the same window missed_releases
    draws from, and what DWD keeps on OpenData. Anything older can no longer be
    fetched, so the sensor drops it and logs it once. Counted on the grid, so a
    local-time product's DST days count as one release each.

    """
    oldest = grid.back(current, limit)
    releases = sorted(set(pending))

    return (
        [r for r in releases if r >= oldest],
        [r for r in releases if r < oldest],
    )


class RunningTotal:
    """The rain of every release since setup, each counted once.

    The first release seen only sets the starting point: its window predates
    the sensor, so the total starts at 0. After a gap (Home Assistant was down,
    or DWD failed for longer than a release) the missed releases go on the
    ``pending`` list, which is stored with the total, and are fetched in the
    background and added as they arrive. A release leaves the list only once it
    is added, so neither a restart nor a failed fetch loses it: what is left is
    tried again at startup and with every new release, until it is too old for
    OpenData to still serve.

    """

    def __init__(
        self,
        source: BaseProductUpdateCoordinator,
        max_backfill: int,
        *,
        label: Callable[[], str],
        changed: Callable[[], None],
    ) -> None:
        """Start without a total; restore() or the first release gives one.

        ``source`` is the product counted: its schedule, its fetch of a past
        release and its background tasks are used, never its current data.
        ``max_backfill`` is how many releases before the current one OpenData
        keeps, ``label`` names the sensor in the log, and ``changed`` is called
        after a background round that added something.

        """
        self._source = source
        self._max_backfill = max_backfill
        self._label = label
        self._changed = changed
        # A counted release always has a total: last_release is set only
        # together with total (restore() keeps that for a damaged payload too).
        self.total: float | None = None
        self.last_release: datetime | None = None
        self.pending: list[datetime] = []
        self._backfilling = False

    def restore(self, stored: PrecipitationTotalExtraData) -> None:
        """Adopt a stored total, on the product's current release grid.

        Takes the total, the newest release counted and the pending list. A
        total stored by an older version may sit off the grid (RW at :50); it
        is mapped onto it once (see counted_on_grid). Without a total nothing
        was counted, so counting starts over from the next release.

        """
        self.total = stored.total
        if stored.total is None or stored.last_release is None:
            return

        self.last_release = counted_on_grid(self._source.schedule.grid, stored.last_release)
        self.pending = list(stored.pending)

    def as_stored(self) -> PrecipitationTotalExtraData:
        """Return the total, and what is still missing from it, to persist."""
        return PrecipitationTotalExtraData(
            total=self.total,
            last_release=self.last_release,
            pending=list(self.pending),
        )

    def on_release(self, release: datetime, value: Any) -> None:
        """Count ``release``, whose amount is ``value``, if it is a new one.

        Keyed on the release time, so a release seen twice is counted once. The
        first one only fixes the starting point, since its window began before
        the sensor existed. Releases missed since the last one counted go on
        the pending list, and a backfill is started.

        """
        if self.last_release is not None and release <= self.last_release:
            return

        if self.last_release is None:
            self.total = self.total or 0.0
            self.last_release = release
            return

        missed, lost = missed_releases(
            self._source.schedule.grid, self.last_release, release, self._max_backfill
        )
        if lost:
            _LOGGER.info(
                "%s: the DWD releases from %s to %s were missed and are too old "
                "to fetch now, so the total leaves them out",
                self._label(),
                lost[0].isoformat(),
                lost[1].isoformat(),
            )

        self._add(value)
        self.last_release = release
        self.pending = sorted(set(self.pending) | set(missed))

        # A new release means DWD is serving again: retry what is missing.
        self.start_backfill()

    def _add(self, value: Any) -> bool:
        """Add one release's amount; return whether it was a usable one."""
        if (mm := countable(value)) is None:
            return False
        self.total = (self.total or 0.0) + mm
        return True

    def start_backfill(self) -> None:
        """Give up on releases too old to fetch, and fetch the rest.

        Pending releases OpenData no longer keeps are dropped and logged once.
        The rest are fetched in a background task, one round at a time; a round
        already running picks up what joined.

        """
        if self.last_release is None:
            return

        self.pending, gone = split_fetchable(
            self._source.schedule.grid, self.pending, self.last_release, self._max_backfill
        )
        if gone:
            _LOGGER.info(
                "%s: %s missed DWD release(s) from %s to %s could not be "
                "fetched while DWD still served them, so the total leaves "
                "them out",
                self._label(),
                len(gone),
                gone[0].isoformat(),
                gone[-1].isoformat(),
            )

        if not self.pending or self._backfilling:
            return

        self._backfilling = True
        self._source.async_run_in_background(
            self._async_backfill(), f"{self._label()} backfill"
        )

    async def _async_backfill(self) -> None:
        """Fetch the pending releases, oldest first, and add them to the total.

        Each is tried once per round, including any that join the list while
        the round runs. A release leaves the list only once it is fetched; a
        failure stays for the next round, which the next new release starts.
        The state is written once per round.

        """
        tried: set[datetime] = set()
        failed = 0
        added = False
        try:
            while todo := [r for r in self.pending if r not in tried]:
                release = todo[0]
                tried.add(release)
                try:
                    fetched = await self._source.async_fetch_release(release)
                    value = fetched.data.get(KEY_AMOUNT)
                except Exception as err:  # noqa: BLE001 - retried next round
                    _LOGGER.debug(
                        "%s: could not backfill %s: %s",
                        self._label(),
                        release.isoformat(),
                        err,
                    )
                    failed += 1
                    continue

                if release not in self.pending:
                    continue  # given up on while it was being fetched
                self.pending.remove(release)
                added = self._add(value) or added
        finally:
            self._backfilling = False
            # One state write per round, not one per release: a restart after
            # two days down backfills 47 releases.
            if added:
                self._changed()

        if failed:
            _LOGGER.debug(
                "%s: %s missed DWD release(s) could not be fetched yet; they "
                "are retried with the next release",
                self._label(),
                failed,
            )
