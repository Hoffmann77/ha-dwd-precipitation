"""The entry's diagnostics: product state for a bug report, never the location."""

from __future__ import annotations

import json

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from tests.integration.conftest import LAT, LON
from tests.integration.test_rain_warning import LAUNDRY, _warning
from tests.integration.test_setup_entry import _patched_products


async def _diagnostics(hass: HomeAssistant, hass_client, entry) -> dict:
    with _patched_products():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return await get_diagnostics_for_config_entry(hass, hass_client, entry)


@pytest.mark.asyncio
async def test_every_product_reports_its_release_and_health(
    make_entry, hass: HomeAssistant, hass_client
) -> None:
    entry = make_entry()
    diag = await _diagnostics(hass, hass_client, entry)

    assert set(diag["products"]) == set(entry.runtime_data.coordinators)
    for key, product in diag["products"].items():
        coordinator = entry.runtime_data.coordinators[key]
        assert product["release"] == coordinator.curr_release.isoformat(), key
        assert product["data_is_reportable"] is True, key
        assert product["last_update_success"] is True, key
        assert product["consecutive_failures"] == 0, key
        assert product["last_error"] is None, key
        assert product["release_delay_s"] == int(coordinator.schedule.delay.total_seconds())
    assert diag["options"]["precipitation_threshold"] == 0.0
    assert diag["hourly_history"] is None
    assert diag["rain_warnings"] == []


@pytest.mark.asyncio
async def test_the_location_is_redacted(make_entry, hass: HomeAssistant, hass_client) -> None:
    """No name, no coordinates, no warning names: they say where someone lives."""
    entry = make_entry(subentries_data=[_warning(LAUNDRY, "Laundry", min_mm=2.0)])
    diag = await _diagnostics(hass, hass_client, entry)

    assert diag["entry"]["title"] == "**REDACTED**"
    assert diag["entry"]["data"] == {
        "name": "**REDACTED**",
        "latitude": "**REDACTED**",
        "longitude": "**REDACTED**",
    }
    assert diag["rain_warnings"] == [{"lead_time": 30, "combine": "any", "min_mm": 2.0}]
    text = json.dumps(diag)
    for secret in ("Home", "Laundry", str(LAT), str(LON)):
        assert secret not in text, secret


@pytest.mark.asyncio
async def test_the_hourly_history_reports_its_counts(
    make_entry, hass: HomeAssistant, hass_client
) -> None:
    entry = make_entry({"hourly_history": True, "hourly_history_fetch": False})
    diag = await _diagnostics(hass, hass_client, entry)

    history = diag["hourly_history"]
    assert history["hours_kept"] == 72
    assert history["hours_held"] + history["hours_missing"] == 72
