"""StoredState: loading, discarding, writing and deleting a feature's file."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.dwd_precipitation.hourly_history import HISTORY_FILE
from custom_components.dwd_precipitation.rain_events_tracker import RAIN_EVENTS_FILE
from custom_components.dwd_precipitation.save_deadline import (
    IDLE_SAVE_DELAY,
    SaveDeadline,
)
from custom_components.dwd_precipitation.stored_state import (
    SOON,
    StateFile,
    StoredState,
)


@dataclass
class _Count:
    n: int = 0

    def as_dict(self):
        return {"n": self.n}


FILE = StateFile(
    "count",
    version=1,
    empty=_Count,
    parse=lambda raw: _Count(int(raw["n"])),
    discarded="Discarding the count (%s)",
)


@pytest.fixture
def make_stored(hass, make_entry, hass_storage):
    """Return a factory: a StoredState whose file holds ``data`` (None: no file)."""

    def _make(data=None, *, version=1, entry=None) -> StoredState[_Count]:
        entry = entry or make_entry()
        if data is not None:
            key = FILE.key(entry.entry_id)
            hass_storage[key] = {
                "version": version, "minor_version": 1, "key": key, "data": data,
            }
        stored = StoredState(hass, entry, FILE, SaveDeadline())
        stored.entry = entry
        return stored

    return _make


def _written(hass_storage, stored):
    found = hass_storage.get(FILE.key(stored.entry.entry_id))
    return None if found is None else found["data"]


def test_the_files_users_have_keep_their_names_and_versions() -> None:
    """Changing either abandons what is stored, so it needs a migration."""
    assert (HISTORY_FILE.key("e"), HISTORY_FILE.version) == (
        "dwd_precipitation.e.hourly_history", 1,
    )
    assert (RAIN_EVENTS_FILE.key("e"), RAIN_EVENTS_FILE.version) == (
        "dwd_precipitation.e.rain_events", 1,
    )


@pytest.mark.asyncio
async def test_it_is_loaded_once_for_callers_at_the_same_time(make_stored) -> None:
    stored = make_stored({"n": 3})
    with patch.object(stored.store, "async_load", wraps=stored.store.async_load) as load:
        first, second = await asyncio.gather(stored.async_get(), stored.async_get())
    assert first is second is stored.state
    assert first.n == 3
    load.assert_called_once()


@pytest.mark.asyncio
async def test_without_a_file_it_starts_empty(make_stored, caplog) -> None:
    assert (await make_stored().async_get()).n == 0
    assert "Discarding" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("data", "version"), [({"n": "x"}, 1), ({"m": 1}, 1), ({"n": 1}, 2)])
async def test_an_unreadable_file_is_discarded_with_a_warning(
    make_stored, caplog, data, version
) -> None:
    stored = make_stored(data, version=version)
    assert (await stored.async_get()).n == 0
    await stored.async_get()
    assert caplog.text.count("Discarding the count") == 1


@pytest.mark.asyncio
async def test_nothing_is_written_before_it_was_loaded(make_stored, hass_storage) -> None:
    stored = make_stored({"n": 3})
    stored.save_idle()
    stored.save_soon()
    await stored.async_save()
    assert _written(hass_storage, stored) == {"n": 3}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("save", "delay"),
    [("save_soon", timedelta(seconds=SOON)), ("save_idle", IDLE_SAVE_DELAY)],
)
async def test_a_delayed_save_writes_the_state_of_that_moment(
    make_stored, hass: HomeAssistant, hass_storage, freezer, save, delay
) -> None:
    stored = make_stored()
    state = await stored.async_get()
    getattr(stored, save)()
    state.n = 7  # changed after the save was requested

    freezer.tick(delay - timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _written(hass_storage, stored) is None

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _written(hass_storage, stored) == {"n": 7}


@pytest.mark.asyncio
async def test_removing_deletes_the_file(make_stored, hass, hass_storage) -> None:
    stored = make_stored({"n": 3})
    await FILE.async_remove(hass, stored.entry.entry_id)
    assert _written(hass_storage, stored) is None
