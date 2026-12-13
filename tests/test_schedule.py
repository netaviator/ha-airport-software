"""When the integration fetches, and what it works out without fetching."""
import datetime as dt
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.airport_software.const import DOMAIN
from custom_components.airport_software.schedule import fetch_minute
from custom_components.airport_software.models import (
    AircraftStatus,
    QualificationStatus,
    TowerDutyStatus,
)
from tests.conftest import load_fixture
from tests.test_init import ENTRY_DATA

BERLIN = ZoneInfo("Europe/Berlin")
MINUTE = "custom_components.airport_software.schedule.fetch_minute"
CLIENT = "custom_components.airport_software.client.AirportSoftwareClient."


def at(day: int, hour: int, minute: int = 0, month: int = 1) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute, 2, tzinfo=BERLIN)


def _qualification(days: int = 15) -> QualificationStatus:
    end = dt.date(2026, 1, 14) + dt.timedelta(days=days)
    return QualificationStatus(
        label="Medical", subcode="M", end_date=end.isoformat(),
        days_remaining=days, severity="info",
    )


@asynccontextmanager
async def running(hass, freezer, start, minute=0, **entry_kwargs):
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(start)
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, **entry_kwargs)
    entry.add_to_hass(hass)
    mocks = SimpleNamespace(
        status=AsyncMock(return_value=[]),
        tower=AsyncMock(return_value=load_fixture("kalender.html")),
        qualification=AsyncMock(return_value=_qualification()),
    )
    with patch(CLIENT + "async_get_status", mocks.status), patch(
        CLIENT + "async_get_tower_duty_page", mocks.tower
    ), patch(CLIENT + "async_get_next_expiring_qualification", mocks.qualification), patch(
        MINUTE, return_value=minute
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for mock in vars(mocks).values():
            mock.reset_mock()
        mocks.data = hass.data[DOMAIN][entry.entry_id]
        yield mocks


async def go_to(hass, freezer, moment):
    freezer.move_to(moment)
    async_fire_time_changed(hass, moment)
    await hass.async_block_till_done()


async def walk(hass, freezer, start, end):
    """Visit every full minute after `start` up to `end`."""
    moment = start + dt.timedelta(minutes=1)
    while moment <= end:
        await go_to(hass, freezer, moment)
        moment += dt.timedelta(minutes=1)


async def test_status_fetches_three_times_a_day(hass, freezer):
    hours = []
    async with running(hass, freezer, at(14, 6)) as run:
        run.status.side_effect = lambda: hours.append(dt.datetime.now(BERLIN).hour) or []
        await walk(hass, freezer, at(14, 6), at(15, 6))
    assert hours == [7, 12, 15]


async def test_failed_status_fetch_retries_next_hour(hass, freezer):
    async with running(hass, freezer, at(14, 6, 30)) as run:
        run.status.side_effect = [ConnectionError("down"), [], []]
        await go_to(hass, freezer, at(14, 7))
        await go_to(hass, freezer, at(14, 8))
        await go_to(hass, freezer, at(14, 9))
        assert run.status.await_count == 2


async def test_daily_data_fetched_once_per_day(hass, freezer):
    async with running(hass, freezer, at(14, 6)) as run:
        await walk(hass, freezer, at(14, 6), at(15, 6))
        # setup already fetched on the 14th; the next day's fetch is in the 07:00 hour
        assert run.tower.await_count == 0
        await walk(hass, freezer, at(15, 6), at(16, 6))
        assert run.tower.await_count == 1
        assert run.qualification.await_count == 1


async def test_failed_daily_fetch_retries_next_hour(hass, freezer):
    async with running(hass, freezer, at(13, 23)) as run:
        run.tower.side_effect = [ConnectionError("down"), load_fixture("kalender.html")]
        await go_to(hass, freezer, at(14, 7))
        await go_to(hass, freezer, at(14, 8))
        await go_to(hass, freezer, at(14, 9))
        assert run.tower.await_count == 2


async def test_disabled_polling_schedules_no_fetches(hass, freezer):
    async with running(hass, freezer, at(14, 6), pref_disable_polling=True) as run:
        await walk(hass, freezer, at(14, 6), at(15, 8))
        assert run.status.await_count == 0
        assert run.tower.await_count == 0
        assert run.qualification.await_count == 0


async def test_manual_refresh_fetches_at_night(hass, freezer):
    async with running(hass, freezer, at(14, 2)) as run:
        await run.data["coordinator"].async_refresh()
        assert run.status.await_count == 1


async def test_tower_duty_changes_at_slot_boundary_without_request(hass, freezer):
    async with running(hass, freezer, at(14, 11, 59)) as run:
        assert run.data["tower_duty_coordinator"].data.on_duty == "Mustermann, Erika"
        await go_to(hass, freezer, at(14, 12, 15))
        assert run.data["tower_duty_coordinator"].data.on_duty == "Beispiel, Max"
        assert run.tower.await_count == 0


async def test_tower_duty_is_empty_when_cached_page_lacks_today(hass, freezer):
    async with running(hass, freezer, at(14, 9)) as run:
        await go_to(hass, freezer, at(1, 0, month=2))
        assert run.data["tower_duty_coordinator"].data == TowerDutyStatus(None, None)


async def test_qualification_days_follow_date_without_request(hass, freezer):
    async with running(hass, freezer, at(14, 9)) as run:
        await go_to(hass, freezer, at(15, 0))
        data = run.data["qualification_coordinator"].data
        assert (data.days_remaining, data.severity) == (14, "warning")
        assert run.qualification.await_count == 0


def _booked_at_ten() -> AircraftStatus:
    return AircraftStatus(
        tail_number="D-ABCD", in_use=False, condition="ready", open_info_count=0,
        remaining_hours=1.0, remarks="", open_slots=(("Sofort", "10:00"),),
    )


async def _fetch(hass, run):
    run.status.return_value = [_booked_at_ten()]
    await run.data["coordinator"].async_refresh()
    await hass.async_block_till_done()
    run.status.reset_mock()


async def test_estimate_updates_without_request(hass, freezer):
    async with running(hass, freezer, at(14, 8)) as run:
        await _fetch(hass, run)
        await go_to(hass, freezer, at(14, 10, 5))
        assert run.data["coordinator"].data["D-ABCD"].in_use is True
        assert run.status.await_count == 0


async def test_no_estimate_on_a_later_day(hass, freezer):
    async with running(hass, freezer, at(14, 8), pref_disable_polling=True) as run:
        await _fetch(hass, run)
        await go_to(hass, freezer, at(15, 10, 5))
        assert run.data["coordinator"].data["D-ABCD"] == _booked_at_ten()


async def test_yesterdays_estimate_is_dropped_after_midnight(hass, freezer):
    async with running(hass, freezer, at(14, 8), pref_disable_polling=True) as run:
        await _fetch(hass, run)
        await go_to(hass, freezer, at(14, 10, 5))
        assert run.data["coordinator"].data["D-ABCD"].estimated is True

        await go_to(hass, freezer, at(15, 0, 5))

        assert run.data["coordinator"].data["D-ABCD"] == _booked_at_ten()


async def test_status_is_fetched_at_the_chosen_minute_of_the_hour(hass, freezer):
    times = []
    async with running(hass, freezer, at(14, 6), minute=37) as run:
        run.status.side_effect = (
            lambda: times.append(dt.datetime.now(BERLIN).strftime("%H:%M")) or []
        )
        await walk(hass, freezer, at(14, 6), at(14, 16))
    assert times == ["07:37", "12:37", "15:37"]


def test_fetch_minute_is_spread_over_the_hour_and_stable():
    moments = [at(day, hour) for day in range(1, 29) for hour in (7, 12, 15)]
    minutes = [fetch_minute("entry-a", moment) for moment in moments]

    assert all(0 <= minute < 60 for minute in minutes)
    assert len(set(minutes)) > 30
    assert minutes == [fetch_minute("entry-a", moment) for moment in moments]
    assert minutes != [fetch_minute("entry-b", moment) for moment in moments]
