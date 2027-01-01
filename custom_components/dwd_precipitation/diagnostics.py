"""Diagnostics for DWD Precipitation: what a bug report needs, without the location.

Home Assistant offers the download in the entry's menu (Settings → Devices &
services → DWD Precipitation → ⋮ → Download diagnostics). It holds, per
product, the release read and the one due, the staleness deadline, whether
the value is shown, the retry ramp, the last error and whether the cell had
data; the entry's options; and the counts of the hourly history and the rain
warnings. The location's name and coordinates are redacted, and so are the
rain warnings' names: they say where and how someone lives.

"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_COORDS
from .coordinator import BaseProductUpdateCoordinator
from .options import rain_warning_subentries
from .radar.isotime import iso

# Everything that names or places the location.
TO_REDACT = {CONF_COORDS, CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME, "title"}


def _product(coordinator: BaseProductUpdateCoordinator, now: datetime) -> dict[str, Any]:
    """Return one product's state: its releases, deadline, retries and last error."""
    error = coordinator.last_exception
    schedule = coordinator.schedule
    return {
        "label": coordinator.PRODUCT_LABEL,
        "release": iso(coordinator.curr_release),
        "release_due": iso(schedule.latest_due(now)),
        "release_delay_s": int(schedule.delay.total_seconds()),
        "stale_deadline": (
            iso(schedule.stale_at(coordinator.curr_release))
            if coordinator.curr_release is not None
            else None
        ),
        "data_is_reportable": coordinator.data_is_reportable,
        "last_update_success": coordinator.last_update_success,
        "consecutive_failures": coordinator._fast_poll_failures,
        "last_error": f"{type(error).__name__}: {error}" if error is not None else None,
        # False: the newest release had no data for the cell (a radar outage,
        # or a location the product does not cover). None before the first.
        "cell_has_data": coordinator._has_data,
        "radars": len(coordinator._radars) if coordinator._radars else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of one location (config entry)."""
    runtime = entry.runtime_data
    now = dt_util.utcnow()
    rw = runtime.coordinators.get("rw")
    history = runtime.hourly_history
    history_info: dict[str, Any] | None = None
    if history is not None and rw is not None:
        view = history.view(rw.schedule.latest_due(now))
        history_info = {
            "hours_kept": view["hours_kept"],
            "hours_held": len(view["hours"]),
            "hours_missing": len(view["missing"]),
        }
    return {
        "entry": async_redact_data(
            {
                "version": entry.version,
                "minor_version": entry.minor_version,
                "title": entry.title,
                "data": dict(entry.data),
            },
            TO_REDACT,
        ),
        "options": asdict(runtime.options),
        "products": {
            key: _product(coordinator, now)
            for key, coordinator in runtime.coordinators.items()
        },
        "hourly_history": history_info,
        "rain_warnings": [
            dict(subentry.data) for subentry in rain_warning_subentries(entry)
        ],
        "default_rain_warning": runtime.default_warning is not None,
    }
