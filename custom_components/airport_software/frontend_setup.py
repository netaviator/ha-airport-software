"""Serve the dashboard strategy script and load it into the frontend."""
from __future__ import annotations

import json
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_ROOT = Path(__file__).parent
_SCRIPT = _ROOT / "frontend" / "dashboard.js"
_URL = f"/{DOMAIN}/dashboard.js"


def _read_version() -> str:
    return json.loads((_ROOT / "manifest.json").read_text())["version"]


async def async_register_dashboard(hass: HomeAssistant) -> None:
    if hass.http is None or "frontend" not in hass.config.components:
        return
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_URL, str(_SCRIPT), False)]
    )
    # The version in the URL makes browsers fetch the script again after updates.
    version = await hass.async_add_executor_job(_read_version)
    add_extra_js_url(hass, f"{_URL}?v={version}")
