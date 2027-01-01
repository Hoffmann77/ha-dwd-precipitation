"""The hourly precipitation history: recording, pruning, restore, fill, reuse."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest import approx
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from custom_components.dwd_precipitation.const import DOMAIN, RW_KEPT
from custom_components.dwd_precipitation.coordinator import ProductMetadata
from custom_components.dwd_precipitation.entity import unique_id_for
from custom_components.dwd_precipitation.hourly_history import (
    HISTORY_FILE,
    HourlyHistoryState,
    build_hourly_history,
    hour_window,
    missing_hours,
)
from custom_components.dwd_precipitation.precipitation_total import (
    PrecipitationTotalExtraData,
)
from custom_components.dwd_precipitation.products import RadolanRW
from custom_components.dwd_precipitation.release_grid import ReleaseGrid
from custom_components.dwd_precipitation.save_deadline import SaveDeadline
from custom_components.dwd_precipitation.sensor import HourlyHistorySensor

from tests.entity_ids import OPT_IN_SINCE_2026_10_0, RELEASED_2026_10_0_IDS

from .product_helpers import DWD_DOWN, http_error
from .test_setup_entry import _patched_products

UTC = timezone.utc
HOUR = timedelta(hours=1)
T = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
GRID = ReleaseGrid(RadolanRW.RELEASE_INTERVAL, RadolanRW.RELEASE_OFFSET)
ON = {"hourly_history": True}


def _stored(hass_storage, entry, hours: dict[datetime, float | None]) -> None:
    key = HISTORY_FILE.key(entry.entry_id)
    hass_storage[key] = {
        "version": HISTORY_FILE.version,
        "minor_version": 1,
        "key": key,
        "data": HourlyHistoryState(dict(hours)).as_dict(),
    }


def _rw_file(rain=lambda _t: 0.5, missing=(), error: Exception = DWD_DOWN):
    """A fake RW _fetch_and_parse: ``rain(hour)`` mm, ``error`` for ``missing``."""

    async def fetch(ts: datetime):
        if ts in missing:
            raise error
        meta = ProductMetadata("RW", ts, data_start=ts - HOUR, data_end=ts)
        return {"amount": rain(ts)}, {"amount": meta}

    return AsyncMock(side_effect=fetch)


async def _adopt(rw: RadolanRW, release: datetime, mm: float | None = 0.5) -> None:
    """What the coordinator does for one adopted release, and the fill it starts."""
    await rw._async_on_new_release(release, {"amount": mm}, {})
    history = rw.history
    assert history is not None
    if history._backlog is not None and history._backlog.task is not None:
        await history._backlog.task


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------


def test_the_window_ends_at_the_latest_hour() -> None:
    window = hour_window(GRID, T, 3)
    assert window == [T - 2 * HOUR, T - HOUR, T]


def test_missing_hours_are_the_window_minus_the_held() -> None:
    state = HourlyHistoryState({T: 0.1, T - 2 * HOUR: None})
    assert missing_hours(state, GRID, T, 3) == [T - HOUR]


def test_the_state_round_trips_and_rejects_damage() -> None:
    state = HourlyHistoryState({T: 0.4, T - HOUR: None})
    assert HourlyHistoryState.from_dict(state.as_dict()) == state
    for raw in ({"hours": []}, {"hours": {"x": 1.0}}, {"hours": {T.isoformat(): "1"}}):
        with pytest.raises(ValueError):
            HourlyHistoryState.from_dict(raw)


# ---------------------------------------------------------------------------
# The RW coordinator keeps it
# ---------------------------------------------------------------------------


@pytest.fixture
def make_rw(make_coordinator):
    """Return a factory: an RW coordinator with its history, wired as at setup."""

    def _make(options=None, *, entry=None) -> RadolanRW:
        rw = make_coordinator(RadolanRW, options, entry=entry)
        build_hourly_history(rw.hass, rw.config_entry, rw, SaveDeadline())
        return rw

    return _make


def test_without_the_option_there_is_no_history(make_rw) -> None:
    assert make_rw(ON).history is not None
    assert make_rw().history is None


@pytest.mark.asyncio
async def test_an_adopted_release_is_kept_and_old_hours_dropped(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_hours": 3, "hourly_history_fetch": False})
    for k in range(5):
        await _adopt(rw, T + k * HOUR, mm=float(k))

    assert rw.history.state.hours == {T + 2 * HOUR: 2.0, T + 3 * HOUR: 3.0, T + 4 * HOUR: 4.0}


@pytest.mark.asyncio
async def test_missing_hours_are_fetched_newest_first(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_hours": 4})
    fetch = _rw_file(rain=lambda t: t.hour / 10)
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        await _adopt(rw, T)

    assert [c.args[0] for c in fetch.call_args_list] == [T - HOUR, T - 2 * HOUR, T - 3 * HOUR]
    assert rw.history.state.hours[T - 3 * HOUR] == approx(0.9)


@pytest.mark.asyncio
async def test_only_hours_opendata_keeps_are_fetched(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_hours": 72})
    fetch = _rw_file()
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        await _adopt(rw, T)

    assert [c.args[0] for c in fetch.call_args_list] == [
        T - k * HOUR for k in range(1, RW_KEPT + 1)
    ]


@pytest.mark.asyncio
async def test_an_hour_dwd_does_not_have_does_not_hold_up_the_older_ones(make_rw, caplog) -> None:
    caplog.set_level("INFO")
    rw = make_rw({**ON, "hourly_history_hours": 4})
    fetch = _rw_file(missing={T - 2 * HOUR}, error=http_error(404))
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        await _adopt(rw, T)
        await _adopt(rw, T + HOUR)

    assert set(rw.history.state.hours) == {T + HOUR, T, T - HOUR}  # T-3 left the window
    tried = [c.args[0] for c in fetch.call_args_list]
    assert tried == [T - HOUR, T - 2 * HOUR, T - 3 * HOUR, T - 2 * HOUR]
    infos = [r for r in caplog.records if "hourly precipitation history" in r.message]
    assert len(infos) == 1


@pytest.mark.asyncio
async def test_an_outage_ends_the_round_and_is_retried(make_rw, caplog) -> None:
    rw = make_rw({**ON, "hourly_history_hours": 4})
    fetch = _rw_file(missing={T - 2 * HOUR})
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        await _adopt(rw, T)
        assert set(rw.history.state.hours) == {T, T - HOUR}
        await _adopt(rw, T + HOUR)

    tried = [c.args[0] for c in fetch.call_args_list]
    assert tried == [T - HOUR, T - 2 * HOUR, T - 2 * HOUR]  # retried with the next release
    infos = [r for r in caplog.records if "hourly precipitation history" in r.message]
    assert len(infos) == 1


@pytest.mark.asyncio
async def test_without_the_fetch_option_nothing_is_downloaded(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_fetch": False})
    fetch = _rw_file()
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        await _adopt(rw, T)
        # Hours another sensor fetches are kept all the same.
        await rw.async_fetch_release(T - 5 * HOUR)

    assert [c.args[0] for c in fetch.call_args_list] == [T - 5 * HOUR]
    assert set(rw.history.state.hours) == {T, T - 5 * HOUR}


@pytest.mark.asyncio
async def test_a_held_hour_is_not_downloaded_again(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_fetch": False})
    await _adopt(rw, T, mm=1.2)
    fetch = _rw_file()
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        held = await rw.async_fetch_release(T)

    fetch.assert_not_called()
    assert held.data["amount"] == 1.2
    meta = held.metadata["amount"]
    assert (meta.data_start, meta.data_end) == (T - HOUR, T)


@pytest.mark.asyncio
async def test_no_data_for_the_cell_is_held_as_null(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_fetch": False})
    await _adopt(rw, T, mm=None)
    assert rw.history.state.hours == {T: None}
    assert rw.history.view(T)["hours"] == {T.isoformat(): None}


@pytest.mark.asyncio
async def test_the_history_survives_a_restart(make_rw, make_entry) -> None:
    entry = make_entry(ON)
    before = make_rw(entry=entry)
    with patch.object(RadolanRW, "_fetch_and_parse", new=_rw_file()):
        await _adopt(before, T, mm=0.7)
    await before.history.stored.async_save()  # what unloading the entry does

    after = make_rw(entry=entry)
    fetch = _rw_file()
    with patch.object(RadolanRW, "_fetch_and_parse", new=fetch):
        await _adopt(after, T + HOUR)

    assert after.history.state.hours[T] == 0.7
    # The fill fetches the hours it lacks, but not the one it restored.
    assert T not in [c.args[0] for c in fetch.call_args_list]


@pytest.mark.asyncio
async def test_an_unreadable_store_is_discarded(make_rw, make_entry, hass_storage, caplog) -> None:
    entry = make_entry({**ON, "hourly_history_fetch": False})
    key = HISTORY_FILE.key(entry.entry_id)
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {"hours": [1]}}
    rw = make_rw(entry=entry)
    await _adopt(rw, T)

    assert rw.history.state.hours == {T: 0.5}
    assert any("Discarding the saved hourly" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_the_view_lists_the_held_and_the_missing(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_hours": 3, "hourly_history_fetch": False})
    await _adopt(rw, T - HOUR, mm=0.3)

    # DWD is late with T: it shows as missing, the newest held stays the state.
    view = rw.history.view(T)
    assert view == {
        "hours": {(T - HOUR).isoformat(): 0.3},
        "missing": [(T - 2 * HOUR).isoformat(), T.isoformat()],
        "hours_kept": 3,
    }
    assert rw.history.newest(T) == T - HOUR


# ---------------------------------------------------------------------------
# The entry
# ---------------------------------------------------------------------------


def _history_state(hass: HomeAssistant, entry):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, unique_id_for(entry.entry_id, "radolan_rw_history")
    )
    return entity_id, (hass.states.get(entity_id) if entity_id else None)


@pytest.mark.asyncio
async def test_the_sensor_shows_the_hours(make_entry, hass: HomeAssistant, freezer, hass_storage) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "hourly_history_hours": 3, "hourly_history_fetch": False})
    _stored(hass_storage, entry, {T - HOUR: 0.4})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id, state = _history_state(hass, entry)
    slug = OPT_IN_SINCE_2026_10_0["radolan_rw_history"]
    assert entity_id == f"sensor.home_{slug}"
    assert slug not in RELEASED_2026_10_0_IDS.values()
    assert state.state == T.isoformat()
    assert state.attributes["hours"] == {(T - HOUR).isoformat(): 0.4, T.isoformat(): 3.2}
    assert state.attributes["missing"] == [(T - 2 * HOUR).isoformat()]
    assert state.attributes["hours_kept"] == 3
    entity = er.async_get(hass).async_get(entity_id)
    assert entity.entity_category is not None  # diagnostic
    # A few KB that change every hour: none is recorded.
    assert {"hours", "missing", "hours_kept"} <= HourlyHistorySensor._unrecorded_attributes

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_the_entry_stores_share_one_deadline(make_entry, hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "rain_events": True, "hourly_history_fetch": False})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    data = entry.runtime_data
    assert data.hourly_history.stored._deadline is data.rain_tracker.stored._deadline

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(("fetch", "attached"), [(True, True), (False, False)])
@pytest.mark.asyncio
async def test_rain_events_fill_back_to_rw_only_when_fetching(
    make_entry, hass: HomeAssistant, freezer, fetch: bool, attached: bool
) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "rain_events": True, "hourly_history_fetch": fetch})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    tracker = entry.runtime_data.rain_tracker
    assert (tracker._newest_rw_hour is not None) is attached
    if attached:
        assert tracker._newest_rw_hour() == entry.runtime_data.hourly_history.newest_held() == T

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_turning_it_off_removes_the_sensor_and_the_store(make_entry, hass: HomeAssistant, freezer, hass_storage) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "hourly_history_fetch": False})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert _history_state(hass, entry)[0] is not None

    with _patched_products():
        hass.config_entries.async_update_entry(entry, options={"hourly_history": False})
        await hass.async_block_till_done()

    assert _history_state(hass, entry)[0] is None
    assert HISTORY_FILE.key(entry.entry_id) not in hass_storage

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_removing_the_entry_deletes_the_store(make_entry, hass: HomeAssistant, freezer, hass_storage) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "hourly_history_fetch": False})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert HISTORY_FILE.key(entry.entry_id) not in hass_storage


@pytest.mark.asyncio
async def test_the_totals_backfill_reads_held_hours(make_entry, hass: HomeAssistant, freezer, hass_storage) -> None:
    """A restart three hours late: the history holds two of the missed hours,
    so only the third is downloaded, for the total and the history alike."""
    freezer.move_to("2026-11-17 12:30:00+00:00")
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.home_precipitation_total", "10.0"),
                PrecipitationTotalExtraData(total=10.0, last_release=T - 4 * HOUR).as_dict(),
            )
        ],
    )
    entry = make_entry({**ON, "hourly_history_hours": 6})
    _stored(hass_storage, entry, {T - 3 * HOUR: 1.0, T - 2 * HOUR: 2.0})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        fetched = sorted(c.args[0] for c in RadolanRW._fetch_and_parse.call_args_list)

    # T itself, then each missing hour once: T-1 for the total and the
    # history, T-4 and T-5 for the history only.
    assert fetched == [T - 5 * HOUR, T - 4 * HOUR, T - HOUR, T]
    total = hass.states.get("sensor.home_precipitation_total")
    assert float(total.state) == approx(10.0 + 1.0 + 2.0 + 3.2 + 3.2)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# The rolling totals summed from it
# ---------------------------------------------------------------------------


def _rolling_state(hass: HomeAssistant, entry, hours: int):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, unique_id_for(entry.entry_id, f"radolan_rw_last_{hours}h")
    )
    return entity_id, (hass.states.get(entity_id) if entity_id else None)


@pytest.mark.asyncio
async def test_a_total_needs_every_hour_of_its_window(make_rw) -> None:
    rw = make_rw({**ON, "hourly_history_hours": 6, "hourly_history_fetch": False})
    history = rw.history
    history.stored.state = HourlyHistoryState({T: 1.0, T - HOUR: 0.25, T - 2 * HOUR: None})

    assert history.total(T, 1) == approx(1.0)
    assert history.total(T, 2) == approx(1.25)
    # No data for the cell in one hour, or an hour not held: unknown, not less.
    assert history.total(T, 3) is None
    assert history.total(T - HOUR, 1) == approx(0.25)
    assert history.total(T, 4) is None
    assert history.total(None, 2) is None


@pytest.mark.asyncio
async def test_the_totals_sum_the_hours_ending_at_the_newest(
    make_entry, hass: HomeAssistant, freezer, hass_storage
) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "hourly_history_hours": 6, "hourly_history_fetch": False})
    # With RW's 3.2 mm for the hour ending at T, 2h and 3h are complete.
    _stored(hass_storage, entry, {T - HOUR: 0.4, T - 2 * HOUR: 0.6, T - 4 * HOUR: 1.0})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id, state = _rolling_state(hass, entry, 2)
    slug = OPT_IN_SINCE_2026_10_0["radolan_rw_last_2h"]
    assert entity_id == f"sensor.home_{slug}"
    assert slug not in RELEASED_2026_10_0_IDS.values()
    assert float(state.state) == approx(3.6)
    assert state.attributes["unit_of_measurement"] == "mm"
    assert state.attributes["window_start"] == (T - 2 * HOUR).isoformat()
    assert state.attributes["window_end"] == T.isoformat()
    assert float(_rolling_state(hass, entry, 3)[1].state) == approx(4.2)
    # The hour ending T-3h is missing, so 6h waits for it.
    assert _rolling_state(hass, entry, 6)[1].state == "unknown"
    # Windows longer than the hours kept get no sensor.
    for hours in (9, 12, 36, 48, 72):
        assert _rolling_state(hass, entry, hours)[0] is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_the_totals_go_with_the_history(make_entry, hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "hourly_history_fetch": False})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    # The default 72 hours hold every window.
    for hours in (2, 3, 6, 9, 12, 36, 48, 72):
        assert _rolling_state(hass, entry, hours)[0] is not None, hours

    with _patched_products():
        hass.config_entries.async_update_entry(entry, options={"hourly_history": False})
        await hass.async_block_till_done()

    for hours in (2, 3, 6, 9, 12, 36, 48, 72):
        assert _rolling_state(hass, entry, hours)[0] is None, hours

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_a_filled_hour_completes_a_total_at_once(
    make_entry, hass: HomeAssistant, freezer, hass_storage
) -> None:
    """Hours fetched in the background arrive without an RW update."""
    freezer.move_to("2026-11-17 12:30:00+00:00")
    entry = make_entry({**ON, "hourly_history_hours": 3, "hourly_history_fetch": False})
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert _rolling_state(hass, entry, 2)[1].state == "unknown"

    await entry.runtime_data.coordinators["rw"].history.async_record(T - HOUR, 0.8)
    await hass.async_block_till_done()

    assert float(_rolling_state(hass, entry, 2)[1].state) == approx(4.0)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
