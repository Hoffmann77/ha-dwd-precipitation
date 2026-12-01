"""The shipped dashboard card: served and registered once, only with a frontend."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant

from custom_components.dwd_precipitation.frontend import CARD_FILE, URL_BASE, async_register_card


async def test_card_is_served_and_loaded_once(hass: HomeAssistant) -> None:
    hass.config.components.add("frontend")
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with patch("homeassistant.components.frontend.add_extra_js_url") as add:
        await async_register_card(hass)
        await async_register_card(hass)

    (paths,), _ = hass.http.async_register_static_paths.call_args
    assert paths[0].url_path == URL_BASE
    assert (Path(paths[0].path) / CARD_FILE).is_file()
    add.assert_called_once()
    assert add.call_args.args[1].startswith(f"{URL_BASE}/{CARD_FILE}?v=")
    hass.http.async_register_static_paths.assert_awaited_once()


async def test_without_a_frontend_nothing_is_registered(hass: HomeAssistant) -> None:
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with patch("homeassistant.components.frontend.add_extra_js_url") as add:
        await async_register_card(hass)
    add.assert_not_called()
    hass.http.async_register_static_paths.assert_not_awaited()
