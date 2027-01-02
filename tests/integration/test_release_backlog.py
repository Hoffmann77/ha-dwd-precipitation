"""ReleaseBacklog: which missed releases are asked for, in which order, and when."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from homeassistant.util import dt as dt_util

from custom_components.dwd_precipitation.products import (
    RadolanRW,
    RadolanSFLastYesterday,
)
from custom_components.dwd_precipitation.release_backlog import (
    ReleaseBacklog,
    Round,
    split_fetchable,
)
from custom_components.dwd_precipitation.release_grid import ReleaseGrid
from custom_components.dwd_precipitation.utils import is_outage

from .product_helpers import DWD_DOWN, FakeSource, http_error

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
HOUR = timedelta(hours=1)
T = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
RW_GRID = ReleaseGrid(RadolanRW.RELEASE_INTERVAL, RadolanRW.RELEASE_OFFSET)
SF_2350_GRID = ReleaseGrid(
    RadolanSFLastYesterday.RELEASE_INTERVAL,
    RadolanSFLastYesterday.RELEASE_OFFSET,
    BERLIN,
)


class _Backlog(ReleaseBacklog):
    """A backlog of the ``needed`` hours before T, noting what it is handed."""

    def __init__(self, *needed: int, kept: int = 47) -> None:
        self.source = FakeSource(RadolanRW)
        self.taken: list[datetime] = []
        self.rounds: list[Round] = []
        super().__init__(
            self.source,
            kept,
            fetch=self.source.async_fetch_release,
            take=lambda release, _fetched: self.taken.append(release),
            finished=self.rounds.append,
            name=lambda: "test",
        )
        self.add(T - k * HOUR for k in needed)

    def fail(self, back: int, err: Exception | None) -> None:
        """Make the release ``back`` hours before T fail with ``err``, or work."""
        self.source.amounts[T - back * HOUR] = 0.0 if err is None else err

    async def round(self, latest: datetime = T) -> list[int]:
        """Run one round; return the hours before T it asked for, in order."""
        self.source.fetched.clear()
        self.start(latest)
        await self.source.run()
        return [(T - r) // HOUR for r in self.source.fetched]

    @property
    def open(self) -> list[int]:
        return [(T - r) // HOUR for r in self.releases]


@pytest.mark.parametrize(
    ("err", "outage"),
    [
        (http_error(404), False),
        (http_error(410), False),
        (http_error(503), True),
        (http_error(403), True),
        (DWD_DOWN, True),
        (aiohttp.ServerTimeoutError(), True),
        (TimeoutError(), True),
        (ValueError("bad grid"), False),
        (OSError("h5py cannot open the file"), False),
    ],
)
def test_an_outage_is_told_from_a_problem_with_one_file(err, outage):
    assert is_outage(err) is outage


@pytest.mark.asyncio
async def test_releases_are_fetched_newest_first():
    backlog = _Backlog(3, 1, 2)
    assert await backlog.round() == [1, 2, 3]
    assert backlog.taken == [T - k * HOUR for k in (1, 2, 3)]
    assert backlog.releases == []
    assert backlog.rounds == [Round(3, None)]


@pytest.mark.asyncio
async def test_an_outage_ends_the_round():
    backlog = _Backlog(1, 2, 3)
    backlog.fail(2, DWD_DOWN)
    assert await backlog.round() == [1, 2]
    assert backlog.open == [3, 2]
    assert backlog.rounds == [Round(1, (T - 2 * HOUR, DWD_DOWN))]
    # The next start tries again, whatever the latest release is.
    backlog.fail(2, None)
    assert await backlog.round() == [2, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("err", [http_error(404), ValueError("unreadable")])
async def test_one_bad_file_does_not_hold_up_the_older_ones(err):
    backlog = _Backlog(1, 2, 3)
    backlog.fail(2, err)
    assert await backlog.round() == [1, 2, 3]
    assert backlog.open == [2]


@pytest.mark.asyncio
async def test_a_skipped_release_waits_for_a_newer_one():
    """The dry streak starts a round every 5 minutes: not a request each time."""
    backlog = _Backlog(1, 2)
    backlog.fail(2, http_error(404))
    assert await backlog.round() == [1, 2]
    assert await backlog.round() == []
    assert backlog.rounds == [Round(1, backlog.rounds[0].failure)]  # no empty round
    assert await backlog.round(T + HOUR) == [2]
    backlog.fail(2, None)
    assert await backlog.round(T + 2 * HOUR) == [2]
    assert backlog.open == []


@pytest.mark.asyncio
async def test_the_latest_release_is_asked_for_every_time():
    """A 404 for it most likely means DWD is late, not that it is missing."""
    backlog = _Backlog(0, 1)
    backlog.fail(0, http_error(404))
    assert await backlog.round() == [0, 1]
    assert await backlog.round() == [0]


@pytest.mark.asyncio
async def test_releases_after_the_latest_wait():
    backlog = _Backlog(0, 1)
    assert await backlog.round(T - HOUR) == [1]
    assert backlog.open == [0]


@pytest.mark.asyncio
async def test_a_running_round_picks_up_what_joins():
    backlog = _Backlog(2)
    backlog.start(T)
    backlog.add([T - HOUR])
    backlog.start(T)
    assert len(backlog.source.tasks) == 1
    await backlog.source.run()
    assert backlog.releases == []


@pytest.mark.asyncio
async def test_a_release_that_arrived_elsewhere_is_not_taken_again():
    backlog = _Backlog(1, 2)
    fetch = backlog._fetch

    async def fetch_while_it_arrives(release):
        backlog.discard(T - HOUR)
        return await fetch(release)

    backlog._fetch = fetch_while_it_arrives
    await backlog.round()
    assert backlog.taken == [T - 2 * HOUR]


@pytest.mark.asyncio
async def test_releases_opendata_no_longer_keeps_are_given_up():
    backlog = _Backlog(1, 4, 9, kept=3)
    assert backlog.start(T) == [T - 9 * HOUR, T - 4 * HOUR]
    await backlog.source.run()
    assert backlog.taken == [T - HOUR]


def test_split_fetchable_gives_up_beyond_the_backfill_window():
    """The 48 releases before the current one are kept, anything older dropped."""
    current = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    oldest_kept = current - timedelta(hours=48)
    too_old = current - timedelta(hours=49)
    recent = current - timedelta(hours=1)

    keep, drop = split_fetchable(
        RW_GRID, [recent, too_old, oldest_kept, recent], current, 48
    )
    assert keep == [oldest_kept, recent]
    assert drop == [too_old]


def test_split_fetchable_counts_local_days_across_dst():
    """sf_2350's window is one release even when that day has 25 hours."""
    current = dt_util.as_utc(datetime(2026, 10, 25, 23, 50, tzinfo=BERLIN))
    day_before = dt_util.as_utc(datetime(2026, 10, 24, 23, 50, tzinfo=BERLIN))
    two_days = dt_util.as_utc(datetime(2026, 10, 23, 23, 50, tzinfo=BERLIN))
    assert current - day_before == timedelta(hours=25)

    keep, drop = split_fetchable(
        SF_2350_GRID, [day_before, two_days], current, 1
    )
    assert keep == [day_before]
    assert drop == [two_days]
