"""Stateful HTTP client for an airport-software instance."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TypeVar

import aiohttp
from yarl import URL

from .parsing import (
    extract_hidden_fields,
    login_failed,
    parse_flynow_slots,
    parse_flynow_table,
    parse_qualification_status,
    parse_status_table,
    parse_tower_duty,
)
from .models import AircraftStatus, QualificationStatus

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")

_LOGIN_PATH = "/login/login.aspx"
_OVERVIEW_PATH = "/internal/booking_overview.aspx"
_FLYNOW_PATH = "/internal/booking_flynow.aspx"
_KALENDER_PATH = "/internal/kalender.aspx"
_MYCODE_PATH = "/internal/mycode.aspx"
_LOGIN_MARKER = 'id="ctl00_MainContentPlaceHolder_txtUserName"'
_AUTH_COOKIE = "BookingSysAuth"
_FLUGLTG_SELECTED_MARKER = 'selected="selected" value="FLUGLTG"'

_POST_FIELD_ORDER = [
    "__EVENTTARGET",
    "__EVENTARGUMENT",
    "__VIEWSTATE",
    "__VIEWSTATEGENERATOR",
    "__EVENTVALIDATION",
    "ctl00$MainContentPlaceHolder$txtUserName",
    "ctl00$MainContentPlaceHolder$txtPassword",
    "ctl00$MainContentPlaceHolder$chkRememberMe",
    "ctl00$txtSequenz",
    "ctl00$txtGUID",
    "ctl00$TabOk",
]


class InvalidAuth(Exception):
    """Raised when the site rejects the configured credentials."""


class ParseError(Exception):
    """Raised when a successfully-fetched page doesn't have the structure we

    expect to parse (e.g. a calendar page that doesn't cover today, or a
    qualification page missing its status table). This is distinct from the
    parser's normal "no data" results (nobody on duty right now, no
    qualification is close to expiring) — those are real answers, not
    failures, and are returned as data rather than raised. Raising here
    (instead of returning None as data) lets the coordinator treat it as a
    failed update, so it keeps the last known-good value instead of
    overwriting it with blank data.
    """


class AirportSoftwareClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password: str,
        enable_free_rest_of_day: bool = True,
        free_rest_of_day_cutoff: str = "18:00",
        stored_cookies: dict[str, str] | None = None,
        on_cookies_changed: Callable[[dict[str, str]], Awaitable[None]] | None = None,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._enable_free_rest_of_day = enable_free_rest_of_day
        self._free_rest_of_day_cutoff = free_rest_of_day_cutoff
        self._on_cookies_changed = on_cookies_changed
        self._reported_cookies = dict(stored_cookies or {})
        if stored_cookies:
            session.cookie_jar.update_cookies(stored_cookies, URL(self._base_url))
        self._authenticated = _AUTH_COOKIE in self._reported_cookies
        # Restored cookies are unverified until they have produced one good page.
        self._unverified_restore = self._authenticated
        self._auth_failed = False
        # This is a stateful ASP.NET WebForms session (__VIEWSTATE /
        # __EVENTVALIDATION postbacks) that assumes one page navigation at
        # a time, like a single browser tab. The status/tower-duty/
        # qualification coordinators share this one client and poll on
        # independent timers, so without this lock two of them can
        # interleave GET/POST requests on the same session -- exactly the
        # traffic pattern that trips server-side "invalid page context"
        # errors a normal browsing session would never produce.
        self._lock = asyncio.Lock()

    async def async_get_status(self) -> list[AircraftStatus]:
        return await self._async_run(self._async_read_status)

    async def async_get_tower_duty_page(self, now: dt.datetime) -> str:
        """The Flugleitung calendar page, checked to cover `now`."""
        return await self._async_run(lambda: self._async_read_tower_page(now))

    async def async_get_next_expiring_qualification(
        self, today: dt.date
    ) -> QualificationStatus:
        return await self._async_run(lambda: self._async_read_qualification(today))

    async def _async_run(self, operation: Callable[[], Awaitable[_T]]) -> _T:
        """Run one page sequence, exclusively and with a usable session."""
        async with self._lock:
            if self._auth_failed:
                raise InvalidAuth("airport-software previously rejected these credentials")
            try:
                if not self._authenticated:
                    await self._async_login("no stored cookies")
                result = await self._async_run_recovering(operation)
            except InvalidAuth:
                await self._async_report_cookies({})
                raise
            self._unverified_restore = False
            await self._async_report_cookies(self._current_cookies())
            return result

    async def _async_run_recovering(self, operation: Callable[[], Awaitable[_T]]) -> _T:
        try:
            return await operation()
        except (ValueError, ParseError):
            if not self._unverified_restore:
                raise
            self._session.cookie_jar.clear()
            await self._async_login("stale cookies")
            return await operation()

    def _current_cookies(self) -> dict[str, str]:
        return {morsel.key: morsel.value for morsel in self._session.cookie_jar}

    async def _async_report_cookies(self, cookies: dict[str, str]) -> None:
        if self._on_cookies_changed is None or cookies == self._reported_cookies:
            return
        await self._on_cookies_changed(cookies)
        self._reported_cookies = cookies

    async def _async_read_status(self) -> list[AircraftStatus]:
        overview_html = await self._async_fetch_with_relogin(_OVERVIEW_PATH)
        statuses = parse_status_table(overview_html)
        if not self._enable_free_rest_of_day:
            return statuses

        flynow_html = await self._async_fetch_with_relogin(_FLYNOW_PATH)
        flynow_data = parse_flynow_table(flynow_html, cutoff=self._free_rest_of_day_cutoff)
        slots = parse_flynow_slots(flynow_html)
        return [
            replace(
                status,
                available_from_today=flynow_data.get(status.tail_number, (None, False))[0],
                free_rest_of_day=flynow_data.get(status.tail_number, (None, False))[1],
                open_slots=slots.get(status.tail_number, ()),
            )
            for status in statuses
        ]

    async def _async_read_tower_page(self, now: dt.datetime) -> str:
        page_html = await self._async_fetch_with_relogin(_KALENDER_PATH)
        if _FLUGLTG_SELECTED_MARKER not in page_html:
            page_html = await self._async_select_flugleitung_calendar(page_html)

        if parse_tower_duty(page_html, now) is None:
            _LOGGER.debug("Flugleitung calendar page that failed to parse: %s", page_html)
            raise ParseError("could not find today's date on the Flugleitung calendar page")
        return page_html

    async def _async_read_qualification(self, today: dt.date) -> QualificationStatus:
        page_html = await self._async_fetch_with_relogin(_MYCODE_PATH)
        qualification = parse_qualification_status(page_html, today)
        if qualification is None:
            _LOGGER.debug("mycode page that failed to parse: %s", page_html)
            raise ParseError("could not find the qualification status table on the mycode page")
        return qualification

    async def _async_select_flugleitung_calendar(self, page_html: str) -> str:
        url = f"{self._base_url}{_KALENDER_PATH}"
        fields = extract_hidden_fields(page_html)
        fields["__EVENTTARGET"] = "ctl00$MainContentPlaceHolder$cmdPruefe"
        fields["__EVENTARGUMENT"] = ""
        fields["ctl00$MainContentPlaceHolder$lstKalender"] = "FLUGLTG"
        async with self._session.post(url, data=fields) as response:
            return await response.text()

    async def _async_fetch_with_relogin(self, path: str) -> str:
        """Fetch a page, re-authenticating once if the session has expired.

        Each page is checked (and re-fetched after a fresh login) on its
        own, immediately after it comes back — never fetched speculatively
        ahead of that check. Fetching pages as a pair and only checking
        afterward would, on an expired session, waste a fetch of the
        *second* page before discovering the *first* page bounced to the
        login screen, then fetch the second page again post-relogin.
        """
        page_html = await self._async_fetch(path)
        if self._looks_like_login_page(page_html):
            await self._async_login("session expired")
            page_html = await self._async_fetch(path)
            if self._looks_like_login_page(page_html):
                self._authenticated = False
                self._auth_failed = True
                raise InvalidAuth("still bounced to login after re-authenticating")
        return page_html

    async def _async_fetch(self, path: str) -> str:
        url = f"{self._base_url}{path}"
        async with self._session.get(url) as response:
            return await response.text()

    @staticmethod
    def _looks_like_login_page(page_html: str) -> bool:
        return _LOGIN_MARKER in page_html

    async def _async_login(self, reason: str) -> None:
        _LOGGER.info("Logging in to airport-software (%s)", reason)
        login_url = f"{self._base_url}{_LOGIN_PATH}"

        async with self._session.get(login_url) as response:
            page_html = await response.text()

        fields = extract_hidden_fields(page_html)
        fields["__EVENTTARGET"] = "ctl00$MainContentPlaceHolder$cmdLogin"
        fields["__EVENTARGUMENT"] = ""
        fields["ctl00$MainContentPlaceHolder$txtUserName"] = self._username
        fields["ctl00$MainContentPlaceHolder$txtPassword"] = self._password
        fields["ctl00$MainContentPlaceHolder$chkRememberMe"] = "on"
        fields.pop("ctl00$MainContentPlaceHolder$cmdLogin", None)

        missing = [key for key in _POST_FIELD_ORDER if key not in fields]
        if missing:
            raise ValueError(f"login page missing expected fields: {missing}")

        body = {key: fields[key] for key in _POST_FIELD_ORDER}

        headers = {
            "Referer": login_url,
            "Origin": self._base_url,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            ),
            "Cache-Control": "max-age=0",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        }

        async with self._session.post(login_url, data=body, headers=headers) as response:
            result_html = await response.text()

        if login_failed(result_html):
            self._authenticated = False
            self._auth_failed = True
            raise InvalidAuth("airport-software rejected the configured credentials")

        self._authenticated = True
        self._unverified_restore = False
