import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airport_software import async_setup
from custom_components.airport_software.const import DOMAIN
from custom_components.airport_software.models import AircraftStatus
from custom_components.airport_software.storage import (
    async_load_cookies,
    async_save_cookies,
    cookie_store,
)

ENTRY_DATA = {
    "base_url": "https://example.test",
    "username": "1234",
    "password": "secret",
    "enable_free_rest_of_day": True,
    "free_rest_of_day_cutoff": "18:00",
    "enable_tower_duty": True,
    "enable_qualification_status": True,
}


async def test_setup_entry_creates_coordinator_and_fetches_data(hass):
    status = AircraftStatus(
        tail_number="D-ABCD",
        in_use=False,
        condition="ready",
        open_info_count=0,
        remaining_hours=1.0,
        remarks="",
    )
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)
    entry.add_to_hass(hass)

    with patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_status",
        return_value=[status],
    ), patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_tower_duty_page",
        return_value="",
    ), patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_next_expiring_qualification",
        return_value=None,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    assert coordinator.data == {"D-ABCD": status}
    assert hass.data[DOMAIN][entry.entry_id]["tower_duty_coordinator"] is not None
    assert hass.data[DOMAIN][entry.entry_id]["qualification_coordinator"] is not None


async def test_setup_entry_skips_optional_coordinators_when_disabled(hass):
    entry_data = {
        **ENTRY_DATA,
        "enable_tower_duty": False,
        "enable_qualification_status": False,
    }
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data)
    entry.add_to_hass(hass)

    with patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_status",
        return_value=[],
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.data[DOMAIN][entry.entry_id]["tower_duty_coordinator"] is None
    assert hass.data[DOMAIN][entry.entry_id]["qualification_coordinator"] is None


async def test_setup_entry_succeeds_when_optional_tower_duty_fetch_fails(hass):
    status = AircraftStatus(
        tail_number="D-ABCD",
        in_use=False,
        condition="ready",
        open_info_count=0,
        remaining_hours=1.0,
        remarks="",
    )
    entry = MockConfigEntry(
        domain=DOMAIN, data={**ENTRY_DATA, "enable_qualification_status": False}
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_status",
        return_value=[status],
    ), patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_tower_duty_page",
        side_effect=ConnectionError("boom"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Aircraft data still loaded fine despite the tower duty fetch failing.
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    assert coordinator.data == {"D-ABCD": status}


async def test_unload_entry_closes_session(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)
    entry.add_to_hass(hass)

    with patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_status",
        return_value=[],
    ), patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_tower_duty_page",
        return_value="",
    ), patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_next_expiring_qualification",
        return_value=None,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    session = hass.data[DOMAIN][entry.entry_id]["session"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert session.closed


def _stored(entry, data):
    key = f"airport_software.{entry.entry_id}"
    return key, {"version": 1, "minor_version": 1, "key": key, "data": data}


def _minimal_entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "enable_tower_duty": False, "enable_qualification_status": False},
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass, entry):
    with patch(
        "custom_components.airport_software.client.AirportSoftwareClient.async_get_status",
        return_value=[],
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_setup_restores_stored_cookies(hass, hass_storage):
    entry = _minimal_entry(hass)
    key, payload = _stored(entry, {"BookingSysAuth": "tok"})
    hass_storage[key] = payload

    await _setup(hass, entry)

    session = hass.data[DOMAIN][entry.entry_id]["session"]
    assert {m.key: m.value for m in session.cookie_jar} == {"BookingSysAuth": "tok"}


@pytest.mark.parametrize("data", [[], "x", {"a": 1}])
async def test_setup_ignores_corrupt_cookie_store(hass, hass_storage, data):
    entry = _minimal_entry(hass)
    key, payload = _stored(entry, data)
    hass_storage[key] = payload

    assert await async_load_cookies(cookie_store(hass, entry.entry_id)) == {}
    await _setup(hass, entry)


async def test_save_empty_cookies_removes_store(hass, hass_storage):
    store = cookie_store(hass, "abc")
    await async_save_cookies(store, {"BookingSysAuth": "tok"})
    assert hass_storage["airport_software.abc"]["data"] == {"BookingSysAuth": "tok"}

    await async_save_cookies(store, {})
    assert "airport_software.abc" not in hass_storage


async def test_remove_entry_deletes_stored_cookies(hass, hass_storage):
    entry = _minimal_entry(hass)
    key, payload = _stored(entry, {"BookingSysAuth": "tok"})
    hass_storage[key] = payload
    await _setup(hass, entry)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert key not in hass_storage


async def test_dashboard_script_is_served_and_loaded(hass):
    hass.http = SimpleNamespace(async_register_static_paths=AsyncMock())
    hass.config.components.add("frontend")

    with patch("custom_components.airport_software.frontend_setup.add_extra_js_url") as add_js:
        assert await async_setup(hass, {})

    (paths,) = hass.http.async_register_static_paths.await_args.args
    assert paths[0].url_path == "/airport_software/dashboard.js"
    assert Path(paths[0].path).is_file()
    version = json.loads((Path(paths[0].path).parents[1] / "manifest.json").read_text())["version"]
    add_js.assert_called_once_with(hass, f"/airport_software/dashboard.js?v={version}")


async def test_setup_without_frontend_does_nothing(hass):
    assert await async_setup(hass, {})


async def test_setup_session_identifies_the_integration(hass):
    entry = _minimal_entry(hass)
    await _setup(hass, entry)

    session = hass.data[DOMAIN][entry.entry_id]["session"]
    manifest = Path(__file__).parents[1] / "custom_components/airport_software/manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert session.headers["User-Agent"] == f"ha-airport-software/{version}"
