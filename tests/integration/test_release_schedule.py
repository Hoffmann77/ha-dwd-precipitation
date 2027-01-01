"""ReleaseSchedule on its own: plain dates, no coordinator and no hass.

Here rather than in the parser tier because it needs a time-zone database and
imports release_grid relatively; test_coordinator_timing.py checks what the
coordinator does with it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.dwd_precipitation.release_grid import ReleaseGrid
from custom_components.dwd_precipitation.release_schedule import ReleaseSchedule

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
MIN = timedelta(minutes=1)

HOURLY = ReleaseSchedule(ReleaseGrid(60 * MIN), delay=27 * MIN, grace=6 * MIN)
DAILY_LOCAL = ReleaseSchedule(
    ReleaseGrid(timedelta(days=1), timedelta(hours=23, minutes=50), BERLIN),
    delay=30 * MIN,
    grace=30 * MIN,
)


def local(*when: int) -> datetime:
    return datetime(*when, tzinfo=BERLIN).astimezone(UTC)


def test_a_release_is_due_once_the_delay_has_passed():
    noon = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    assert HOURLY.latest_due(noon + 27 * MIN) == noon
    assert HOURLY.latest_due(noon + 27 * MIN - timedelta(seconds=1)) == noon - 60 * MIN


def test_the_time_zone_of_now_does_not_matter():
    now = datetime(2026, 7, 3, 12, 30, tzinfo=UTC)
    assert HOURLY.latest_due(now.astimezone(BERLIN)) == HOURLY.latest_due(now)
    assert DAILY_LOCAL.latest_due(now.astimezone(BERLIN)) == local(2026, 7, 2, 23, 50)


def test_a_value_is_written_off_when_the_next_release_is_overdue():
    eleven = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)
    assert HOURLY.stale_at(eleven) == eleven + (60 + 27 + 6) * MIN


@pytest.mark.parametrize(
    ("day", "hours"), [((2026, 3, 28), 23), ((2026, 10, 24), 25), ((2026, 7, 3), 24)]
)
def test_the_deadline_follows_local_days_across_dst(day, hours):
    release = local(*day, 23, 50)
    assert DAILY_LOCAL.stale_at(release) - release == timedelta(hours=hours) + 60 * MIN


@pytest.mark.parametrize("extra", [0, 7, 30])
def test_a_longer_delay_moves_fetches_and_deadline_alike(extra):
    """The fetch jitter sits in the delay, so it cannot eat into the margin."""
    jitter = timedelta(seconds=extra)
    shifted = ReleaseSchedule(HOURLY.grid, HOURLY.delay + jitter, HOURLY.grace)
    release = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)
    assert shifted.stale_at(release) == HOURLY.stale_at(release) + jitter
    assert shifted.fetch_times() == [
        {"hour": list(range(24)), "minute": [27], "second": extra}
    ]


def test_fetch_times_past_midnight_wrap_to_the_next_day():
    assert DAILY_LOCAL.fetch_times() == [{"hour": [0], "minute": [20], "second": 0}]


def test_fetch_times_cover_the_grid_exactly_when_minutes_differ_by_hour():
    """An interval whose minutes are not the same every hour: no extra fires."""
    times = ReleaseSchedule(ReleaseGrid(45 * MIN), 0 * MIN, 6 * MIN).fetch_times()
    fired = {(h, t["minute"]) for t in times for h in t["hour"]}
    assert fired == {divmod(m, 60) for m in range(0, 24 * 60, 45)}


@pytest.mark.parametrize("interval", [timedelta(), timedelta(days=2)])
def test_fetch_times_reject_an_interval_that_is_not_within_a_day(interval):
    with pytest.raises(ValueError):
        ReleaseSchedule(ReleaseGrid(interval), 0 * MIN, 0 * MIN).fetch_times()
