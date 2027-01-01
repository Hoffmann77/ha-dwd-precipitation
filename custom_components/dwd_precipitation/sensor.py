"""Sensor entities for the DWD Precipitation integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfPrecipitationDepth,
    UnitOfTime,
    UnitOfVolumetricFlux,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .const import (
    KEY_AMOUNT,
    KEY_LAST_60,
    KEY_NEXT_60,
    KEY_NEXT_60_120,
    KEY_NEXT_120,
    KEY_PRECIPITATION_TYPE,
    KEY_RAIN_EVENTS,
    RW_KEPT,
    RW_SLIDING_KEY,
    START_END_MODE_DURATION,
    PRECIP_TYPE_OPTIONS,
    DOMAIN,
)
from .coordinator import BaseProductUpdateCoordinator, ProductMetadata
from .dry_streak import (
    DryStreak,
    DryStreakExtraData,
    amount_reading,
)
from .entity import (
    DwdCoordinatorEntity,
    DwdEntityDescriptionMixin,
    RainWarningEntity,
    unique_id_for,
)
from .hourly_history import HourlyHistory
from .options import rain_warning_subentries
from .radar.isotime import iso
from .radar.rain_events import NO_EVENT, ONGOING, UPCOMING, VIEW_KEYS, overall_status
from .radar import rain_warning
from .precipitation_total import (
    PrecipitationTotalExtraData,
    RunningTotal,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PrecipitationSensorEntityDescription(
    SensorEntityDescription, DwdEntityDescriptionMixin
):
    """Provide a description for a precipitation sensor."""


# What every amount (mm) and every intensity (mm/h) sensor shares.
# Spread into descriptions; each value goes to a differently typed field.
_MM: dict[str, Any] = dict(
    native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
    device_class=SensorDeviceClass.PRECIPITATION,
    suggested_display_precision=1,
    state_class=SensorStateClass.MEASUREMENT,
)
_MM_TOTAL: dict[str, Any] = _MM | dict(state_class=SensorStateClass.TOTAL_INCREASING)
_MMH: dict[str, Any] = dict(
    native_unit_of_measurement=UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR,
    device_class=SensorDeviceClass.PRECIPITATION_INTENSITY,
    suggested_display_precision=1,
    state_class=SensorStateClass.MEASUREMENT,
)


# The gauge-adjusted analyses. RW's is a clock hour, so it is the "previous
# hour" rather than a "last 60 min": that name belongs to RS's rolling hour,
# a sliding window like every other "last"/"next" one.
RADOLAN_SENSORS = (
    PrecipitationSensorEntityDescription(
        key="radolan_rw",
        translation_key="precipitation_previous_hour",
        **_MM,
        product_key="rw",
        sub_key=KEY_AMOUNT,
    ),
    PrecipitationSensorEntityDescription(
        key="radolan_sf",
        translation_key="precipitation_last_24h",
        **_MM,
        product_key="sf",
        sub_key=KEY_AMOUNT,
    ),
    PrecipitationSensorEntityDescription(
        key="radolan_sf_yesterday",
        translation_key="precipitation_yesterday",
        **_MM,
        product_key="sf_2350",
        sub_key=KEY_AMOUNT,
    ),
)


@dataclass(frozen=True, kw_only=True)
class PrecipitationTotalEntityDescription(SensorEntityDescription):
    """Provide a description for a cumulative precipitation total."""

    product_key: str
    # How many releases before the current one OpenData still keeps, i.e. how
    # far back a missed one can be fetched (see missed_releases).
    max_backfill: int


# Two totals over the same rain: RW counts each hour as soon as it is analysed,
# sf_2350 counts each day once, the morning after. They are separate entities
# rather than one with a source option so that switching never makes a
# TOTAL_INCREASING sensor jump.
TOTAL_SENSORS = (
    PrecipitationTotalEntityDescription(
        key="radolan_rw_total",
        translation_key="precipitation_total",
        **_MM_TOTAL,
        product_key="rw",
        max_backfill=RW_KEPT,
    ),
    PrecipitationTotalEntityDescription(
        key="radolan_sf_yesterday_total",
        translation_key="precipitation_total_daily",
        # Precipitation total is the one to use; this one puts every day's
        # rain under the next day in HA's statistics. Only applies when the
        # entity is first registered, so installs that have it keep it on.
        entity_registry_enabled_default=False,
        **_MM_TOTAL,
        product_key="sf_2350",
        # DWD keeps 48 SF files, one an hour: two of them are 23:50 runs, the
        # current one and the one before it.
        max_backfill=1,
    ),
)


# The RW hours the entry keeps, for blueprints (see hourly_history.py). Its
# attributes are a few KB, so none is recorded; the state changes hourly.
HOURLY_HISTORY_SENSOR = SensorEntityDescription(
    key="radolan_rw_history",
    translation_key="hourly_precipitation_history",
    icon="mdi:chart-bar",
    device_class=SensorDeviceClass.TIMESTAMP,
    entity_category=EntityCategory.DIAGNOSTIC,
)


RADVOR_SENSORS = (
    PrecipitationSensorEntityDescription(
        key="radvor_rs_000",
        translation_key="precipitation_last_60_min",
        **_MM,
        product_key="rs",
        sub_key=KEY_LAST_60,
    ),
    PrecipitationSensorEntityDescription(
        key="radvor_rs_060",
        translation_key="precipitation_next_60_min",
        **_MM,
        product_key="rs",
        sub_key=KEY_NEXT_60,
    ),
    PrecipitationSensorEntityDescription(
        key="radvor_rs_120",
        translation_key="precipitation_next_60_120_min",
        **_MM,
        product_key="rs",
        sub_key=KEY_NEXT_60_120,
    ),
    PrecipitationSensorEntityDescription(
        key="radvor_rs_000_120",
        translation_key="precipitation_next_120_min",
        **_MM,
        product_key="rs",
        sub_key=KEY_NEXT_120,
    ),
)


def _peak_hour_attrs(meta: ProductMetadata) -> dict[str, Any]:
    """Return the peak window and the rolling-hour series behind it.

    The attributes of "Peak hourly precipitation next 120 min", always shown:
    ``window_start``/``window_end`` give the hour the peak covers (None on a
    dry forecast), ``forecast_rolling_1h`` the hourly totals it was picked
    from.

    """
    return {
        "window_start": meta.data_start,
        "window_end": meta.data_end,
        "forecast_rolling_1h": meta.rolling_1h,
    }


# RV sensors whose shape does not depend on the start/end display mode: the
# current intensity, the three peak-intensity sensors and the peak hour.
RADVOR_RV_SENSORS = (
    PrecipitationSensorEntityDescription(
        key="radvor_rv_intensity_000",
        translation_key="precipitation_intensity_now",
        **_MMH,
        product_key="rv",
        sub_key="intensity_000",
        # "Now" is the latest analysis, the 5 minutes ending at the release
        # time; the window and the unscaled amount say so.
        attrs_fn=lambda d: {"amount_5min": d["amount_000"]},
        metadata_attrs_fn=lambda meta: {
            "window_start": meta.data_start,
            "window_end": meta.data_end,
        },
    ),
    PrecipitationSensorEntityDescription(
        key="radvor_rv_max_intensity_060",
        translation_key="peak_intensity_next_60_min",
        **_MMH,
        product_key="rv",
        sub_key="max_060",
    ),
    PrecipitationSensorEntityDescription(
        key="radvor_rv_max_intensity_120",
        translation_key="peak_intensity_next_60_120_min",
        **_MMH,
        product_key="rv",
        sub_key="max_120",
    ),
    PrecipitationSensorEntityDescription(
        key="radvor_rv_max_intensity_000_120",
        translation_key="peak_intensity_next_120_min",
        **_MMH,
        product_key="rv",
        sub_key="max_000_120",
    ),
    # Summed from RV's 5-minute steps, which match RS's rolling hours. The
    # key keeps its product-neutral name from when RS fed it with the full
    # rolling series option on.
    PrecipitationSensorEntityDescription(
        key="radvor_peak_1h_120",
        translation_key="peak_hourly_precipitation_next_120_min",
        **_MM,
        product_key="rv",
        sub_key="peak_1h",
        metadata_attrs_fn=_peak_hour_attrs,
    ),
)


HYMECNG_SENSORS = (
    PrecipitationSensorEntityDescription(
        key="hymecng_precipitation_type",
        translation_key="precipitation_type_now",
        icon="mdi:weather-snowy-rainy",
        device_class=SensorDeviceClass.ENUM,
        options=PRECIP_TYPE_OPTIONS,
        product_key="hymecng",
        sub_key=KEY_PRECIPITATION_TYPE,
    ),
)


# The rain-event tracker's view, for blueprints. Its state is the status of
# the nearest event; the view itself (schema 1) is the attributes.
RAIN_EVENTS_SENSOR = SensorEntityDescription(
    key="radvor_rv_rain_events",
    translation_key="rain_events",
    icon="mdi:weather-pouring",
    device_class=SensorDeviceClass.ENUM,
    options=[NO_EVENT, UPCOMING, ONGOING],
)


# A rain warning's status, one per rain-warning subentry: dry, soon or rain,
# with the event it is about as attributes. Its unique-id suffix is
# "<subentry_id>_rain_warning_status".
RAIN_WARNING_STATUS_SENSOR = SensorEntityDescription(
    key="rain_warning_status",
    translation_key="rain_warning_status",
    icon="mdi:umbrella",
    device_class=SensorDeviceClass.ENUM,
    options=rain_warning.STATES,
)


def _rv_timing_sensors(
    mode: str,
) -> tuple[PrecipitationSensorEntityDescription, ...]:
    """Return the start/end sensors for the configured display mode.

    ``mode`` is the start_end_mode option: timestamps (the default), with the
    minutes until as an attribute, or minutes from now, with the time as an
    attribute. The keys are the same in both modes, so switching keeps the
    entities and their ids.

    """
    if mode == START_END_MODE_DURATION:
        return (
            PrecipitationSensorEntityDescription(
                key="radvor_rv_precipitation_start",
                translation_key="precipitation_start",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                device_class=SensorDeviceClass.DURATION,
                state_class=SensorStateClass.MEASUREMENT,
                product_key="rv",
                sub_key="start_in",
                attrs_fn=lambda d: {"at": d["start_at"]},
            ),
            PrecipitationSensorEntityDescription(
                key="radvor_rv_precipitation_end",
                translation_key="precipitation_end",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                device_class=SensorDeviceClass.DURATION,
                state_class=SensorStateClass.MEASUREMENT,
                product_key="rv",
                sub_key="end_in",
                attrs_fn=lambda d: {"at": d["end_at"]},
            ),
        )

    # Default: absolute timestamp, with the minutes-until value as an attribute.
    return (
        PrecipitationSensorEntityDescription(
            key="radvor_rv_precipitation_start",
            translation_key="precipitation_start",
            device_class=SensorDeviceClass.TIMESTAMP,
            product_key="rv",
            sub_key="start_at",
            attrs_fn=lambda d: {"minutes_until": d["start_in"]},
        ),
        PrecipitationSensorEntityDescription(
            key="radvor_rv_precipitation_end",
            translation_key="precipitation_end",
            device_class=SensorDeviceClass.TIMESTAMP,
            product_key="rv",
            sub_key="end_at",
            attrs_fn=lambda d: {"minutes_until": d["end_in"]},
        ),
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entry's sensors from its coordinators and options.

    Home Assistant calls this once per entry after the integration's setup.
    Most sensors are descriptions on one product's coordinator. The totals, the
    rain events and the hourly history (each only with its option; otherwise
    the entity is removed from the registry), the dry streak (bound to the product its option picks) and
    the status of every rain warning (added to its subentry) have their own
    classes.

    """
    coordinators = entry.runtime_data.coordinators
    options = entry.runtime_data.options

    entity_descriptions = (
        RADVOR_SENSORS
        + RADVOR_RV_SENSORS
        + _rv_timing_sensors(options.start_end_mode)
        + HYMECNG_SENSORS
        + RADOLAN_SENSORS
    )

    entities: list[SensorEntity] = [
        PrecipitationSensorEntity(
            coordinators[entity_description.product_key],
            entity_description,
        )
        for entity_description in entity_descriptions
    ]
    entities.extend(
        PrecipitationTotalSensor(coordinators[description.product_key], description)
        for description in TOTAL_SENSORS
    )
    # Rain events are opt-in. With the option off there is no tracker, so the
    # entity goes too, rather than lingering as "no longer provided".
    if options.rain_events:
        entities.append(RainEventsSensor(coordinators["rv"], RAIN_EVENTS_SENSOR))
    else:
        registry = er.async_get(hass)
        if entity_id := registry.async_get_entity_id(
            "sensor", DOMAIN, unique_id_for(entry.entry_id, RAIN_EVENTS_SENSOR.key)
        ):
            registry.async_remove(entity_id)

    # The hourly history is opt-in too, and goes with its option likewise.
    if (history := entry.runtime_data.hourly_history) is not None:
        entities.append(HourlyHistorySensor(coordinators["rw"], history))
    else:
        registry = er.async_get(hass)
        if entity_id := registry.async_get_entity_id(
            "sensor", DOMAIN, unique_id_for(entry.entry_id, HOURLY_HISTORY_SENSOR.key)
        ):
            registry.async_remove(entity_id)

    # Changing the source reloads the entry, so binding once at setup is enough.
    # The unique id does not depend on it, so the entity and its persisted
    # dry_since survive a switch. RW counts its 10-minute runs: as strongly
    # gauge-adjusted as the hourly run, and a reset shows up to an hour sooner.
    if options.unknown_dry_streak_source is not None:
        _LOGGER.warning(
            "Unknown dry streak source %r in the options of %s; counting %r "
            "instead. Saving the options again fixes it",
            options.unknown_dry_streak_source,
            entry.title,
            options.dry_streak_source,
        )
    entities.append(
        TimespanWithoutPrecipitationSensor(
            coordinators[options.dry_streak_coordinator_key],
            _PAST_HOUR_KEY[options.dry_streak_coordinator_key],
            hourly=coordinators.get("rw"),
            daily=coordinators.get("sf"),
        )
    )

    async_add_entities(entities)

    for subentry in rain_warning_subentries(entry):
        async_add_entities(
            [
                RainWarningStatusSensor(
                    coordinators["rv"],
                    RAIN_WARNING_STATUS_SENSOR,
                    subentry,
                    entry.runtime_data.rain_warnings[subentry.subentry_id],
                )
            ],
            config_subentry_id=subentry.subentry_id,
        )


class PrecipitationSensorEntity(DwdCoordinatorEntity, SensorEntity):
    """Implementation of a precipitation sensor."""

    entity_description: PrecipitationSensorEntityDescription

    # The per-lead forecast series would bloat the recorder history, and the
    # windows move with every release: each would be a new attribute row every
    # 5 minutes, while what they say follows from the release time.
    _unrecorded_attributes = frozenset(
        {"forecast_5min", "forecast_rolling_1h", "window_start", "window_end"}
    )

    @property
    def native_value(self) -> float | datetime | str | None:
        """Return the sensor's value from its product's latest release.

        The sub-key in the description picks it from the coordinator's data;
        None (shown as unknown) when the release had no value for the location.

        """
        return self._value()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return companion values and, when enabled, diagnostic metadata.

        Companion values (e.g. the start time as minutes) are always shown. The
        source product, release time, lead time and data window only with the
        "extra state attributes" option, which is off by default.

        """
        if self.coordinator.data is None:
            return {}

        # Companion attributes (e.g. the start/end representation not used as
        # the state) are a feature, so they are always exposed.
        attrs = self._described_attributes()

        # Diagnostic metadata is opt-in via the integration options.
        if not self.coordinator.options.extra_state_attributes:
            return attrs

        if (metadata := self._metadata()) is None:
            return attrs

        attrs["source_product"] = metadata.source_product
        attrs["source_timestamp"] = (
            metadata.source_timestamp.isoformat()
            if metadata.source_timestamp
            else None
        )
        attrs["lead_time_minutes"] = metadata.lead_time_minutes
        if metadata.data_start is not None:
            attrs["data_start"] = metadata.data_start.isoformat()
        if metadata.data_end is not None:
            attrs["data_end"] = metadata.data_end.isoformat()
        if getattr(metadata, "samples", None):
            attrs["forecast_5min"] = metadata.samples

        return attrs


class RainEventsSensor(DwdCoordinatorEntity, SensorEntity):
    """The rain-event tracker's view: nearest status as state, view as attributes.

    The attributes are the schema-1 contract with blueprints (README "Rain
    events"), a few KB that change every release, so none is recorded.

    """

    _unrecorded_attributes = frozenset(VIEW_KEYS)

    def _view(self) -> dict[str, Any] | None:
        """Return the tracker's view of the latest release, if it has one.

        The view is the dict the attributes show (schema 1). None until RV has
        data, and when the tracker failed on this release.

        """
        if self.coordinator.data is None or self.coordinator.data.data is None:
            return None

        return self.coordinator.data.data.get(KEY_RAIN_EVENTS)

    @property
    def native_value(self) -> str | None:
        """Return ongoing, upcoming or none; unknown if the tracker failed.

        The nearest event's status, so a blueprint can trigger on the state:
        ongoing when rain of an event has been measured, upcoming when one is
        only forecast.

        """
        view = self._view()
        return None if view is None else overall_status(view)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the view: the events, their steps and the last ended one.

        The schema-1 contract with blueprints, described in the README; empty
        while there is no view. None of it is recorded.

        """
        return dict(self._view() or {})


class HourlyHistorySensor(DwdCoordinatorEntity, SensorEntity):
    """The entry's RW hours: the newest as state, every hour as attributes.

    For blueprints that sum rain over several hours. The state is the end of
    the newest hour held; ``hours`` maps the end of each hour obtained to its
    mm (None: DWD had no data for the cell), ``missing`` lists the hours of
    the window not obtained, and ``hours_kept`` is the window length. The
    window ends at the newest RW hour due, so hours DWD has not published
    yet show as missing. None of the attributes is recorded.

    """

    _unrecorded_attributes = frozenset({"hours", "missing", "hours_kept"})

    def __init__(
        self, coordinator: BaseProductUpdateCoordinator, history: HourlyHistory
    ) -> None:
        """Bind the sensor to RW, whose updates it follows, and to its history."""
        super().__init__(coordinator, HOURLY_HISTORY_SENSOR)
        self._history = history

    @property
    def available(self) -> bool:
        """Return True: the hours held stay valid while RW is late.

        A DWD outage is exactly when a blueprint still needs them; the hours
        DWD has not published show in ``missing``.

        """
        return True

    def _latest(self) -> datetime:
        """Return the end of the newest RW hour that is due now."""
        return self.coordinator.schedule.latest_due(dt_util.utcnow())

    @property
    def native_value(self) -> datetime | None:
        """Return the end of the newest hour held; unknown before the first."""
        return self._history.newest(self._latest())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the hours of the window, the missing ones and its length."""
        return self._history.view(self._latest())

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to HA renaming the entity id in place (2026.11+).

        Nothing here is keyed on the entity id, so there is nothing to update.
        Without this, HA removes and re-adds an entity that overrides
        async_added_to_hass; that fallback goes in 2027.11.

        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """Load the history, and show hours that join between RW updates.

        Hours fetched in the background (the history's own fill, another
        sensor's backfill) arrive without an RW update.

        """
        await super().async_added_to_hass()
        await self._history.async_state()
        self.async_on_remove(self._history.async_add_listener(self.async_write_ha_state))


class RainWarningStatusSensor(RainWarningEntity, SensorEntity):
    """Rain warning status: dry, soon or rain, and the event it is about."""

    # The event's id, start and amounts change with every release.
    _unrecorded_attributes = frozenset(rain_warning.ATTRIBUTES)

    @property
    def native_value(self) -> str | None:
        """Return dry, soon or rain; unknown while there is no view to judge.

        rain: an ongoing event passes the warning's filter. soon: an upcoming
        one that passes it starts within the lead time. dry: neither.

        """
        verdict = self._verdict()
        return None if verdict is None else verdict.state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the event the warning is about; all None while dry.

        ``event_id`` (the Rain events id), ``start``, and from the event's
        total ``mm``, ``peak_1h`` and ``peak_10min`` (mm), and its measured
        ``type`` (None while upcoming). Empty while there is no view. None of
        it is recorded.

        """
        verdict = self._verdict()
        return {} if verdict is None else verdict.attributes()


class PrecipitationTotalSensor(DwdCoordinatorEntity, RestoreEntity, SensorEntity):
    """Running total of a RADOLAN accumulation product, one release at a time.

    Shows a RunningTotal (precipitation_total.py), which does the counting:
    the sensor hands it the coordinator's releases, and stores and restores it
    with the entity's state.

    """

    entity_description: PrecipitationTotalEntityDescription

    def __init__(
        self,
        coordinator: BaseProductUpdateCoordinator,
        description: PrecipitationTotalEntityDescription,
    ) -> None:
        """Start without a total; it is restored or set up when added.

        ``coordinator`` is the product it counts (RW or sf_2350),
        ``description`` names it and says how many missed releases OpenData
        still keeps.

        """
        super().__init__(coordinator, description)
        self._sum = RunningTotal(
            coordinator,
            description.max_backfill,
            label=lambda: self.entity_id,
            changed=lambda: self.async_write_ha_state(),
        )

    @property
    def available(self) -> bool:
        """Return True once there is a total.

        A total does not go stale the way a reading does: while the product is
        failing it is still the right sum of everything counted so far, and the
        missed releases are added once they can be fetched.

        """
        return self._sum.total is not None

    @property
    def native_value(self) -> float | None:
        """Return the running total in mm.

        Rounded to 0.01 mm for the state; the sum itself keeps full precision.
        None until the first release is counted.

        """
        total = self._sum.total
        return None if total is None else round(total, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the end of the newest window included in the total.

        Shown as ``counted_until``: the release time of the newest release
        counted, which is the end of its window.

        """
        return {"counted_until": iso(self._sum.last_release)}

    @property
    def extra_restore_state_data(self) -> PrecipitationTotalExtraData:
        """Return the total, and what is still missing from it, to persist.

        Home Assistant stores it with the state and hands it back at the next
        start (see async_added_to_hass).

        """
        return self._sum.as_stored()

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to HA renaming the entity id in place (2026.11+).

        Nothing here is keyed on the entity id (log messages and task names
        read it when used), so there is nothing to update. Without this, HA
        removes and re-adds an entity that overrides async_added_to_hass,
        which reruns the restore; that fallback goes in 2027.11. Older HA
        never calls it.

        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """Restore the total and count whatever was released in the meantime.

        Called by Home Assistant when the entity is added, normally after the
        coordinator's first refresh. The stored total is restored, the current
        release counted, releases missed while Home Assistant was down go on
        the pending list, and the backfill a restart interrupted resumes.

        """
        await super().async_added_to_hass()

        if (restored := await self.async_get_last_extra_data()) is not None:
            self._sum.restore(PrecipitationTotalExtraData.from_dict(restored.as_dict()))

        # The first refresh has usually fetched a release already.
        self._count()
        # Resume a backfill a restart interrupted, even with no new release.
        self._sum.start_backfill()

    @callback
    def _count(self) -> None:
        """Hand the coordinator's current release to the total, if it has one."""
        release, cdata = self.coordinator.curr_release, self.coordinator.data
        if release is not None and cdata is not None:
            self._sum.on_release(release, cdata.data.get(KEY_AMOUNT))

    @callback
    def _handle_coordinator_update(self) -> None:
        """Count a new release, then write the state.

        Called by the coordinator after every update, including retries that
        brought nothing new.

        """
        self._count()
        super()._handle_coordinator_update()


# Where each dry-streak source keeps its past-hour total.
_PAST_HOUR_KEY = {"rs": KEY_LAST_60, RW_SLIDING_KEY: KEY_AMOUNT}


DRY_STREAK_SENSOR = SensorEntityDescription(
    key="timespan_without_precipitation",
    translation_key="timespan_without_precipitation",
    icon="mdi:weather-sunny",
    device_class=SensorDeviceClass.DURATION,
    native_unit_of_measurement=UnitOfTime.DAYS,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=2,
)


class TimespanWithoutPrecipitationSensor(
    DwdCoordinatorEntity, RestoreEntity, SensorEntity
):
    """Number of days since precipitation last reached the reset threshold.

    Shows the time since a DryStreak's anchor (dry_streak.py), which grows
    continuously while it stays dry and drops back to ~0 when it rains. The
    sensor hands the streak the past-hour total of the dry-streak source (RW or
    RS ``_000``, see ``CONF_DRY_STREAK_SOURCE``), and stores and restores it
    with the entity's state.

    """

    def __init__(
        self,
        coordinator: BaseProductUpdateCoordinator,
        sub_key: str,
        hourly: BaseProductUpdateCoordinator | None = None,
        daily: BaseProductUpdateCoordinator | None = None,
    ) -> None:
        """Bind the sensor to the dry-streak source's coordinator.

        ``coordinator`` is the product the streak counts (RS, or RW's 10-minute
        runs), ``sub_key`` where it keeps its past-hour total. ``hourly`` and
        ``daily`` (RW and SF) correct the anchor at startup for rain during
        downtime; ``hourly`` also fills the hours the source did not watch.

        """
        super().__init__(coordinator, DRY_STREAK_SENSOR)
        # Where the source keeps its past-hour total (see _PAST_HOUR_KEY).
        self._sub_key = sub_key
        # The analyses that correct the anchor for rain during downtime:
        # RW's last clock hour and SF's last 24 h, whatever the source.
        self._hourly = hourly
        self._daily = daily
        self._streak = DryStreak(
            coordinator.options.precipitation_reset_threshold,
            hourly,
            label=lambda: self.entity_id,
            changed=lambda: self.async_write_ha_state(),
        )

    def _process(self) -> None:
        """Hand the source's latest past-hour total to the streak.

        Dated by the end of its hour, the release time in its metadata.

        """
        cdata = self.coordinator.data
        if cdata is None:
            return

        metadata = cdata.metadata.get(self._sub_key)
        self._streak.on_reading(
            cdata.data.get(self._sub_key), getattr(metadata, "source_timestamp", None)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Check the new reading, then write the state.

        Called by the coordinator after every update.

        """
        self._process()
        super()._handle_coordinator_update()

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to HA renaming the entity id in place (2026.11+).

        Nothing here is keyed on the entity id (log messages and task names
        read it when used), so there is nothing to update. Without this, HA
        removes and re-adds an entity that overrides async_added_to_hass,
        which reruns the restore; that fallback goes in 2027.11. Older HA
        never calls it.

        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """Restore the anchor and correct it for any rain during downtime.

        Called by Home Assistant when the entity is added, after the first
        refresh. RW's last hour and SF's last 24 hours move a restored anchor
        forward if it rained meanwhile. On a fresh install they set the oldest
        dry time they can prove. Then the current reading is checked.

        """
        await super().async_added_to_hass()

        if (restored := await self.async_get_last_extra_data()) is not None:
            self._streak.restore(DryStreakExtraData.from_dict(restored.as_dict()))

        self._streak.start(amount_reading(self._hourly), amount_reading(self._daily))
        if self._streak.provisional:
            # A new install's start rests on RW and SF. One whose first
            # download outlasted setup still counts when it arrives.
            for analysis in (self._hourly, self._daily):
                if analysis is not None and analysis.data is None:
                    self.async_on_remove(
                        analysis.async_add_listener(self._on_late_analysis)
                    )
        # The first refresh has usually fetched a reading already; catch up
        # once. Time since the restored watched_until is a gap like any other.
        self._process()
        # Resume a gap check a restart interrupted, even with no new reading.
        self._streak.start_gap_fill()

    @callback
    def _on_late_analysis(self) -> None:
        """Let RW or SF, arrived after setup, prove a longer dry time."""
        if self._streak.prove_start(
            amount_reading(self._hourly), amount_reading(self._daily)
        ):
            self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> DryStreakExtraData:
        """Return the anchor to persist across restarts.

        Home Assistant stores it and hands it back at the next start.

        """
        return self._streak.as_stored()

    def _dry_seconds(self) -> float | None:
        """Return how long it has been dry, never negative; None without an anchor."""
        if self._streak.dry_since is None:
            return None

        return max((dt_util.utcnow() - self._streak.dry_since).total_seconds(), 0.0)

    @property
    def native_value(self) -> float | None:
        """Return the dry streak in days.

        The time since the anchor, which grows while it stays dry and drops to
        0 at a reset; None until there is an anchor.

        """
        seconds = self._dry_seconds()

        return None if seconds is None else round(seconds / 86400, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the dry streak in hours, and the anchor.

        ``hours_without_precipitation`` is always present, None until there is
        an anchor; ``dry_since`` is the anchor itself.

        """
        seconds = self._dry_seconds()
        if seconds is None:
            return {"hours_without_precipitation": None}

        return {
            "hours_without_precipitation": round(seconds / 3600, 2),
            "dry_since": iso(self._streak.dry_since),
        }
