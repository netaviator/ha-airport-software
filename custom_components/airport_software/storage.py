"""Persistence of the login cookies, one private store per config entry."""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_STORAGE_VERSION = 1


def cookie_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, str]]:
    return Store(hass, _STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


async def async_load_cookies(store: Store[dict[str, str]]) -> dict[str, str]:
    """Return the stored cookies, or nothing if the store is absent or malformed."""
    data = await store.async_load()
    if not isinstance(data, dict):
        return {}
    if not all(isinstance(value, str) for value in data.values()):
        return {}
    return data


async def async_save_cookies(store: Store[dict[str, str]], cookies: dict[str, str]) -> None:
    if cookies:
        await store.async_save(cookies)
    else:
        await store.async_remove()
