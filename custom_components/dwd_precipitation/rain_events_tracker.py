"""The rain-events tracker of one config entry: store, fill, track, publish.

radar/rain_events.py is the pure logic; this is its life in Home Assistant.
The tracker combines three products: how much it rained in each step (RV),
what fell (HymecNG), and up to which hour the gauge-adjusted hours reach (RW,
through the hourly history, if the entry keeps one). It is built with a way
to get each of them and listens to the releases RV and HymecNG adopt; neither
knows it is there. Everything else, from its file to the save policy and the
once-per-run warnings, lives here. build_rain_tracker does the wiring.

"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import KEY_PRECIPITATION_TYPE, KEY_RAIN_EVENTS
from .options import tracks_rain_events
from .save_deadline import SaveDeadline
from .radar.rain_events import (
    RainEventsState,
    RainEventsView,
    at_stake,
    late_steps_to_fill,
    record_late,
    record_measured,
    record_type,
    steps_to_fill,
    types_to_fill,
    update as update_rain_events,
    wet_step_milli,
)
from .stored_state import StateFile, StoredState
from .utils import FailureLatch

if TYPE_CHECKING:
    from .hourly_history import HourlyHistory
    from .products import HymecNG, RadvorRV

_LOGGER = logging.getLogger(__name__)

# One background round of filling missed analyses takes this long, at most.
RAIN_FILL_BUDGET = timedelta(seconds=30)

RAIN_EVENTS_FILE = StateFile(
    "rain_events",
    version=1,
    empty=RainEventsState,
    parse=RainEventsState.from_dict,
    # It costs the event ids and up to an hour of measured history.
    discarded=(
        "Discarding the saved rain_events state, which could not be read (%s). "
        "Event ids start over; nothing else is affected"
    ),
)


def _describe_fill_failure(
    err: Exception, step_end: datetime, product: str = "RV", lost: str = "step"
) -> str:
    """Return the warning for a missed release that could not be filled.

    ``step_end`` is the step that stays unknown, ``product`` the DWD product
    that was fetched for it (RV for the amount, HymecNG for the type) and
    ``lost`` what of it stays unknown. Only a failed download is DWD's doing; a
    file that arrived but could not be read is worth a report. Plain ASCII,
    like _describe_fetch_error.

    """
    what = (
        f"the missed DWD {product} release "
        f"{step_end.strftime('%Y-%m-%d %H:%M UTC')} to fill the rain_events "
        f"history ({err or type(err).__name__})"
    )
    if isinstance(err, (aiohttp.ClientError, TimeoutError)):
        cause = (
            f"Could not fetch {what}. DWD OpenData did not serve it; nothing "
            "is wrong with your setup."
        )
    else:
        cause = (
            f"Could not read {what}. This is likely a change on DWD's side or "
            "a bug in the integration; please report it if it keeps happening."
        )
    return (
        f"{cause} The {lost} stays unknown and is retried with the next releases"
    )


class RainEventsTracker:
    """Keep one entry's rain events across releases and restarts."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        threshold_mmh: float,
        *,
        fetch_analysis: Callable[[datetime], Awaitable[float | None]],
        fetch_type: Callable[[datetime], Awaitable[str | None]] | None,
        newest_rw_hour: Callable[[], datetime | None] | None,
        publish: Callable[[RainEventsView], None],
        save_deadline: SaveDeadline,
        value_key: str = "value",
    ) -> None:
        """Set up the tracker; nothing is loaded before the first release.

        Every part is named, and one the entry does not have is an explicit
        None, so a part that was forgotten fails here instead of leaving a gap
        in the events. ``threshold_mmh`` is the rain_event_threshold option.
        ``fetch_analysis`` gets the amount of one missed measured step (None:
        no data for the cell) and ``fetch_type`` its precipitation type
        (None as an argument: types are not filled). ``newest_rw_hour`` returns
        the end of the newest RW hour held, None before the first; missed
        steps of ``measured`` after it are then fetched too, so a blueprint can
        join the two without a gap (None as an argument: they are not).
        ``publish`` shows a view finished in the background, and
        ``save_deadline`` is when idle data is written, shared with the entry's
        other files. ``value_key`` picks the sample value followed: "value"
        for the own cell, "event_value" for the neighbourhood evaluation's (the
        wettest cell nearby while rain approaches, else the own cell).

        """
        self._hass = hass
        self._entry = entry
        # The entry's rain_event_threshold as a wet-step limit; changing it
        # reloads the entry, and the tracker starts new events for it.
        self._milli = wet_step_milli(threshold_mmh)
        self._fetch_analysis = fetch_analysis
        self._fetch_type = fetch_type
        self._newest_rw_hour = newest_rw_hour
        self._value_key = value_key
        self._publish = publish
        # RV and HymecNG both reach the state; it is loaded only once.
        self.stored = StoredState(hass, entry, RAIN_EVENTS_FILE, save_deadline)
        # The id of the last ended event that was written, or is about to be.
        self._saved_ended: str | None = None
        # The background fill-and-track round, if one was started; and the
        # last view this run published, shown while a round is still running.
        self.fill_task: asyncio.Task | None = None
        self._view: RainEventsView | None = None
        self.fill_latch = FailureLatch()
        self.type_fill_latch = FailureLatch()
        self._track_latch = FailureLatch()

    @property
    def state(self) -> RainEventsState | None:
        """Return the tracker's state; None before it was loaded."""
        return self.stored.state

    async def async_on_rv_release(
        self, release: datetime, data: dict[str, Any], metadata: dict[str, Any]
    ) -> None:
        """Add the view to the release RV is about to publish (its listener).

        Under KEY_RAIN_EVENTS, so the Rain events sensor and the rain warnings
        change together with the other RV sensors.

        """
        data[KEY_RAIN_EVENTS] = await self.async_track(release, metadata)

    async def async_on_type_release(
        self, release: datetime, data: dict[str, Any], metadata: dict[str, Any]
    ) -> None:
        """Record the type of a release HymecNG adopted (its listener).

        The type is that of the moment ``release``, so it belongs to the
        measured step ending then.

        """
        await self.async_record_type(release, data[KEY_PRECIPITATION_TYPE])

    def _late_to_fill(self, state: RainEventsState, base: datetime) -> list[datetime]:
        """Return the steps before the window worth fetching; none without RW hours."""
        if self._newest_rw_hour is None:
            return []
        return late_steps_to_fill(state, base, self._newest_rw_hour())

    async def async_record_type(self, release: datetime, label: str | None) -> None:
        """Record the HymecNG type of ``release``, the moment its step ends.

        Called for every release HymecNG adopts, usually before RV adopts the same release; the type is published with the next
        view the tracker computes. Never raises: a failure is logged once, like
        any tracker failure, and costs only the type.

        """
        try:
            record_type(await self._async_state(), release, label)
        except Exception:
            self._failed()

    def _types_to_fill(self, state: RainEventsState, base: datetime) -> list[datetime]:
        """Return the types worth fetching now; none without a HymecNG fetch."""
        if self._fetch_type is None:
            return []
        return types_to_fill(state, base, self._milli)

    async def async_track(
        self, release: datetime, metadata: dict[str, Any]
    ) -> RainEventsView | None:
        """Track the release just adopted; return the view to publish now.

        ``metadata`` is RV's; its forecast series holds the analysis and the 24
        forecast steps. Missed analyses must be filled before the release is
        processed, or event ids can swap. A fill takes seconds, so when one is
        needed it runs in a background task that publishes when done, and the
        sensor keeps its previous view meanwhile. A failure is logged once and
        gives None, never failing the RV update.

        """
        try:
            series = metadata["rain_within_2h"]
            base = series.source_timestamp or release
            values = [s[self._value_key] for s in series.samples]
            state = await self._async_state()
        except Exception:
            self._failed()
            return None
        milli = self._milli
        running = self.fill_task is not None and not self.fill_task.done()
        if (
            running
            or steps_to_fill(state, base)
            or self._types_to_fill(state, base)
            or self._late_to_fill(state, base)
        ):
            self.fill_task = self._entry.async_create_background_task(
                self._hass,
                self._async_fill_and_track(
                    self.fill_task if running else None, state, base, values, milli
                ),
                "dwd_precipitation rain_events fill",
            )
            return self._view
        return self._track(state, base, values, milli)

    def _track(
        self,
        state: RainEventsState,
        base: datetime,
        values: list[float | None],
        milli: int,
    ) -> RainEventsView | None:
        """Feed release ``base`` to the tracker (filled already); None on failure.

        ``values`` are the analysis and the 24 forecast steps, ``milli`` the
        wet limit. On success the state is saved (see _schedule_save) and the
        view kept for the next release that has to wait for a fill.

        """
        try:
            view = update_rain_events(state, base, values[0], values[1:], milli)
        except Exception:
            self._failed()
            return None
        self._track_latch.ok()
        self._schedule_save(state)
        self._view = view
        return view

    def _failed(self) -> None:
        """Log a tracker failure once per run of failures.

        With the traceback, since a failure here is a bug or an unexpected
        file; the other RV sensors are not affected.

        """
        if self._track_latch.fail():
            _LOGGER.exception(
                "Could not update the Rain events sensor; the other RV "
                "sensors are not affected"
            )

    async def _async_fill_and_track(
        self,
        previous: asyncio.Task | None,
        state: RainEventsState,
        base: datetime,
        values: list[float | None],
        milli: int,
    ) -> None:
        """Fill release ``base``'s window, track it, and publish the view.

        The background round async_track starts. It waits for the previous
        round first, so releases reach the tracker in order. Only the newest
        round publishes; an older one's view is already out of date.

        """
        if previous is not None:
            await asyncio.wait([previous])
        try:
            await self._async_fill_missed(state, base)
        except Exception:
            self._failed()
            return
        view = self._track(state, base, values, milli)
        # A newer release queued behind this one publishes its own view.
        if view is not None and self.fill_task is asyncio.current_task():
            self._publish(view)

    async def _async_state(self) -> RainEventsState:
        """Return the tracker state, loading it from its file on first use."""
        first = self.stored.state is None
        state = await self.stored.async_get()
        if first:
            self._saved_ended = (state.last_ended or {}).get("id")
        return state

    async def _async_fill_missed(self, state: RainEventsState, base: datetime) -> None:
        """Fetch what the tracker missed of the releases still in the window.

        First the analysis of each missed release, then the type of each wet
        measured step without one (only now are the filled steps known to be
        wet), then, with an hourly history, the analyses of the older steps of
        ``measured`` back to the newest RW hour (record_late: the events
        never see them). All share one RAIN_FILL_BUDGET (30 s) and run
        sequentially, newest first; the first failure ends the round and the
        rest wait for the next release, so the steps the events need always
        come first. Each analysis reads only its member, about 4-7 % of the
        archive; each type is one small HymecNG file.

        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + RAIN_FILL_BUDGET.total_seconds()
        done = await self._async_fill(
            steps_to_fill(state, base),
            self._fetch_analysis,
            lambda step_end, value: record_measured(state, step_end, value),
            self.fill_latch,
            "RV analysis",
            lambda err, step_end: _describe_fill_failure(err, step_end),
            deadline,
        )
        if done and self._fetch_type is not None:
            done = await self._async_fill(
                self._types_to_fill(state, base),
                self._fetch_type,
                lambda step_end, label: record_type(state, step_end, label),
                self.type_fill_latch,
                "HymecNG type",
                lambda err, step_end: _describe_fill_failure(
                    err, step_end, "HymecNG", "step's precipitation type"
                ),
                deadline,
            )
        if done:
            await self._async_fill(
                self._late_to_fill(state, base),
                self._fetch_analysis,
                lambda step_end, value: record_late(state, step_end, value),
                self.fill_latch,
                "RV analysis",
                lambda err, step_end: _describe_fill_failure(err, step_end),
                deadline,
            )

    async def _async_fill(
        self,
        missing: list[datetime],
        fetch: Callable[[datetime], Awaitable[Any]],
        record: Callable[[datetime, Any], None],
        latch: FailureLatch,
        what: str,
        describe: Callable[[Exception, datetime], str],
        deadline: float,
    ) -> bool:
        """Fetch and record each of ``missing`` in turn until ``deadline``.

        Returns whether every one was recorded. Running out of time is not a
        failure; the first failed fetch ends the run, warned about once per
        run of failures through ``latch``.

        """
        if not missing:
            return True
        loop = asyncio.get_running_loop()
        for step_end in missing:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            budget = asyncio.timeout(remaining)
            try:
                async with budget:
                    value = await fetch(step_end)
            except Exception as err:  # noqa: BLE001 - every failure is retried later
                if budget.expired():
                    # Our own limit, not a failure: the rest waits for the
                    # next release.
                    _LOGGER.debug("Fill budget used up at the %s of %s", what, step_end)
                    return False
                _LOGGER.debug("Could not fill the %s of %s: %s", what, step_end, err)
                if latch.fail():
                    _LOGGER.warning(describe(err, step_end))
                return False
            _LOGGER.debug("Filled the %s of %s: %s", what, step_end, value)
            record(step_end, value)
        latch.ok()
        return True

    def _schedule_save(self, state: RainEventsState) -> None:
        """Persist the tracker: soon while it matters, else at the deadline.

        While something is at stake (an event, an unknown step, a wet step in
        the published hour, a new ended event) the state is written within
        seconds of the release. On a dry day nothing is worth an SD-card write
        every 5 minutes: the state waits for the entry's idle-save deadline,
        which a release does not push back, and Home Assistant writes it when
        it stops.

        """
        ended = (state.last_ended or {}).get("id")
        if at_stake(state) or ended != self._saved_ended:
            self._saved_ended = ended
            self.stored.save_soon()
        else:
            self.stored.save_idle()


def build_rain_tracker(
    hass: HomeAssistant,
    entry: ConfigEntry,
    rv: RadvorRV,
    hymecng: HymecNG,
    history: HourlyHistory | None,
    save_deadline: SaveDeadline,
) -> RainEventsTracker | None:
    """Return the entry's rain-events tracker; None if nothing uses one.

    Called once at setup, when every product exists and before the first
    refresh, so the tracker sees each release RV and HymecNG adopt. Built for
    the rain_events option or a rain warning (tracks_rain_events). ``history``
    is the entry's hourly history; the tracker fills back to its newest hour
    only if that one may fetch too.

    """
    options = rv.options
    if not tracks_rain_events(entry, options):
        return None
    tracker = RainEventsTracker(
        hass,
        entry,
        options.rain_event_threshold,
        fetch_analysis=rv.async_fetch_analysis,
        fetch_type=hymecng.async_fetch_type,
        newest_rw_hour=(
            history.newest_held
            if history is not None and options.hourly_history_fetch
            else None
        ),
        publish=partial(rv.async_amend, KEY_RAIN_EVENTS),
        save_deadline=save_deadline,
        value_key="event_value" if options.neighbourhood_evaluation else "value",
    )
    rv.async_add_release_listener(tracker.async_on_rv_release)
    hymecng.async_add_release_listener(tracker.async_on_type_release)
    # The warnings judge the tracker's view and estimate the type of what comes.
    hymecng.reads_nearby = True
    return tracker
