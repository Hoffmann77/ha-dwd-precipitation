"""The dashboard card the integration ships: served and registered by itself.

``dwd-rain-warning-card.js`` is served from this folder and added to the
frontend's extra modules, so ``custom:dwd-rain-warning-card`` works without
installing anything from HACS. Only with the frontend loaded (it is, in every
normal installation; not in the test harness).

"""

from __future__ import annotations

from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from ..const import DOMAIN

URL_BASE = f"/{DOMAIN}_static"
CARD_FILE = "dwd-rain-warning-card.js"
_REGISTERED = f"{DOMAIN}_card_registered"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and load it in every browser, once per Home Assistant run.

    The URL carries the integration's version, so a browser fetches the card
    again after an update instead of keeping a cached copy.

    """
    if hass.data.get(_REGISTERED) or hass.http is None or "frontend" not in hass.config.components:
        return
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    await hass.http.async_register_static_paths(
        [StaticPathConfig(URL_BASE, str(Path(__file__).parent), cache_headers=False)]
    )
    version = (await async_get_integration(hass, DOMAIN)).version
    add_extra_js_url(hass, f"{URL_BASE}/{CARD_FILE}?v={version}")
    hass.data[_REGISTERED] = True
