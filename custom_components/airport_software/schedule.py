"""Decides when to fetch from the site and when to recompute locally.

The coordinators have no update interval of their own: everything that runs
without a user asking for it is started here.
"""
from __future__ import annotations

import datetime as dt
import hashlib

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .coordinator import (
    AirportSoftwareCoordinator,
    QualificationCoordinator,
    TowerDutyCoordinator,
)

_STATUS_HOURS = (7, 12, 15)
# Nothing is requested from 22:00 to 06:00; 21:00 is the last retry.
_FETCH_HOURS = range(7, 22)
_RECOMPUTE_MINUTES = (0, 15, 30, 45)
_ESTIMATE_MINUTES = range(0, 60, 5)


def fetch_minute(entry_id: str, now: dt.datetime) -> int:
    """The minute of this hour at which to fetch.

    Spreads the requests instead of sending them on the full hour. It differs
    by installation, day and hour, and stays the same across restarts.
    """
    seed = f"{entry_id}:{now.date().isoformat()}:{now.hour}"
    return int.from_bytes(hashlib.sha256(seed.encode()).digest()[:4], "big") % 60


@callback
def async_setup_schedule(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: AirportSoftwareCoordinator,
    tower: TowerDutyCoordinator | None,
    qualification: QualificationCoordinator | None,
) -> None:
    daily = [item for item in (tower, qualification) if item is not None]

    def may_fetch(now: dt.datetime) -> bool:
        # The hour is checked again here: a timer that fires late (after a
        # suspend or clock jump) must not turn into a request at night.
        return (
            not entry.pref_disable_polling
            and now.hour in _FETCH_HOURS
            and now.minute == fetch_minute(entry.entry_id, now)
        )

    async def async_fetch_status(now: dt.datetime) -> None:
        if not may_fetch(now):
            return
        if now.hour in _STATUS_HOURS or coordinator.fetch_failed:
            await coordinator.async_request_refresh()

    async def async_fetch_daily(now: dt.datetime) -> None:
        if not may_fetch(now):
            return
        today = dt_util.as_local(now).date()
        for item in daily:
            if item.fetched_on != today:
                await item.async_request_refresh()

    @callback
    def recompute_daily(now: dt.datetime) -> None:
        for item in daily:
            item.recompute(now)

    for action, hours, minutes, second in (
        (async_fetch_status, _FETCH_HOURS, None, 0),
        (async_fetch_daily, _FETCH_HOURS, None, 0),
        (recompute_daily, None, _RECOMPUTE_MINUTES, 1),
        (coordinator.recompute, None, _ESTIMATE_MINUTES, 1),
    ):
        entry.async_on_unload(
            async_track_time_change(
                hass, action, hour=hours, minute=minutes, second=second
            )
        )
