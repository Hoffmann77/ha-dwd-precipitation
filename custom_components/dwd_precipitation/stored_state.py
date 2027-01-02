"""One feature's state of a config entry, kept in a Store file of its own.

The rain-events tracker and the hourly history both keep data that must
survive a restart, each in its own file, because they are turned on and off
separately (ADR 0014). How such a file is read, written and deleted is the
same for both and lives here:

- It is loaded once, on first use, however many callers ask at the same time.
- A file that cannot be read (damaged, or another version's) is discarded with
  a warning and the state starts empty. Keeping it would fail every release.
- What is not urgent is written at the entry's SaveDeadline, together with its
  other files; what is, a few seconds later; and everything when the entry
  unloads, since an options change reloads it and must read today's state.

The owner keeps its data, its validation, and the decision what is urgent.

"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .save_deadline import SaveDeadline

_LOGGER = logging.getLogger(__name__)

# How soon an urgent change is written: long enough to gather what belongs
# together, short enough to lose little.
SOON = 10.0


class Storable(Protocol):
    """State that can give itself as JSON-ready data."""

    def as_dict(self) -> dict[str, Any]:
        """Return the state as data for the Store."""
        ...


@dataclass(frozen=True)
class StateFile[S: Storable]:
    """What one kind of state is called on disk, and how it is read.

    ``name`` and ``version`` identify the file; changing either abandons what
    users have stored. ``empty`` makes the state of a new install, and
    ``parse`` rebuilds one from its as_dict data, raising for anything it does
    not understand. ``discarded`` is the warning for a file that had to be
    thrown away: one ``%s`` for the reason, and what it costs the user.

    """

    name: str
    version: int
    empty: Callable[[], S]
    parse: Callable[[dict[str, Any]], S]
    discarded: str

    def key(self, entry_id: str) -> str:
        """Return the Store key of an entry's file, its name in .storage."""
        return f"{DOMAIN}.{entry_id}.{self.name}"

    def store(self, hass: HomeAssistant, entry_id: str) -> Store:
        """Return the Store of an entry's file."""
        return Store(hass, self.version, self.key(entry_id))

    async def async_remove(self, hass: HomeAssistant, entry_id: str) -> None:
        """Delete an entry's file (feature turned off, entry removed).

        Turning the feature on again then starts clean.

        """
        await self.store(hass, entry_id).async_remove()


class StoredState[S: Storable]:
    """The live state behind one entry's StateFile."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        file: StateFile[S],
        save_deadline: SaveDeadline,
    ) -> None:
        """Set up the file; nothing is loaded before async_get.

        ``save_deadline`` is when idle data is written, shared by all files of
        the entry. The state is written once more when the entry unloads.

        """
        self._file = file
        self._deadline = save_deadline
        self._load_lock = asyncio.Lock()
        self.store = file.store(hass, entry.entry_id)
        # None until loaded.
        self.state: S | None = None
        entry.async_on_unload(self.async_save)

    async def async_get(self) -> S:
        """Return the state, loading it from the file on first use."""
        async with self._load_lock:
            if self.state is None:
                self.state = await self._async_load()
            return self.state

    async def _async_load(self) -> S:
        """Read the file; an empty state if there is none or it is unreadable."""
        try:
            raw = await self.store.async_load()
            return self._file.parse(raw) if raw else self._file.empty()
        except Exception as err:  # noqa: BLE001 - any unreadable store
            _LOGGER.warning(self._file.discarded, err or type(err).__name__)
            return self._file.empty()

    def _data(self) -> dict[str, Any]:
        """Return what to write, read when the write happens."""
        assert self.state is not None
        return self.state.as_dict()

    def save_idle(self) -> None:
        """Write the state at the entry's deadline, which this does not move."""
        if self.state is not None:
            self._deadline.delay_save(self.store, self._data)

    def save_soon(self) -> None:
        """Write the state within seconds, because something is at stake."""
        if self.state is not None:
            self.store.async_delay_save(self._data, SOON)

    async def async_save(self) -> None:
        """Write the state now; nothing before it has been loaded."""
        if self.state is not None:
            await self.store.async_save(self._data())
