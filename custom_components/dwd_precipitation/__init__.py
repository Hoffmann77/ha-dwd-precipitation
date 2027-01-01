"""The DWD Precipitation integration."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .coordinator import BaseProductUpdateCoordinator
from .options import DwdOptions, rain_warning_rule, rain_warning_subentries
from .radar.rain_warning import RainWarning
from .utils import DownloadCache
from .const import CONF_DRY_STREAK_SOURCE, LEGACY_DRY_STREAK_SOURCE, PLATFORMS
from .hourly_history import HISTORY_FILE, HourlyHistory, build_hourly_history
from .rain_events_tracker import (
    RAIN_EVENTS_FILE,
    RainEventsTracker,
    build_rain_tracker,
)
from .save_deadline import SaveDeadline
from .products import (
    RadvorRS,
    RadvorRV,
    HymecNG,
    RadolanRW,
    RadolanRW10,
    RadolanSF,
    RadolanSFLastYesterday,
    WholeFileProduct,
)

PRODUCT_CLASSES: tuple[type[BaseProductUpdateCoordinator], ...] = (
    RadvorRS,
    RadvorRV,
    HymecNG,
    RadolanRW,
    RadolanRW10,
    RadolanSF,
    RadolanSFLastYesterday,
)

_LOGGER = logging.getLogger(__name__)

# How long a shared download is kept: two products fetch the same release
# within their fetch jitter (<= 30 s) of each other; a few minutes also
# covers one of them retrying after a 404. RADOLAN files are ~30 KB.
SHARED_DOWNLOAD_TTL = timedelta(minutes=5)

# How long setup waits for the first download of every product. Home Assistant's
# startup waits for setup, so this is the most DWD can hold it up. Enough for
# a normal connection, where every sensor then starts with a value, and below
# the 10 s at which Home Assistant warns that an integration is slow (ADR 0016).
FIRST_REFRESH_WAIT = timedelta(seconds=8)

type DwdConfigEntry = ConfigEntry[DwdRuntimeData]


@dataclass
class DwdRuntimeData:
    """Runtime data definition."""

    coordinators: dict[str, BaseProductUpdateCoordinator]
    options: DwdOptions
    # Both None when the entry's options and rain warnings do not use them.
    hourly_history: HourlyHistory | None = None
    rain_tracker: RainEventsTracker | None = None
    # One per rain-warning subentry, by subentry id: the memory its two
    # entities share (see RainWarning).
    rain_warnings: dict[str, RainWarning] = field(default_factory=dict)


def _product[P: BaseProductUpdateCoordinator](
    coordinators: dict[str, BaseProductUpdateCoordinator], cls: type[P]
) -> P:
    """Return the entry's coordinator of product ``cls``, typed as such."""
    return cast(P, coordinators[cls.PRODUCT_KEY])


def _labels(coordinators: list[BaseProductUpdateCoordinator]) -> str:
    """Return the products' names for a log message."""
    return ", ".join(sorted(c.PRODUCT_LABEL or c.PRODUCT_KEY for c in coordinators))


async def async_setup_entry(hass: HomeAssistant, entry: DwdConfigEntry) -> bool:
    """Set up DWD Precipitation from a config entry.

    Builds one coordinator per DWD product the entry's options need, fetches
    every product once in parallel, and registers each product's release
    schedule, so later fetches happen when DWD publishes. A download that takes
    longer than FIRST_REFRESH_WAIT goes on in the background. The entry fails
    to load (ConfigEntryNotReady, which Home Assistant retries) only if no
    product could be fetched at all; a single failing product just leaves its
    own sensors unavailable while it keeps retrying. Finally the sensor and binary
    sensor platforms are set up on the coordinators, with the two entities of
    every rain-warning subentry.

    """
    client = async_get_clientsession(hass)

    lat = entry.data["latitude"]
    lon = entry.data["longitude"]

    # Products that exist for one option are only built when it is in use, so
    # an entry never fetches what none of its entities show.
    options = DwdOptions.from_options(entry.options)
    product_coordinators: list[BaseProductUpdateCoordinator] = [
        cls(hass, entry, client, lat, lon)
        for cls in PRODUCT_CLASSES
        if cls.is_needed(options)
    ]
    # Products that read the same files share one download of each.
    downloads = DownloadCache(SHARED_DOWNLOAD_TTL.total_seconds())
    for coordinator in product_coordinators:
        if isinstance(coordinator, WholeFileProduct):
            coordinator.download_cache = downloads
    # What follows products across releases, built once every product exists and
    # before the first refresh. Their stores write idle data together.
    by_key = {c.PRODUCT_KEY: c for c in product_coordinators}
    save_deadline = SaveDeadline()
    history = build_hourly_history(
        hass, entry, _product(by_key, RadolanRW), save_deadline
    )
    tracker = build_rain_tracker(
        hass,
        entry,
        _product(by_key, RadvorRV),
        _product(by_key, HymecNG),
        history,
        save_deadline,
    )

    # Refresh every product concurrently. async_refresh() records a failure on
    # the coordinator instead of raising, so one dead product cannot veto the
    # whole entry — each failed coordinator keeps its own fast-poll retry ramp
    # running and its entities simply start out unavailable. Only a clean sweep
    # of failures means the entry itself is not ready.
    #
    # A slow download must not hold up Home Assistant's startup, so the wait is
    # limited. What is still running then is not cancelled: it goes on as a task
    # of the entry, and its entities get their values when it is done, like with
    # any later release.
    refreshes = {
        entry.async_create_background_task(
            hass, coordinator.async_refresh(), f"{coordinator.name} first refresh"
        ): coordinator
        for coordinator in product_coordinators
    }
    _, running = await asyncio.wait(
        refreshes, timeout=FIRST_REFRESH_WAIT.total_seconds()
    )
    late = [refreshes[task] for task in running]

    if late:
        _LOGGER.info(
            "Started while still downloading the DWD %s product(s), so that "
            "Home Assistant's startup does not wait for them. Their sensors "
            "show values as soon as the download is done",
            _labels(late),
        )

    failed = [
        c for c in product_coordinators if c not in late and not c.last_update_success
    ]

    if len(failed) == len(product_coordinators):
        raise ConfigEntryNotReady(
            "No data could be fetched from DWD OpenData. Either this Home "
            "Assistant has no internet access right now, or DWD OpenData is "
            "down; setup will be retried automatically."
        )

    if failed:
        _LOGGER.warning(
            "Started without the DWD %s product(s): DWD OpenData did not serve "
            "them just now. Every other product is working, and the missing "
            "ones are retried automatically in the background; no action is "
            "needed unless their sensors stay unavailable",
            _labels(failed),
        )

    for coordinator in product_coordinators:
        coordinator.async_track_releases()

    if tracker is None:
        # Neither the option nor a rain warning uses it any more: drop what the
        # tracker stored, so using it again starts clean rather than from a
        # state days out of date.
        await RAIN_EVENTS_FILE.async_remove(hass, entry.entry_id)
    if history is None:
        # Likewise the hourly history: turning it on again starts clean.
        await HISTORY_FILE.async_remove(hass, entry.entry_id)

    entry.runtime_data = DwdRuntimeData(
        by_key,
        options,
        hourly_history=history,
        rain_tracker=tracker,
        rain_warnings={
            subentry.subentry_id: RainWarning(rain_warning_rule(subentry.data))
            for subentry in rain_warning_subentries(entry)
        },
    )
    entry.async_on_unload(entry.add_update_listener(update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate an older config entry to the current version.

    Home Assistant calls this before setup whenever an entry's stored version
    is older than ConfigFlow.VERSION / MINOR_VERSION. Entries from before
    version 1.2 get the dry-streak source they have always counted (RS) written
    into their options, so an upgrade does not change their sensor. Entries
    from a newer major version are refused, since this version cannot know
    their format.

    """
    if entry.version > 1:
        # Written by a newer major version; HA refuses to load it either way.
        return False

    if entry.minor_version < 2:
        # 1.2 added the dry-streak source. Pin entries that predate it to the
        # product they have always counted, so an upgrade changes nothing.
        options = {**entry.options}
        options.setdefault(CONF_DRY_STREAK_SOURCE, LEGACY_DRY_STREAK_SOURCE)
        hass.config_entries.async_update_entry(
            entry, options=options, minor_version=2
        )

    return True


async def update_listener(hass: HomeAssistant, entry: DwdConfigEntry) -> None:
    """Reload the entry when its options or its rain warnings change.

    Registered at setup; Home Assistant calls it after the options form is
    saved, and after a rain-warning subentry is added, reconfigured or
    deleted. Coordinators and entities read the options and subentries once,
    when they are built (DwdOptions is a snapshot), so a reload is how a
    change takes effect. A deleted subentry's entities are removed by Home
    Assistant itself.

    """
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DwdConfigEntry) -> bool:
    """Unload a config entry.

    Called when the entry is disabled, deleted or reloaded. Removes the sensor
    platforms; the coordinators cancel their timers, and the rain-events
    tracker and the hourly history save their state, through callbacks they
    registered with the entry, so nothing needs doing here for them.

    """
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete what the entry stored when it is removed.

    Called once, after the user deletes the entry. The rain-events tracker and
    the hourly history keep files of their own (one each per entry); the
    totals and the dry streak live in Home Assistant's restore state, which
    goes with the entities. Deleting the files here means a removed entry
    leaves nothing behind.

    """
    await RAIN_EVENTS_FILE.async_remove(hass, entry.entry_id)
    await HISTORY_FILE.async_remove(hass, entry.entry_id)
