"""DataUpdateCoordinator for airport-software."""
from __future__ import annotations

import logging
import datetime as dt

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .client import AirportSoftwareClient, InvalidAuth
from .const import DOMAIN
from .estimate import estimate_in_use
from .models import AircraftStatus, QualificationStatus, TowerDutyStatus
from .parsing import parse_tower_duty, refresh_qualification

_LOGGER = logging.getLogger(__name__)


class AirportSoftwareCoordinator(DataUpdateCoordinator[dict[str, AircraftStatus]]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry | None,
        client: AirportSoftwareClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=None,  # started by schedule.py
        )
        self.config_entry = entry
        self._client = client
        self.fetch_failed = False
        self.fetched_at: dt.datetime | None = None
        self._fetched: dict[str, AircraftStatus] = {}

    async def _async_update_data(self) -> dict[str, AircraftStatus]:
        self.fetch_failed = True
        try:
            statuses = await self._client.async_get_status()
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed(
                "airport-software rejected the configured credentials"
            ) from err
        except Exception as err:  # network or parse errors: retry next interval
            raise UpdateFailed(f"error communicating with airport-software: {err}") from err
        self.fetch_failed = False
        self.fetched_at = dt_util.now()
        self._fetched = {status.tail_number: status for status in statuses}
        return self._fetched

    @callback
    def recompute(self, now: dt.datetime) -> None:
        """Estimate "in use" at `now` from the last fetched reservations."""
        if self.fetched_at is None:
            return
        current = self._fetched
        # Yesterday's slots say nothing about today: show what was fetched.
        if now.date() == self.fetched_at.date():
            current = {
                tail_number: estimate_in_use(status, self.fetched_at, now)
                for tail_number, status in self._fetched.items()
            }
        if current != self.data:
            self.async_set_updated_data(current)


class TowerDutyCoordinator(DataUpdateCoordinator[TowerDutyStatus | None]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry | None,
        client: AirportSoftwareClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_tower_duty",
            update_interval=None,  # started by schedule.py
        )
        self.config_entry = entry
        self._client = client
        self._page: str | None = None
        self.fetched_on: dt.date | None = None

    async def _async_update_data(self) -> TowerDutyStatus | None:
        try:
            now = dt_util.now()
            page = await self._client.async_get_tower_duty_page(now)
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed(
                "airport-software rejected the configured credentials"
            ) from err
        except Exception as err:
            raise UpdateFailed(f"error communicating with airport-software: {err}") from err
        self._page, self.fetched_on = page, now.date()
        return parse_tower_duty(page, now)

    @callback
    def recompute(self, now: dt.datetime) -> None:
        """Work out who is on duty at `now` from the last fetched calendar."""
        if self._page is None:
            return
        # A page that no longer covers today says nothing about who is on duty.
        duty = parse_tower_duty(self._page, now) or TowerDutyStatus(on_duty=None)
        if duty != self.data:
            self.async_set_updated_data(duty)


class QualificationCoordinator(DataUpdateCoordinator[QualificationStatus | None]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry | None,
        client: AirportSoftwareClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_qualification",
            update_interval=None,  # started by schedule.py
        )
        self.config_entry = entry
        self._client = client
        self.fetched_on: dt.date | None = None

    async def _async_update_data(self) -> QualificationStatus:
        try:
            today = dt_util.now().date()
            qualification = await self._client.async_get_next_expiring_qualification(today)
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed(
                "airport-software rejected the configured credentials"
            ) from err
        except Exception as err:
            raise UpdateFailed(f"error communicating with airport-software: {err}") from err
        self.fetched_on = today
        return qualification

    @callback
    def recompute(self, now: dt.datetime) -> None:
        """Count the remaining days from the last fetched end date."""
        if self.data is None:
            return
        qualification = refresh_qualification(self.data, now.date())
        if qualification != self.data:
            self.async_set_updated_data(qualification)
