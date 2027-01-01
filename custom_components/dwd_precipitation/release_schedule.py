"""The release schedule of a product: when a release is ours to fetch, and until when.

ReleaseGrid says when DWD's releases are nominally due; this adds what is
known about getting them: how long after that the file is on OpenData
(``delay``, with the install's fetch jitter in it) and how long an overdue one
is waited for (``grace``). Every "which release should exist by now" and "is
this value too old" question is answered here, from one delay, so the fetch
times and the staleness deadline cannot drift apart. HA-free.

"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import product as cartesian_product
from math import gcd

from .release_grid import ReleaseGrid


@dataclass(frozen=True)
class ReleaseSchedule:
    """A product's release grid, its publication delay and its grace period.

    ``delay`` is the product's RELEASE_DELAY plus the coordinator's fetch
    jitter, ``grace`` its OVERDUE_GRACE. Every timestamp passed in must be
    aware; every one returned is UTC.

    """

    grid: ReleaseGrid
    delay: timedelta
    grace: timedelta

    def latest_due(self, now: datetime) -> datetime:
        """Return the newest release that is ours to fetch by ``now``.

        The newest release on the grid that is at least ``delay`` old, i.e.
        whose file DWD should have published by now.

        """
        # In UTC: on a local clock the subtraction would be wall-clock time.
        return self.grid.at_or_before(now.astimezone(UTC) - self.delay)

    def stale_at(self, release: datetime) -> datetime:
        """Return when a value from ``release`` is written off.

        The clock starts when the release after it should have been on
        OpenData, and runs for ``grace``: how long DWD is given to publish a
        release that is due. Anchored there, the deadline never falls on a
        scheduled fetch, which a deadline counted from ``release`` itself
        would (ADR 0007).

        """
        # The next release on the product's own clock: adding 24 h to a UTC
        # timestamp would put the autumn deadline before the file it waits
        # for can exist.
        return self.grid.next_after(release) + self.delay + self.grace

    def fetch_times(self) -> list[dict]:
        """Return the fewest time-change arguments that fire at every release.

        Each dict (``hour``, ``minute``, ``second``, as values or lists) is
        passed to Home Assistant's time-change tracker, on the grid's own
        clock, which fires whenever the clock matches it. The fetch times of a
        day (each release plus ``delay``) are grouped by second, with hours and
        minutes as lists, when every combination is a fetch time (true for any
        whole-minute interval); otherwise by minute and second, with the hours
        as a list. Either way no tracker fires off schedule.

        """
        seconds_per_day = int(timedelta(days=1).total_seconds())
        interval_seconds = int(self.grid.interval.total_seconds())

        if interval_seconds <= 0:
            raise ValueError("The release interval must be a positive duration.")
        if interval_seconds > seconds_per_day:
            raise ValueError("The release interval must not exceed 24 hours.")

        cycle_length = seconds_per_day // gcd(interval_seconds, seconds_per_day)
        base_seconds = int((self.grid.offset + self.delay).total_seconds()) % seconds_per_day

        actual: set[tuple[int, int, int]] = set()
        for n in range(cycle_length):
            s = (base_seconds + n * interval_seconds) % seconds_per_day
            actual.add((s // 3600, (s % 3600) // 60, s % 60))

        # Strategy 1: group by second; hour and minute as lists
        by_second: dict[int, set[tuple[int, int]]] = defaultdict(set)
        for h, m, s in actual:
            by_second[s].add((h, m))

        result: list[dict] | None = []
        for second, hm_pairs in by_second.items():
            hours = sorted({hm[0] for hm in hm_pairs})
            minutes = sorted({hm[1] for hm in hm_pairs})
            if {(h, m) for h, m in cartesian_product(hours, minutes)} != hm_pairs:
                result = None
                break
            result.append({"hour": hours, "minute": minutes, "second": second})

        if result is not None:
            return result

        # Strategy 2: group by (minute, second); hour as list
        by_minute_second: dict[tuple[int, int], list[int]] = defaultdict(list)
        for h, m, s in actual:
            by_minute_second[(m, s)].append(h)

        return [
            {"hour": sorted(hours), "minute": minute, "second": second}
            for (minute, second), hours in by_minute_second.items()
        ]
