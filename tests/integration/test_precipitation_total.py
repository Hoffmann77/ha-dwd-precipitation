"""Cumulative "Precipitation total" sensors -- needs HA installed.

The counting is tested on RunningTotal with a FakeSource, no entity involved;
the last tests run a real entry setup to cover restore and backfill end to end.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest import approx
from pytest_homeassistant.common import (
    mock_restore_cache_with_extra_data,
)

from custom_components.dwd_precipitation.const import DOMAIN
from custom_components.dwd_precipitation.coordinator import CoordinatorData
from custom_components.dwd_precipitation.precipitation_total import (
    PrecipitationTotalExtraData,
    RunningTotal,
    counted_on_grid,
    countable,
    missed_releases,
    split_fetchable,
)
from custom_components.dwd_precipitation.products import (
    RadolanRW,
    RadolanSFLastYesterday,
)
from custom_components.dwd_precipitation.release_grid import ReleaseGrid
from custom_components.dwd_precipitation.sensor import (
    TOTAL_SENSORS,
    PrecipitationTotalSensor,
)

from .product_helpers import FakeSource
from .test_setup_entry import WORKING_PRODUCTS, _patched_products

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")

RW_DESC, SF_DESC = TOTAL_SENSORS


RW_GRID = ReleaseGrid(RadolanRW.RELEASE_INTERVAL, RadolanRW.RELEASE_OFFSET)
SF_2350_GRID = ReleaseGrid(
    RadolanSFLastYesterday.RELEASE_INTERVAL,
    RadolanSFLastYesterday.RELEASE_OFFSET,
    BERLIN,
)


# --- pure helpers ----------------------------------------------------------


def test_countable_drops_unusable_readings():
    assert countable(1.5) == 1.5
    assert countable(0) == 0.0
    for value in (None, float("nan"), -0.1):
        assert countable(value) is None


def test_extra_data_roundtrip():
    stored = PrecipitationTotalExtraData(
        total=12.3, last_release=datetime(2026, 7, 3, 11, 0, tzinfo=UTC)
    )
    restored = PrecipitationTotalExtraData.from_dict(stored.as_dict())
    assert restored == stored

    empty = PrecipitationTotalExtraData.from_dict({})
    assert empty.total is None
    assert empty.last_release is None
    assert empty.pending == []

    pending = PrecipitationTotalExtraData(
        total=1.0,
        last_release=datetime(2026, 7, 3, 11, 0, tzinfo=UTC),
        pending=[datetime(2026, 7, 3, h, 0, tzinfo=UTC) for h in (8, 9)],
    )
    assert PrecipitationTotalExtraData.from_dict(pending.as_dict()) == pending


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
        SF_2350_GRID, [day_before, two_days], current, SF_DESC.max_backfill
    )
    assert keep == [day_before]
    assert drop == [two_days]


def test_backfill_windows_are_what_opendata_keeps():
    """Counted on the 2026-10-19 listing: 288 RW runs (48 h, so 48 at :00)
    and 48 SF files (2 at 23:50 local). The window is the releases before the
    current one, so asking one further back is a 404 every round."""
    assert RW_DESC.max_backfill == 48 - 1
    assert SF_DESC.max_backfill == 2 - 1


def test_missed_releases_hourly():
    last = datetime(2026, 7, 3, 8, 0, tzinfo=UTC)
    current = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)

    assert missed_releases(RW_GRID, last, current, limit=48) == (
        [datetime(2026, 7, 3, 9, 0, tzinfo=UTC), datetime(2026, 7, 3, 10, 0, tzinfo=UTC)],
        None,
    )
    # Consecutive releases leave nothing to backfill.
    assert missed_releases(RW_GRID, last, last + timedelta(hours=1), 48) == ([], None)


def test_missed_releases_keeps_only_the_newest():
    last = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    current = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)

    missed, lost = missed_releases(RW_GRID, last, current, limit=3)
    assert missed == [current - timedelta(hours=h) for h in (3, 2, 1)]
    # The rest is reported, not walked: from 01:00 on the 1st to 07:00 on the 3rd.
    assert lost == (last + timedelta(hours=1), current - timedelta(hours=4))


def test_missed_releases_walks_only_the_fetchable_window():
    """A year down costs as many steps as the backfill window, not 8760."""
    steps = 0

    class Counting(ReleaseGrid):
        def next_after(self, release):
            nonlocal steps
            steps += 1
            return super().next_after(release)

    grid = Counting(RadolanRW.RELEASE_INTERVAL, RadolanRW.RELEASE_OFFSET)
    current = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)
    missed, lost = missed_releases(grid, current - timedelta(days=365), current, 48)

    assert len(missed) == 48
    assert lost is not None
    assert steps < 100


def test_counted_on_grid_skips_the_overlap_after_the_grid_moved():
    """A total stored on RW's old HH:50 grid resumes without counting twice.

    After 08:50 (window 07:50-08:50) the HH:00 release 09:00 covers 08:00-09:00,
    50 minutes of it already counted; 10:00 (09:00-10:00) is the first window
    wholly after it, so 09:00 counts as counted. 08:50-09:00 is left out, once.
    """
    last = datetime(2026, 7, 3, 8, 50, tzinfo=UTC)
    counted = counted_on_grid(RW_GRID, last)

    assert counted == datetime(2026, 7, 3, 9, 0, tzinfo=UTC)
    assert missed_releases(RW_GRID, counted, datetime(2026, 7, 3, 12, 0, tzinfo=UTC), 48) == (
        [datetime(2026, 7, 3, 10, 0, tzinfo=UTC), datetime(2026, 7, 3, 11, 0, tzinfo=UTC)],
        None,
    )
    # On the grid it is itself.
    on_grid = datetime(2026, 7, 3, 9, 0, tzinfo=UTC)
    assert counted_on_grid(RW_GRID, on_grid) == on_grid


def test_counted_on_grid_keeps_local_days_across_dst():
    """sf_2350's 23- and 25-hour days are on its grid, not a grid move."""
    for day in (datetime(2026, 3, 28, 23, 50, tzinfo=BERLIN),
                datetime(2026, 10, 24, 23, 50, tzinfo=BERLIN),
                datetime(2026, 10, 25, 23, 50, tzinfo=BERLIN)):
        release = day.astimezone(UTC)
        assert counted_on_grid(SF_2350_GRID, release) == release


def test_missed_daily_releases_follow_local_time_across_dst():
    """sf_2350 sits at 23:50 local, so its UTC releases shift on DST days."""
    last = datetime(2026, 10, 23, 23, 50, tzinfo=BERLIN)  # CEST, UTC+2
    current = datetime(2026, 10, 27, 23, 50, tzinfo=BERLIN)  # CET, UTC+1

    missed, lost = missed_releases(
        SF_2350_GRID, last.astimezone(UTC), current.astimezone(UTC), 7
    )

    assert lost is None
    assert [r.astimezone(BERLIN).strftime("%m-%d %H:%M") for r in missed] == [
        "10-24 23:50",
        "10-25 23:50",
        "10-26 23:50",
    ]


# --- RunningTotal -------------------------------------------------------------

RELEASE = datetime(2026, 7, 3, 11, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


class _Total(RunningTotal):
    """RW's total on a FakeSource (every past hour 1 mm), counting its writes."""

    def __init__(self, *, total=None, last=None, pending=()) -> None:
        self.source = FakeSource(RadolanRW, default=1.0)
        self.writes = 0
        super().__init__(
            self.source,
            RW_DESC.max_backfill,
            label=lambda: "sensor.home_precipitation_total",
            changed=self._written,
        )
        if total is not None:
            self.restore(PrecipitationTotalExtraData(total, last, list(pending)))

    def _written(self) -> None:
        self.writes += 1


def test_first_release_sets_starting_point_only():
    total = _Total()
    total.on_release(RELEASE, 2.5)

    assert (total.total, total.last_release) == (0.0, RELEASE)
    assert total.source.tasks == []


def test_next_release_is_added_once():
    total = _Total(total=10.0, last=RELEASE - HOUR)
    for _ in range(3):
        total.on_release(RELEASE, 2.5)

    assert total.total == approx(12.5)
    assert total.last_release == RELEASE
    assert total.source.tasks == []


def test_equal_consecutive_values_are_both_counted():
    """Keyed on the release, not on the value changing."""
    total = _Total(total=0.0, last=RELEASE - HOUR)
    total.on_release(RELEASE, 0.4)
    total.on_release(RELEASE + HOUR, 0.4)

    assert total.total == approx(0.8)


def test_unusable_reading_is_skipped_but_marked_counted():
    total = _Total(total=10.0, last=RELEASE - HOUR)
    total.on_release(RELEASE, float("nan"))

    assert total.total == approx(10.0)
    assert total.last_release == RELEASE


@pytest.mark.asyncio
async def test_missed_releases_are_fetched_and_added():
    total = _Total(total=10.0, last=RELEASE - 3 * HOUR)
    total.on_release(RELEASE, 2.5)

    # The current release is counted at once; the two missed ones are fetched.
    assert total.total == approx(12.5)
    assert total.as_stored().pending == [RELEASE - 2 * HOUR, RELEASE - HOUR]
    await total.source.run()
    assert total.total == approx(14.5)
    assert total.as_stored().pending == []
    assert total.writes == 1  # once per round


@pytest.mark.asyncio
async def test_release_overlapping_an_old_grid_total_is_not_counted():
    """Upgraded from RW's HH:50 grid: 11:00 overlaps 10:50, 12:00 does not."""
    total = _Total(total=10.0, last=datetime(2026, 7, 3, 10, 50, tzinfo=UTC))

    # Restored onto the new grid: 11:00 stands for it, so it is not counted.
    assert total.last_release == RELEASE
    total.on_release(RELEASE, 2.5)
    assert total.total == approx(10.0)

    total.on_release(RELEASE + HOUR, 2.5)
    assert total.total == approx(12.5)
    assert total.source.tasks == []


@pytest.mark.asyncio
async def test_a_failed_release_stays_pending_until_the_next_release():
    """A failed fetch is not lost, and is stored so a restart keeps it too."""
    missed = [RELEASE - 2 * HOUR, RELEASE - HOUR]
    total = _Total(total=10.0, last=RELEASE, pending=missed)
    total.source.amounts = {missed[0]: OSError("not there yet"), missed[1]: 1.5}

    total.start_backfill()  # what a restart does
    await total.source.run()
    assert total.total == approx(11.5)
    assert total.as_stored().pending == [missed[0]]

    total.source.amounts[missed[0]] = 1.0
    total.on_release(RELEASE + HOUR, 2.5)
    await total.source.run()
    assert total.total == approx(11.5 + 2.5 + 1.0)
    assert total.as_stored().pending == []


@pytest.mark.asyncio
async def test_release_without_data_leaves_the_list_and_adds_nothing():
    """A file DWD serves without data for the cell is done, not retried."""
    total = _Total(total=10.0, last=RELEASE, pending=[RELEASE - HOUR])
    total.source.amounts = {RELEASE - HOUR: None}

    total.start_backfill()
    await total.source.run()

    assert total.total == approx(10.0)
    assert total.as_stored().pending == []
    assert total.writes == 0


def test_only_one_backfill_runs_at_a_time():
    total = _Total(total=0.0, last=RELEASE - 3 * HOUR)
    total.on_release(RELEASE, 0.0)
    total.on_release(RELEASE + 2 * HOUR, 0.0)

    # The second gap joins the list the running round works through.
    assert len(total.source.tasks) == 1
    assert total.as_stored().pending == [RELEASE - 2 * HOUR, RELEASE - HOUR, RELEASE + HOUR]
    total.source.close()


def test_pending_too_old_to_fetch_is_given_up(caplog):
    caplog.set_level("INFO")
    total = _Total(
        total=0.0, last=RELEASE - HOUR, pending=[RELEASE - 49 * HOUR, RELEASE - 2 * HOUR]
    )
    total.on_release(RELEASE, 0.0)

    assert total.as_stored().pending == [RELEASE - 2 * HOUR]
    assert "1 missed DWD release(s)" in caplog.text
    total.source.close()


# --- the sensor ---------------------------------------------------------------


async def test_the_sensor_shows_the_total(make_coordinator):
    coordinator = make_coordinator(RadolanRW)
    sensor = PrecipitationTotalSensor(coordinator, RW_DESC)
    sensor._count()  # nothing fetched yet
    assert sensor.native_value is None
    assert not sensor.available

    coordinator.curr_release = RELEASE
    coordinator.data = CoordinatorData({"amount": 2.5}, {})
    sensor._count()
    assert sensor.native_value == 0.0
    assert sensor.available
    assert sensor.extra_state_attributes == {"counted_until": RELEASE.isoformat()}
    assert sensor.extra_restore_state_data == PrecipitationTotalExtraData(0.0, RELEASE)


# --- end to end ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_restart_resumes_a_pending_backfill(make_entry, hass: HomeAssistant, freezer) -> None:
    """A backfill a restart interrupted resumes at startup, with no new release."""
    freezer.move_to("2026-07-03 11:30:00+00:00")
    entity_id = "sensor.home_precipitation_total"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, "10.0"),
                PrecipitationTotalExtraData(
                    total=10.0,
                    last_release=datetime(2026, 7, 3, 11, 0, tzinfo=UTC),
                    pending=[datetime(2026, 7, 3, 9, 0, tzinfo=UTC)],
                ).as_dict(),
            )
        ],
    )
    entry = make_entry()

    rw_value = WORKING_PRODUCTS[RadolanRW][0]["amount"]
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        fetched = RadolanRW._fetch_and_parse.call_args_list

    assert [c.args[0] for c in fetched] == [
        datetime(2026, 7, 3, h, 0, tzinfo=UTC) for h in (11, 9)
    ]
    assert float(hass.states.get(entity_id).state) == approx(10.0 + rw_value)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()



@pytest.mark.asyncio
async def test_restore_without_a_total_starts_over(make_entry, hass: HomeAssistant, freezer) -> None:
    """A payload with releases but no total counted nothing: start from 0."""
    freezer.move_to("2026-07-03 11:30:00+00:00")
    entity_id = "sensor.home_precipitation_total"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, "unknown"),
                {
                    "total": None,
                    "last_release": "2026-07-03T08:00:00+00:00",
                    "pending": ["2026-07-03T07:00:00+00:00"],
                },
            )
        ],
    )
    entry = make_entry()

    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        fetched = RadolanRW._fetch_and_parse.call_args_list

    # Only the live release: it sets the starting point, nothing is backfilled.
    assert [c.args[0] for c in fetched] == [datetime(2026, 7, 3, 11, 0, tzinfo=UTC)]
    state = hass.states.get(entity_id)
    assert float(state.state) == 0.0
    assert state.attributes["counted_until"] == "2026-07-03T11:00:00+00:00"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("restored_release", "backfilled"),
    [
        # Restored at 08:00, back up when 11:00 is the latest.
        (datetime(2026, 7, 3, 8, 0, tzinfo=UTC), (9, 10)),
        # Restored from the old HH:50 grid: 08:00 overlaps 07:50 and is skipped.
        (datetime(2026, 7, 3, 7, 50, tzinfo=UTC), (9, 10)),
    ],
    ids=["on_grid", "from_hh50_grid"],
)
async def test_restart_restores_total_and_backfills_the_gap(
    make_entry,
    hass: HomeAssistant, freezer, restored_release, backfilled
) -> None:
    """The missed releases between the restored one and 11:00 are fetched."""
    freezer.move_to("2026-07-03 11:30:00+00:00")
    entity_id = "sensor.home_precipitation_total"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, "10.0"),
                PrecipitationTotalExtraData(
                    total=10.0,
                    last_release=restored_release,
                ).as_dict(),
            )
        ],
    )
    entry = make_entry()

    rw_value = WORKING_PRODUCTS[RadolanRW][0]["amount"]
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        fetched = RadolanRW._fetch_and_parse.call_args_list

    # The live release plus the missed ones.
    assert [c.args[0] for c in fetched] == [
        datetime(2026, 7, 3, h, 0, tzinfo=UTC) for h in (11, *backfilled)
    ]

    state = hass.states.get(entity_id)
    assert float(state.state) == approx(10.0 + (1 + len(backfilled)) * rw_value)
    assert state.attributes["counted_until"] == "2026-07-03T11:00:00+00:00"
    assert state.attributes["state_class"] == "total_increasing"

    # A new install gets the daily total disabled: registered, but not running.
    daily = er.async_get(hass).async_get("sensor.home_precipitation_total_daily")
    assert daily.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get("sensor.home_precipitation_total_daily") is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_existing_daily_total_stays_enabled(make_entry, hass: HomeAssistant, freezer) -> None:
    """Disabled by default only applies when the entity is first registered."""
    freezer.move_to("2026-07-03 11:30:00+00:00")
    entry = make_entry()
    # As 2026.10.0 registered it.
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_radolan_sf_yesterday_total",
        config_entry=entry,
        suggested_object_id="home_precipitation_total_daily",
    )

    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    daily = er.async_get(hass).async_get("sensor.home_precipitation_total_daily")
    assert daily.disabled_by is None
    assert float(hass.states.get("sensor.home_precipitation_total_daily").state) == 0.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
