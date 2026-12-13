import asyncio
import datetime as dt
import logging
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aioresponses import aioresponses, CallbackResult
from yarl import URL as YarlURL

from tests.conftest import load_fixture
from custom_components.airport_software.client import AirportSoftwareClient, InvalidAuth, ParseError
from custom_components.airport_software.models import TowerDutyStatus, QualificationStatus
from custom_components.airport_software.parsing import parse_tower_duty

BASE_URL = "https://example.test"
LOGIN_URL = f"{BASE_URL}/login/login.aspx"
OVERVIEW_URL = f"{BASE_URL}/internal/booking_overview.aspx"
FLYNOW_URL = f"{BASE_URL}/internal/booking_flynow.aspx"
KALENDER_URL = f"{BASE_URL}/internal/kalender.aspx"
MYCODE_URL = f"{BASE_URL}/internal/mycode.aspx"


async def test_async_get_status_merges_overview_and_flynow_by_default():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    overview_page = load_fixture("booking_overview.html")
    flynow_page = load_fixture("booking_flynow.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(OVERVIEW_URL, body=overview_page)
        mocked.get(FLYNOW_URL, body=flynow_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            statuses = await client.async_get_status()

    by_tail = {s.tail_number: s for s in statuses}
    assert len(statuses) == 4
    assert by_tail["D-ABCD"].available_from_today == "immediate"
    assert by_tail["D-ABCD"].free_rest_of_day is True
    assert by_tail["D-IJKL"].free_rest_of_day is False  # available only from 20:00
    # D-MNOP is absent from the flynow fixture entirely -> defaults apply
    assert by_tail["D-MNOP"].available_from_today is None
    assert by_tail["D-MNOP"].free_rest_of_day is False


async def test_async_get_status_respects_custom_cutoff():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    overview_page = load_fixture("booking_overview.html")
    flynow_page = load_fixture("booking_flynow.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(OVERVIEW_URL, body=overview_page)
        mocked.get(FLYNOW_URL, body=flynow_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(
                session, BASE_URL, "1234", "secret", free_rest_of_day_cutoff="20:30"
            )
            statuses = await client.async_get_status()

    by_tail = {s.tail_number: s for s in statuses}
    assert by_tail["D-IJKL"].free_rest_of_day is True  # 20:00 <= 20:30 cutoff now


async def test_async_get_status_skips_flynow_when_disabled():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    overview_page = load_fixture("booking_overview.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(OVERVIEW_URL, body=overview_page)
        # No FLYNOW_URL mock registered: if the client tried to fetch it,
        # aioresponses would raise ClientConnectionError, failing this test.

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(
                session, BASE_URL, "1234", "secret", enable_free_rest_of_day=False
            )
            statuses = await client.async_get_status()

    by_tail = {s.tail_number: s for s in statuses}
    assert by_tail["D-ABCD"].available_from_today is None
    assert by_tail["D-ABCD"].free_rest_of_day is False


async def test_async_get_status_raises_invalid_auth_on_rejected_credentials():
    login_page = load_fixture("login_page.html")
    login_invalid = load_fixture("login_response_invalid.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_invalid)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "wrong")
            with pytest.raises(InvalidAuth):
                await client.async_get_status()


async def test_async_get_status_does_not_retry_login_after_invalid_auth():
    """A second call must not silently re-attempt login with the same bad password."""
    login_page = load_fixture("login_page.html")
    login_invalid = load_fixture("login_response_invalid.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_invalid)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "wrong")
            with pytest.raises(InvalidAuth):
                await client.async_get_status()
            # No more mocked responses registered: a second network attempt
            # here would raise aioresponses.ClientConnectionError, not
            # InvalidAuth — proving the caller (coordinator) is the one
            # responsible for not calling again, not the client retrying.
            with pytest.raises(InvalidAuth):
                await client.async_get_status()


async def test_async_get_status_relogs_in_when_session_expires():
    """If a fetch bounces back to the login page, log in again once and retry."""
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    overview_page = load_fixture("booking_overview.html")
    flynow_page = load_fixture("booking_flynow.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(OVERVIEW_URL, body=login_page)  # session already "expired"
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(OVERVIEW_URL, body=overview_page)
        mocked.get(FLYNOW_URL, body=flynow_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            statuses = await client.async_get_status()

    assert len(statuses) == 4


async def test_async_login_sends_correct_eventtarget_and_omits_cmdlogin():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    overview_page = load_fixture("booking_overview.html")
    flynow_page = load_fixture("booking_flynow.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(OVERVIEW_URL, body=overview_page)
        mocked.get(FLYNOW_URL, body=flynow_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            await client.async_get_status()

        requests_made = mocked.requests[("POST", YarlURL(LOGIN_URL))]
        sent_data = requests_made[0].kwargs["data"]

    assert sent_data["__EVENTTARGET"] == "ctl00$MainContentPlaceHolder$cmdLogin"
    assert sent_data["__EVENTARGUMENT"] == ""
    assert sent_data["ctl00$MainContentPlaceHolder$txtUserName"] == "1234"
    assert sent_data["ctl00$MainContentPlaceHolder$txtPassword"] == "secret"
    assert "ctl00$MainContentPlaceHolder$cmdLogin" not in sent_data
    assert sent_data["ctl00$MainContentPlaceHolder$chkRememberMe"] == "on"
    keys = list(sent_data)
    assert keys.index("ctl00$MainContentPlaceHolder$chkRememberMe") == (
        keys.index("ctl00$MainContentPlaceHolder$txtPassword") + 1
    )


async def test_login_is_logged_with_reason_and_without_secrets(caplog):
    caplog.set_level(logging.INFO)
    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=load_fixture("login_page.html"))
        mocked.post(LOGIN_URL, body=load_fixture("login_response_success.html"))
        mocked.get(OVERVIEW_URL, body=load_fixture("booking_overview.html"))
        mocked.get(FLYNOW_URL, body=load_fixture("booking_flynow.html"))

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            await client.async_get_status()

    assert "no stored cookies" in caplog.text
    assert "secret" not in caplog.text


async def test_async_get_tower_duty_switches_calendar_type_if_needed():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    wrong_type_page = load_fixture("kalender_wrong_type.html")
    correct_page = load_fixture("kalender.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(KALENDER_URL, body=wrong_type_page)
        mocked.post(KALENDER_URL, body=correct_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            result = await client.async_get_tower_duty_page(dt.datetime(2026, 1, 14, 10, 0))

    assert parse_tower_duty(result, dt.datetime(2026, 1, 14, 10, 0)) == TowerDutyStatus(
        on_duty="Mustermann, Erika", note=None
    )


async def test_async_get_tower_duty_skips_switch_when_already_selected():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    correct_page = load_fixture("kalender.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(KALENDER_URL, body=correct_page)
        # No POST to KALENDER_URL registered: if the client tried to switch
        # calendar type anyway, aioresponses would raise, failing this test.

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            result = await client.async_get_tower_duty_page(dt.datetime(2026, 1, 14, 10, 0))

    assert parse_tower_duty(result, dt.datetime(2026, 1, 14, 10, 0)) == TowerDutyStatus(
        on_duty="Mustermann, Erika", note=None
    )


async def test_async_get_tower_duty_raises_parse_error_when_date_not_on_page():
    """A page fetch that succeeds but doesn't cover `now`'s date (e.g. the

    calendar view momentarily rendered a different month) must not be
    mistaken for real "nobody on duty" data -- it has to surface as a
    failed update so the coordinator keeps the last known-good value
    instead of overwriting it with blank data.
    """
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    correct_page = load_fixture("kalender.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(KALENDER_URL, body=correct_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            with pytest.raises(ParseError):
                # kalender.html only covers January 14-15, 2026.
                await client.async_get_tower_duty_page(dt.datetime(2026, 1, 16, 10, 0))


async def test_async_get_next_expiring_qualification_raises_parse_error_when_table_missing():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(MYCODE_URL, body="<html><body>no qualification table here</body></html>")

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            with pytest.raises(ParseError):
                await client.async_get_next_expiring_qualification(dt.date(2026, 1, 1))


async def test_concurrent_public_calls_never_overlap_requests_on_the_session():
    """This is a stateful ASP.NET WebForms session (__VIEWSTATE,

    __EVENTVALIDATION postbacks): it assumes one page navigation at a time,
    the way a single browser tab would use it. Home Assistant runs the
    status/tower-duty/qualification coordinators as independent timers
    sharing one client and one login, so nothing stops two of them firing
    at once and interleaving GET/POST requests on that one session -- which
    is exactly the kind of traffic pattern that gets an account flagged for
    "invalid page context" errors server-side. The client must serialize
    its own public calls so only one page-fetch sequence is ever in flight,
    regardless of how many coordinators call in at once.
    """
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    overview_page = load_fixture("booking_overview.html")
    flynow_page = load_fixture("booking_flynow.html")
    mycode_page = load_fixture("mycode.html")

    in_flight = 0
    max_in_flight = 0

    def make_callback(body):
        async def callback(url, **kwargs):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return CallbackResult(body=body)

        return callback

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, callback=make_callback(login_page), repeat=True)
        mocked.post(LOGIN_URL, callback=make_callback(login_success), repeat=True)
        mocked.get(OVERVIEW_URL, callback=make_callback(overview_page), repeat=True)
        mocked.get(FLYNOW_URL, callback=make_callback(flynow_page), repeat=True)
        mocked.get(MYCODE_URL, callback=make_callback(mycode_page), repeat=True)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            await asyncio.gather(
                client.async_get_status(),
                client.async_get_next_expiring_qualification(dt.date(2026, 1, 1)),
            )

    assert max_in_flight == 1


async def test_async_get_next_expiring_qualification_returns_parsed_result():
    login_page = load_fixture("login_page.html")
    login_success = load_fixture("login_response_success.html")
    mycode_page = load_fixture("mycode.html")

    with aioresponses() as mocked:
        mocked.get(LOGIN_URL, body=login_page)
        mocked.post(LOGIN_URL, body=login_success)
        mocked.get(MYCODE_URL, body=mycode_page)

        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(session, BASE_URL, "1234", "secret")
            result = await client.async_get_next_expiring_qualification(dt.date(2026, 1, 1))

    # mycode.html has two real end dates now ("Nachtflug" 08.03.2026 and
    # "Medical Class II" 20.03.2026); the earlier one always wins.
    assert result.label == "Nachtflug"
    assert result.severity == "ok"


def _mock_login(mocked, response="login_response_success.html"):
    mocked.get(LOGIN_URL, body=load_fixture("login_page.html"))
    mocked.post(LOGIN_URL, body=load_fixture(response))


def _login_posts(mocked):
    return len(mocked.requests.get(("POST", YarlURL(LOGIN_URL)), []))


async def _status_with_restored_cookies(overview_bodies, **kwargs):
    """Run async_get_status with restored cookies; return (statuses, login POSTs)."""
    with aioresponses() as mocked:
        _mock_login(mocked)
        for body in overview_bodies:
            mocked.get(OVERVIEW_URL, body=body)
        mocked.get(FLYNOW_URL, body=load_fixture("booking_flynow.html"))
        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(
                session, BASE_URL, "1234", "secret",
                stored_cookies={"BookingSysAuth": "tok"}, **kwargs,
            )
            statuses = await client.async_get_status()
        return statuses, _login_posts(mocked)


async def test_restored_cookies_skip_login():
    statuses, posts = await _status_with_restored_cookies(
        [load_fixture("booking_overview.html")]
    )
    assert len(statuses) == 4
    assert posts == 0


async def test_rejected_restored_cookies_log_in_once():
    _, posts = await _status_with_restored_cookies(
        [load_fixture("login_page.html"), load_fixture("booking_overview.html")]
    )
    assert posts == 1


async def test_unparseable_page_on_restored_cookies_logs_in_fresh_once():
    statuses, posts = await _status_with_restored_cookies(
        ["<html></html>", load_fixture("booking_overview.html")]
    )
    assert len(statuses) == 4
    assert posts == 1


async def test_unparseable_page_after_fresh_login_does_not_log_in_again():
    with aioresponses() as mocked:
        _mock_login(mocked)
        mocked.get(OVERVIEW_URL, body="<html></html>", repeat=True)
        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(
                session, BASE_URL, "1234", "secret",
                stored_cookies={"BookingSysAuth": "tok"},
            )
            with pytest.raises(ValueError):
                await client.async_get_status()
            with pytest.raises(ValueError):
                await client.async_get_status()
        assert _login_posts(mocked) == 1


async def test_changed_cookies_are_reported_once():
    callback = AsyncMock()
    with aioresponses() as mocked:
        mocked.get(OVERVIEW_URL, body=load_fixture("booking_overview.html"), repeat=True)
        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(
                session, BASE_URL, "1234", "secret", enable_free_rest_of_day=False,
                stored_cookies={"BookingSysAuth": "old"}, on_cookies_changed=callback,
            )
            await client.async_get_status()
            callback.assert_not_awaited()
            session.cookie_jar.update_cookies({"BookingSysAuth": "new"}, YarlURL(BASE_URL))
            await client.async_get_status()
            await client.async_get_status()
    callback.assert_awaited_once_with({"BookingSysAuth": "new"})


async def test_rejected_credentials_clear_stored_cookies():
    callback = AsyncMock()
    with aioresponses() as mocked:
        mocked.get(OVERVIEW_URL, body=load_fixture("login_page.html"))
        _mock_login(mocked, "login_response_invalid.html")
        async with aiohttp.ClientSession() as session:
            client = AirportSoftwareClient(
                session, BASE_URL, "1234", "secret",
                stored_cookies={"BookingSysAuth": "tok"}, on_cookies_changed=callback,
            )
            with pytest.raises(InvalidAuth):
                await client.async_get_status()
    callback.assert_awaited_with({})
