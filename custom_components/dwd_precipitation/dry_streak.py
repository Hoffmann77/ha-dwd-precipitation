"""Domain logic for the "Timespan without precipitation" dry-streak sensor.

Holds the persisted-anchor payload, the pure helpers that decide where the
dry-streak anchor should sit, and DryStreak, which keeps the anchor and decides
in which order things happen to it. The sensor hands it readings and shows the
result, so the streak logic can be read and tested without one.

"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.helpers.restore_state import ExtraStoredData
from homeassistant.util import dt as dt_util

from .const import KEY_AMOUNT, RW_KEPT
from .precipitation_total import split_fetchable
from .release_grid import ReleaseGrid
from .radar.isotime import iso, parse_utc

if TYPE_CHECKING:
    from .coordinator import BaseProductUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Every dry-streak source reports a rolling hour: a reading covers the hour
# before its timestamp.
SOURCE_WINDOW = timedelta(hours=1)


class Reading(NamedTuple):
    """A RADOLAN analysis at the location: its amount (mm) and its window."""

    value: float | None
    start: datetime | None
    end: datetime | None


NO_READING = Reading(None, None, None)


@dataclass
class DryStreakExtraData(ExtraStoredData):
    """Persisted anchor for the days-without-rain sensor, how far the streak
    has watched, and the RW hours still to check for a gap.

    """

    dry_since: datetime | None
    watched_until: datetime | None = None
    gap_hours: list[datetime] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Serialize the anchor for restore_state.

        The anchor (``dry_since``) is the time the dry streak counts from,
        normally the end of the last hour that reached the reset threshold.
        ``watched_until`` is the end of the newest hour the streak has seen,
        ``gap_hours`` the RW releases still to be fetched for time it has not
        (see unwatched_hours). Home Assistant stores this dict with the
        entity's last state and hands it back after a restart (see from_dict),
        so the streak survives restarts, and a downtime counts as a gap.

        """
        return {
            "dry_since": iso(self.dry_since),
            "watched_until": iso(self.watched_until),
            "gap_hours": [iso(release) for release in self.gap_hours],
        }

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> "DryStreakExtraData":
        """Rebuild the anchor from a restored dict.

        The counterpart of as_dict. A missing or unreadable timestamp restores
        as None (or is dropped from ``gap_hours``); a None anchor is treated
        like a fresh install, and a None ``watched_until`` (stored before
        2026.11.0) starts watching at the next reading. A timestamp without a
        time zone is taken as UTC.

        """
        return cls(
            dry_since=parse_utc(restored.get("dry_since")),
            watched_until=parse_utc(restored.get("watched_until")),
            gap_hours=sorted(
                ts
                for raw in restored.get("gap_hours") or ()
                if (ts := parse_utc(raw)) is not None
            ),
        )


def amount_reading(coordinator: Any) -> Reading:
    """Return a RADOLAN coordinator's amount and window.

    ``coordinator`` is the entry's RW (last hour) or SF (last 24 hours)
    coordinator, or None when the entry has none. Used at startup to look for
    rain that fell during a downtime. Returns NO_READING when the coordinator,
    its data or the amount is missing, so callers need only check the fields.

    """
    return release_reading(getattr(coordinator, "data", None) if coordinator else None)


def release_reading(cdata: Any) -> Reading:
    """Return the amount and window of one RADOLAN release's CoordinatorData.

    What amount_reading reads from a coordinator's current release, for a
    release fetched on its own (an RW hour fetched for a gap, see
    unwatched_hours). NO_READING when ``cdata`` or its amount is missing.

    """
    if cdata is None or (value := cdata.data.get(KEY_AMOUNT)) is None:
        return NO_READING

    meta = cdata.metadata.get(KEY_AMOUNT)

    return Reading(
        float(value),
        getattr(meta, "data_start", None),
        getattr(meta, "data_end", None),
    )


def downtime_correction(
    threshold: float, rw: Reading, sf: Reading, now: datetime
) -> datetime | None:
    """Return when rain was last proven, to move a restored anchor forward.

    Used only at startup, to catch rain that fell while Home Assistant was down
    and the streak was not watching. RW's last hour is checked first: if it
    reached the threshold, the streak starts at that hour's end. Otherwise SF's
    last 24 hours: if they did, the streak starts at the start of that window,
    since SF cannot say when within the day it rained. None when neither
    reached the threshold.

    """
    if rw.value is not None and rw.value >= threshold:
        # Rain within the last hour -> the streak is effectively zero.
        return rw.end or now

    if sf.value is not None and sf.value >= threshold:
        # Rain within the last 24h (but not the last hour). We cannot pin the exact
        # time, so cap the streak at the start of the SF window (~24h ago).
        return sf.start or now

    return None


def fresh_anchor(threshold: float, rw: Reading, sf: Reading, now: datetime) -> datetime:
    """Return where a new install's dry streak starts.

    A new install has no history, so the streak starts as far back as the
    analyses prove it was dry: the start of SF's 24 hours if they stayed below
    the threshold, else the start of RW's hour if it did, else now. Without it,
    every new install would report 0 days even after a dry week.

    """
    if sf.value is not None and sf.value < threshold and sf.start:
        return sf.start  # dry for at least the 24h SF window

    if rw.value is not None and rw.value < threshold and rw.start:
        return rw.start  # dry for at least the last hour

    return now


def unwatched_hours(
    grid: ReleaseGrid, watched_until: datetime, reading_end: datetime
) -> list[datetime]:
    """Return the RW clock hours that overlap time the streak did not watch.

    ``watched_until`` is the end of the newest hour the streak has seen;
    ``reading_end`` the end of the source's new reading, which covers the hour
    before it. When that hour starts after ``watched_until``, the stretch
    between was not watched: the source had no data for the location, DWD
    failed, or Home Assistant was down. A shorter gap needs nothing, since the
    new reading's hour covers it. ``grid`` is RW's: the result are its
    releases (each the end of its clock hour) whose hour overlaps the stretch,
    oldest first, for DryStreak to fetch and compare against the threshold.

    """
    if reading_end - SOURCE_WINDOW <= watched_until:
        return []

    first = grid.next_after(grid.at_or_before(watched_until))

    return grid.walk(first, reading_end)


class DryStreak:
    """Since when it has been dry, as one source of past-hour totals tells it.

    Keeps an anchor (``dry_since``): a past-hour total at or above the
    threshold moves it to the end of that hour, and it stands otherwise. At
    startup it is corrected against the RW/SF analyses for rain during the
    downtime.

    A reading without data cannot reset the streak, so time the source did not
    watch for more than its hour (no data for the location, DWD failing, Home
    Assistant down) is checked against RW instead: once the source reports
    again, the RW clock hours of the gap are fetched from OpenData in the
    background, and one that reached the threshold resets the streak to its
    end (see unwatched_hours). That never moves the anchor back.

    """

    def __init__(
        self,
        threshold: float,
        rw: BaseProductUpdateCoordinator | None,
        *,
        label: Callable[[], str],
        changed: Callable[[], None],
    ) -> None:
        """Start without an anchor; restore() and start() give one.

        ``threshold`` is the past-hour total (mm) that resets the streak.
        ``rw`` is the product the gaps are checked against, whatever the source
        is: its schedule, its fetch of a past release and its background tasks
        are used (None: gaps are only recorded). ``label`` names the sensor in
        the log, and ``changed`` is called after a background round that moved
        the anchor.

        """
        self._threshold = threshold
        self._rw = rw
        self._label = label
        self._changed = changed
        self.dry_since: datetime | None = None
        # The end of the newest hour the source reported, and the RW hours
        # still to fetch for the time before it that it did not watch.
        self.watched_until: datetime | None = None
        self.gap_hours: list[datetime] = []
        self._filling = False

    def restore(self, stored: DryStreakExtraData) -> None:
        """Adopt the anchor, and how far the streak had watched, from storage."""
        self.dry_since = stored.dry_since
        self.watched_until = stored.watched_until
        self.gap_hours = list(stored.gap_hours)

    def as_stored(self) -> DryStreakExtraData:
        """Return the anchor and the open gap to persist across restarts."""
        return DryStreakExtraData(
            dry_since=self.dry_since,
            watched_until=self.watched_until,
            gap_hours=list(self.gap_hours),
        )

    def start(self, rw: Reading, sf: Reading) -> None:
        """Settle the anchor at startup, before the first reading.

        ``rw`` and ``sf`` are RW's last hour and SF's last 24 hours. They move
        a restored anchor forward if it rained meanwhile; on a fresh install
        they set the oldest dry time they can prove.

        """
        now = dt_util.utcnow()
        if self.dry_since is None:
            self.dry_since = fresh_anchor(self._threshold, rw, sf, now)
            return
        correction = downtime_correction(self._threshold, rw, sf, now)
        if correction is not None and correction > self.dry_since:
            self.dry_since = correction

    def on_reading(self, value: Any, end: datetime | None) -> None:
        """Process the source's latest reading: ``value`` mm in the hour to ``end``.

        Called on every coordinator update, new release or not. A total at or
        above the threshold resets the streak to the end of its hour: when the
        rain was measured, not when it was fetched, which can be about half an
        hour later. The first reading also sets the anchor when there is none
        yet. A new reading that leaves time unwatched before its hour queues
        the RW hours of that gap and starts fetching them. None and NaN are no
        data: not watched, and never a reset.

        """
        if value is None or (mm := float(value)) != mm:
            return

        if self._watch(end):
            self.start_gap_fill()

        if mm >= self._threshold or self.dry_since is None:
            self.dry_since = end or dt_util.utcnow()

    def _watch(self, end: datetime | None) -> bool:
        """Record that the source watched the hour ending at ``end``.

        Queues the RW hours of any stretch before that hour the streak did not
        watch (see unwatched_hours). True if the reading is newer than any
        before it, which is also when a failed gap fetch is retried: the
        coordinator's own retries bring nothing new and retry nothing here.

        """
        if end is None or (self.watched_until is not None and end <= self.watched_until):
            return False

        if self.watched_until is not None and self._rw is not None:
            gap = unwatched_hours(self._rw.schedule.grid, self.watched_until, end)
            self.gap_hours = sorted(set(self.gap_hours) | set(gap))
        self.watched_until = end

        return True

    def start_gap_fill(self) -> None:
        """Give up on gap hours too old to fetch, and fetch those released.

        RW hours OpenData no longer keeps are dropped and logged once; hours
        not released yet wait for a later reading. The rest are fetched in a
        background task, one round at a time.

        """
        rw = self._rw
        if rw is None or not self.gap_hours or self._filling:
            return

        latest = rw.schedule.latest_due(dt_util.utcnow())
        self.gap_hours, gone = split_fetchable(
            rw.schedule.grid, self.gap_hours, latest, RW_KEPT
        )
        if gone:
            _LOGGER.info(
                "%s: the DWD RW hours from %s to %s, which the dry-streak "
                "source did not cover, could not be checked for rain while DWD "
                "still served them, so rain in them does not reset the streak",
                self._label(),
                gone[0].isoformat(),
                gone[-1].isoformat(),
            )

        if not any(hour <= latest for hour in self.gap_hours):
            return

        self._filling = True
        rw.async_run_in_background(
            self._async_fill_gap(rw, latest), f"{self._label()} gap check"
        )

    async def _async_fill_gap(
        self, rw: BaseProductUpdateCoordinator, latest: datetime
    ) -> None:
        """Fetch the released gap hours, newest first, and reset on rain.

        An hour leaves the list once fetched, whether it reached the threshold,
        stayed below it or held no data for the location. The first failed
        fetch ends the round, so an RW outage costs one request per new
        reading; the next new reading retries. Newest first, so an hour DWD
        deleted a little early at the old end of the window cannot hold up
        the rest. The state is written once per round, and only if the
        anchor moved.

        """
        moved = False
        try:
            while todo := [hour for hour in self.gap_hours if hour <= latest]:
                hour = todo[-1]
                try:
                    fetched = await rw.async_fetch_release(hour)
                except Exception as err:  # noqa: BLE001 - retried next reading
                    _LOGGER.debug(
                        "%s: could not fetch RW %s to check a gap: %s",
                        self._label(),
                        hour.isoformat(),
                        err,
                    )
                    break

                if hour not in self.gap_hours:
                    continue  # given up on while it was being fetched
                self.gap_hours.remove(hour)
                reading = release_reading(fetched)
                # No data for the cell (None or NaN) cannot reset, like dry.
                if reading.value is None or not reading.value >= self._threshold:
                    continue

                rain_end = reading.end or hour
                if self.dry_since is None or rain_end > self.dry_since:
                    _LOGGER.info(
                        "%s: the dry-streak source did not cover the hour "
                        "ending %s (no data for the location, or Home Assistant "
                        "was down), and DWD's RW analysis shows %.1f mm in it; "
                        "the streak now counts from then",
                        self._label(),
                        rain_end.isoformat(),
                        reading.value,
                    )
                    self.dry_since = rain_end
                    moved = True
        finally:
            self._filling = False
            if moved:
                self._changed()
