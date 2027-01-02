"""Setup does not wait for a slow DWD download (issue #163)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from homeassistant import setup as ha_setup
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

import custom_components.dwd_precipitation as integration
from custom_components.dwd_precipitation import PRODUCT_CLASSES
from custom_components.dwd_precipitation.coordinator import ProductMetadata
from custom_components.dwd_precipitation.products import RadolanSF, RadvorRV

from .test_setup_entry import (
    WORKING_PRODUCTS,
    _dry_streak_sensor,
    _patched_products,
    _state_for,
)


class _SlowDownload:
    """A product's download that takes until ``finish()``."""

    def __init__(self, cls, payload=None) -> None:
        self.cls = cls
        self.payload = payload or WORKING_PRODUCTS[cls]
        self.started = 0
        self.cancelled = 0
        self._done = asyncio.Event()

    async def fetch(self, _coordinator, _release):
        self.started += 1
        try:
            await self._done.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return self.payload

    async def finish(self, hass: HomeAssistant) -> None:
        self._done.set()
        await hass.async_block_till_done(wait_background_tasks=True)


@contextmanager
def _slow(download: _SlowDownload, **failures: Exception):
    """Serve every product at once, except that ``download``'s takes its time."""

    async def fetch(self, release):
        return await download.fetch(self, release)

    with (
        _patched_products(**failures),
        patch.object(download.cls, "_fetch_and_parse", new=fetch),
        patch.object(integration, "FIRST_REFRESH_WAIT", timedelta(seconds=0.05)),
    ):
        yield


def test_the_wait_stays_below_home_assistants_slow_setup_warning() -> None:
    assert integration.FIRST_REFRESH_WAIT == timedelta(seconds=8)
    assert integration.FIRST_REFRESH_WAIT.total_seconds() < ha_setup.SLOW_SETUP_WARNING


@pytest.mark.asyncio
async def test_a_slow_product_arrives_after_setup(
    make_entry, hass: HomeAssistant, caplog
) -> None:
    """Setup goes on without it, and its one download is not started again."""
    caplog.set_level("INFO")
    entry = make_entry()
    slow = _SlowDownload(RadvorRV)
    with _slow(slow):
        assert await hass.config_entries.async_setup(entry.entry_id)

        assert entry.state is ConfigEntryState.LOADED
        assert float(_state_for(hass, entry, "radolan_rw").state) == 3.2
        assert _state_for(hass, entry, "radvor_rv_intensity_000").state == "unavailable"
        assert "still downloading the DWD RV precipitation forecast" in caplog.text
        # Slow is not failed: nothing for the user to worry about.
        assert "Started without" not in caplog.text

        await slow.finish(hass)
        assert float(_state_for(hass, entry, "radvor_rv_intensity_000").state) == 2.4
    assert slow.started == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_a_slow_product_keeps_the_entry_from_failing(
    make_entry, hass: HomeAssistant
) -> None:
    """Every other product failed, but one may still come: not "not ready"."""
    entry = make_entry()
    slow = _SlowDownload(RadvorRV)
    others = {
        cls.PRODUCT_KEY: OSError("down") for cls in PRODUCT_CLASSES if cls is not RadvorRV
    }
    with _slow(slow, **others):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await slow.finish(hass)
        assert float(_state_for(hass, entry, "radvor_rv_intensity_000").state) == 2.4
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_unloading_cancels_a_download_still_running(
    make_entry, hass: HomeAssistant
) -> None:
    entry = make_entry()
    slow = _SlowDownload(RadvorRV)
    with _slow(slow):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert slow.cancelled == 1


@pytest.mark.asyncio
async def test_rain_events_get_the_view_of_a_late_rv(make_entry, hass: HomeAssistant) -> None:
    """The tracker listens before the first refresh, however long that takes."""
    from custom_components.dwd_precipitation.rain_events_tracker import RainEventsTracker

    from .test_setup_entry import RAIN_VIEW

    async def track(_self, _release, _metadata):
        return RAIN_VIEW

    entry = make_entry({"rain_events": True})
    slow = _SlowDownload(RadvorRV, ({**WORKING_PRODUCTS[RadvorRV][0]}, WORKING_PRODUCTS[RadvorRV][1]))
    with _slow(slow), patch.object(RainEventsTracker, "async_track", new=track):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert _state_for(hass, entry, "radvor_rv_rain_events").state == "unavailable"
        await slow.finish(hass)
        assert _state_for(hass, entry, "radvor_rv_rain_events").state == "upcoming"
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_a_new_installs_dry_streak_uses_an_sf_that_arrives_late(
    make_entry, hass: HomeAssistant
) -> None:
    # Not on a frozen clock: that would stop the event loop's timer as well.
    end = datetime.now(timezone.utc) - timedelta(minutes=45)
    day_ago = end - timedelta(hours=24)
    slow = _SlowDownload(
        RadolanSF,
        ({"amount": 0.2}, {"amount": ProductMetadata("SF", end, data_start=day_ago, data_end=end)}),
    )
    entry = make_entry({"precipitation_reset_threshold": 30.0})
    with _slow(slow):
        assert await hass.config_entries.async_setup(entry.entry_id)
        sensor = _dry_streak_sensor(hass)
        assert sensor.extra_restore_state_data.dry_since > day_ago
        await slow.finish(hass)
        assert sensor.extra_restore_state_data.dry_since == day_ago
        assert float(hass.states.get(sensor.entity_id).state) >= 1.0
        assert await hass.config_entries.async_unload(entry.entry_id)
