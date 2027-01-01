"""The dry streak: where its anchor sits, and how gaps are checked against RW.

DryStreak is tested on its own, fed readings and RW hours by a FakeSource;
test_sensor.py has the sensor that shows it, test_setup_entry.py the restarts.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.dwd_precipitation.const import KEY_AMOUNT
from custom_components.dwd_precipitation.coordinator import (
    CoordinatorData,
    ProductMetadata,
)
from custom_components.dwd_precipitation.dry_streak import (
    NO_READING,
    DryStreak,
    DryStreakExtraData,
    Reading,
    amount_reading,
    downtime_correction,
    fresh_anchor,
    release_reading,
    unwatched_hours,
)
from custom_components.dwd_precipitation.products import RadolanRW
from custom_components.dwd_precipitation.release_grid import ReleaseGrid

from .product_helpers import DWD_DOWN, FakeSource, http_error

UTC = timezone.utc


# --- pure helpers ------------------------------------------------------------


def test_amount_reading_handles_missing_data():
    assert amount_reading(None) == NO_READING
    assert amount_reading(SimpleNamespace(data=None)) == NO_READING
    empty = SimpleNamespace(data=CoordinatorData(data={"amount": None}, metadata={}))
    assert amount_reading(empty) == NO_READING


def test_amount_reading_returns_the_amount_and_its_window():
    start = datetime(2026, 7, 3, 10, 0, tzinfo=UTC)
    end = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)
    meta = ProductMetadata(
        source_product="RW", source_timestamp=end, data_start=start, data_end=end
    )
    rw = SimpleNamespace(data=CoordinatorData(data={"amount": 3.2}, metadata={"amount": meta}))
    assert amount_reading(rw) == Reading(3.2, start, end)


def test_downtime_correction_rw_rain_resets():
    now = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    rw_end = datetime(2026, 7, 3, 11, 50, tzinfo=UTC)
    rw = Reading(2.0, datetime(2026, 7, 3, 10, 50, tzinfo=UTC), rw_end)
    sf = Reading(5.0, datetime(2026, 7, 2, 11, 50, tzinfo=UTC), rw_end)
    assert downtime_correction(1.0, rw, sf, now) == rw_end


def test_downtime_correction_sf_only_caps_at_window_start():
    now = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    sf_start = datetime(2026, 7, 2, 11, 50, tzinfo=UTC)
    rw = Reading(0.0, datetime(2026, 7, 3, 10, 50, tzinfo=UTC), now)
    sf = Reading(5.0, sf_start, now)
    assert downtime_correction(1.0, rw, sf, now) == sf_start


def test_downtime_correction_no_rain_returns_none():
    now = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    rw = Reading(0.0, now, now)
    sf = Reading(0.1, now, now)
    assert downtime_correction(1.0, rw, sf, now) is None


def test_fresh_anchor_prefers_sf_dry_window():
    now = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    sf_start = datetime(2026, 7, 2, 11, 50, tzinfo=UTC)
    rw_start = datetime(2026, 7, 3, 10, 50, tzinfo=UTC)
    rw = Reading(0.0, rw_start, now)
    sf = Reading(0.0, sf_start, now)
    assert fresh_anchor(1.0, rw, sf, now) == sf_start


def test_fresh_anchor_falls_back_to_now_when_recently_wet():
    now = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
    rw = Reading(5.0, datetime(2026, 7, 3, 10, 50, tzinfo=UTC), now)
    sf = Reading(5.0, datetime(2026, 7, 2, 11, 50, tzinfo=UTC), now)
    assert fresh_anchor(1.0, rw, sf, now) == now


def test_dry_streak_extra_data_roundtrip():
    anchor = datetime(2026, 7, 1, 8, 30, tzinfo=UTC)
    watched = datetime(2026, 7, 3, 11, 35, tzinfo=UTC)
    hours = [datetime(2026, 7, 3, h, tzinfo=UTC) for h in (12, 13)]
    restored = DryStreakExtraData.from_dict(
        DryStreakExtraData(anchor, watched, hours).as_dict()
    )
    assert restored == DryStreakExtraData(anchor, watched, hours)
    assert DryStreakExtraData.from_dict({"dry_since": None}).dry_since is None


def test_dry_streak_extra_data_from_before_the_gap_check():
    """Stored before 2026.11.0: only the anchor, so nothing is watched yet."""
    restored = DryStreakExtraData.from_dict({"dry_since": "2026-07-01T08:30:00+00:00"})
    assert restored.watched_until is None
    assert restored.gap_hours == []


# --- gaps in the source ------------------------------------------------------

RW_GRID = ReleaseGrid(RadolanRW.RELEASE_INTERVAL, RadolanRW.RELEASE_OFFSET)
# The 2026-10-13 Proetzel outage (#109): RS had no data for Berlin after 11:35.
LAST_SEEN = datetime(2026, 10, 13, 11, 35, tzinfo=UTC)
BACK = datetime(2026, 10, 13, 17, 40, tzinfo=UTC)
GAP_HOURS = [datetime(2026, 10, 13, h, tzinfo=UTC) for h in range(12, 18)]


def _rw_release(value, hour):
    """An RW release as async_fetch_release returns it: the clock hour to ``hour``."""
    meta = ProductMetadata(
        "RW", hour, data_start=hour - timedelta(hours=1), data_end=hour
    )
    return CoordinatorData({KEY_AMOUNT: value}, {KEY_AMOUNT: meta})


@pytest.mark.parametrize(
    ("watched_until", "reading_end", "hours"),
    [
        # The new reading's hour reaches back to what was watched: no gap.
        (LAST_SEEN, LAST_SEEN + timedelta(minutes=5), []),
        (LAST_SEEN, LAST_SEEN + timedelta(hours=1), []),
        # Every clock hour overlapping 11:35-16:40, the stretch nobody watched.
        (LAST_SEEN, BACK, GAP_HOURS),
        # A gap from an hour's end starts with the next hour.
        (
            datetime(2026, 10, 13, 12, tzinfo=UTC),
            datetime(2026, 10, 13, 14, 30, tzinfo=UTC),
            [datetime(2026, 10, 13, h, tzinfo=UTC) for h in (13, 14)],
        ),
    ],
    ids=["5_min", "one_hour", "proetzel", "from_the_hour"],
)
def test_unwatched_hours(watched_until, reading_end, hours):
    assert unwatched_hours(RW_GRID, watched_until, reading_end) == hours


def test_release_reading_returns_the_amount_and_its_window():
    hour = datetime(2026, 10, 13, 13, tzinfo=UTC)
    assert release_reading(_rw_release(2.5, hour)) == Reading(
        2.5, hour - timedelta(hours=1), hour
    )
    assert release_reading(CoordinatorData({KEY_AMOUNT: None}, {})) == NO_READING


# --- DryStreak ---------------------------------------------------------------

LONG_AGO = datetime(2026, 10, 1, tzinfo=UTC)


class _Streak(DryStreak):
    """A streak since LONG_AGO with threshold 1.0, watched until LAST_SEEN.

    ``rw`` maps RW hours to what their fetch gives (0.0 mm otherwise).
    """

    def __init__(self, rw=None, **stored) -> None:
        self.rw = FakeSource(RadolanRW, rw)
        self.writes = 0
        super().__init__(
            1.0, self.rw, label=lambda: "sensor.home_dry", changed=self._written
        )
        stored = {"dry_since": LONG_AGO, "watched_until": LAST_SEEN} | stored
        self.restore(DryStreakExtraData(**stored))

    def _written(self) -> None:
        self.writes += 1


@pytest.fixture(autouse=True)
def _clock(freezer):
    """The clock stands where RW's 17:00 is out."""
    freezer.move_to(datetime(2026, 10, 13, 17, 45, tzinfo=UTC))


@pytest.mark.parametrize("value", [1.0, 4.2])  # at and above the threshold
def test_rain_resets_to_the_end_of_the_hour(value):
    streak = _Streak()
    end = LAST_SEEN + timedelta(minutes=5)
    streak.on_reading(value, end)
    assert streak.dry_since == end


@pytest.mark.parametrize("value", [0.9, None, float("nan")])
def test_dry_or_missing_keeps_the_anchor(value):
    streak = _Streak()
    streak.on_reading(value, LAST_SEEN + timedelta(minutes=5))
    assert streak.dry_since == LONG_AGO


def test_the_first_reading_sets_a_missing_anchor():
    streak = _Streak(dry_since=None, watched_until=None)
    streak.on_reading(0.0, LAST_SEEN)
    assert streak.dry_since == LAST_SEEN


def test_start_corrects_a_restored_anchor_only_forward():
    window = (BACK - timedelta(hours=1), BACK)
    streak = _Streak()
    streak.start(Reading(0.2, *window), NO_READING)
    assert streak.dry_since == LONG_AGO
    streak.start(Reading(2.0, *window), NO_READING)
    assert streak.dry_since == BACK
    streak.start(Reading(0.0, *window), Reading(9.0, BACK - timedelta(hours=24), BACK))
    assert streak.dry_since == BACK  # a day back would be earlier


def test_start_of_a_new_install_proves_the_oldest_dry_time():
    streak = _Streak(dry_since=None, watched_until=None)
    day_ago = BACK - timedelta(hours=24)
    streak.start(NO_READING, Reading(0.3, day_ago, BACK))
    assert streak.dry_since == day_ago


def test_an_analysis_that_arrives_late_still_proves_a_new_installs_start():
    """SF's first download can outlast setup; the streak must not start at 0."""
    streak = _Streak(dry_since=None, watched_until=None)
    day_ago = BACK - timedelta(hours=24)
    hour = Reading(0.0, BACK - timedelta(hours=1), BACK)
    streak.start(NO_READING, NO_READING)
    streak.on_reading(0.0, BACK)

    assert streak.prove_start(hour, NO_READING)
    assert streak.dry_since == hour.start
    assert streak.prove_start(hour, Reading(0.3, day_ago, BACK))
    assert streak.dry_since == day_ago
    # Later releases prove nothing older, and a wet day proves nothing.
    later = timedelta(hours=1)
    assert not streak.prove_start(hour, Reading(0.3, day_ago + later, BACK + later))
    assert not streak.prove_start(NO_READING, Reading(9.0, day_ago, BACK))
    assert streak.dry_since == day_ago


def test_a_late_analysis_never_undoes_rain_or_a_restored_streak():
    day = Reading(0.3, LONG_AGO - timedelta(days=1), LONG_AGO)
    new = _Streak(dry_since=None, watched_until=None)
    new.start(NO_READING, NO_READING)
    new.on_reading(2.0, BACK)  # the source saw rain, whatever SF says
    assert not new.prove_start(NO_READING, day)
    assert new.dry_since == BACK

    restored = _Streak()
    restored.start(NO_READING, NO_READING)
    assert not restored.prove_start(NO_READING, day)
    assert restored.dry_since == LONG_AGO


# --- gaps in the source ---


def test_continuous_readings_never_fetch_rw():
    streak = _Streak()
    for minutes in range(5, 125, 5):
        streak.on_reading(0.0, LAST_SEEN + timedelta(minutes=minutes))

    assert streak.rw.tasks == []
    assert streak.as_stored().gap_hours == []


def test_gap_shorter_than_the_hour_needs_no_rw():
    streak = _Streak()
    streak.on_reading(None, LAST_SEEN + timedelta(minutes=5))
    streak.on_reading(float("nan"), LAST_SEEN + timedelta(minutes=10))
    streak.on_reading(0.0, LAST_SEEN + timedelta(minutes=60))

    assert streak.rw.tasks == []


@pytest.mark.asyncio
async def test_rain_in_a_gap_resets_to_the_end_of_its_rw_hour():
    """The issue's case: RS lost the cell for six hours while RW saw rain."""
    rain = datetime(2026, 10, 13, 14, tzinfo=UTC)
    streak = _Streak({rain: 3.4, rain + timedelta(hours=1): 0.4})
    for minutes in range(5, 365, 5):  # no data from 11:40 to 17:35
        streak.on_reading(None, LAST_SEEN + timedelta(minutes=minutes))
    assert streak.rw.tasks == []

    streak.on_reading(0.0, BACK)
    await streak.rw.run()

    assert streak.rw.fetched == GAP_HOURS[::-1]  # newest first
    assert streak.as_stored() == DryStreakExtraData(rain, BACK, [])
    assert streak.writes == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0.9, None, float("nan")])
async def test_dry_or_missing_rw_leaves_the_anchor(value):
    streak = _Streak(dict.fromkeys(GAP_HOURS, value))
    streak.on_reading(0.0, BACK)
    await streak.rw.run()

    # Done either way: an hour without data for the cell is not refetched.
    assert streak.as_stored() == DryStreakExtraData(LONG_AGO, BACK, [])


@pytest.mark.asyncio
async def test_rw_never_moves_the_anchor_back():
    streak = _Streak({GAP_HOURS[0]: 5.0})
    streak.on_reading(2.0, BACK)  # the reading itself resets to 17:40
    await streak.rw.run()

    assert streak.dry_since == BACK


@pytest.mark.asyncio
async def test_an_outage_ends_the_round_and_waits_for_a_new_reading():
    streak = _Streak({GAP_HOURS[-2]: DWD_DOWN})
    streak.on_reading(0.0, BACK)
    await streak.rw.run()

    # One failure ends the round: the rest are kept, nothing more is asked.
    assert streak.rw.fetched == GAP_HOURS[:-3:-1]
    assert streak.as_stored().gap_hours == GAP_HOURS[:-1]

    # A coordinator update without a new reading retries nothing...
    streak.on_reading(0.0, BACK)
    assert streak.rw.tasks == []

    # ...the next reading does.
    streak.rw.amounts = {}
    streak.on_reading(0.0, BACK + timedelta(minutes=5))
    await streak.rw.run()
    assert streak.as_stored().gap_hours == []


@pytest.mark.asyncio
async def test_unreleased_rw_hour_waits_for_a_later_reading(freezer):
    # 17:20: RW's 17:00 is not out until about 17:28.
    freezer.move_to(datetime(2026, 10, 13, 17, 20, tzinfo=UTC))
    streak = _Streak()
    streak.on_reading(0.0, datetime(2026, 10, 13, 17, 15, tzinfo=UTC))
    await streak.rw.run()

    assert streak.rw.fetched == GAP_HOURS[-2::-1]
    assert streak.as_stored().gap_hours == GAP_HOURS[-1:]

    freezer.move_to(datetime(2026, 10, 13, 17, 35, tzinfo=UTC))
    streak.on_reading(0.0, datetime(2026, 10, 13, 17, 30, tzinfo=UTC))
    await streak.rw.run()
    assert streak.rw.fetched[-1] == GAP_HOURS[-1]
    assert streak.as_stored().gap_hours == []


@pytest.mark.asyncio
async def test_an_hour_dwd_does_not_have_does_not_hide_rain_before_it():
    streak = _Streak({GAP_HOURS[3]: http_error(404), GAP_HOURS[1]: 2.0})
    streak.on_reading(0.0, BACK)
    await streak.rw.run()

    assert streak.dry_since == GAP_HOURS[1]
    assert streak.as_stored().gap_hours == [GAP_HOURS[3]]


def test_only_one_gap_check_runs_at_a_time():
    streak = _Streak()
    streak.on_reading(0.0, BACK)
    streak.on_reading(None, BACK + timedelta(minutes=5))
    streak.on_reading(0.0, BACK + timedelta(hours=2))

    # The second gap joins the list the running round works through.
    assert len(streak.rw.tasks) == 1
    assert streak.as_stored().gap_hours == GAP_HOURS + [
        datetime(2026, 10, 13, h, tzinfo=UTC) for h in (18, 19)
    ]
    streak.rw.close()


def test_gap_older_than_rw_on_opendata_is_given_up(caplog):
    caplog.set_level("INFO")
    streak = _Streak(watched_until=LAST_SEEN - timedelta(days=3))
    streak.on_reading(0.0, BACK)

    # The latest RW hour and the 47 before it are fetched, as for the total;
    # the older ones are logged once.
    hours = streak.as_stored().gap_hours
    assert hours[0] == datetime(2026, 10, 11, 18, tzinfo=UTC)
    assert hours[-1] == datetime(2026, 10, 13, 17, tzinfo=UTC)
    assert len(hours) == 48
    assert "while DWD still served them" in caplog.text
    streak.rw.close()


def test_without_rw_a_gap_is_only_recorded():
    """No RW coordinator to fill from: the reading is still processed."""
    streak = DryStreak(1.0, None, label=str, changed=lambda: None)
    streak.restore(DryStreakExtraData(LONG_AGO, LAST_SEEN))
    streak.on_reading(0.0, BACK)

    assert streak.as_stored() == DryStreakExtraData(LONG_AGO, BACK, [])
