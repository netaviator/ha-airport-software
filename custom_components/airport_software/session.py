"""The HTTP session used to talk to the booking site."""
from __future__ import annotations

import aiohttp

# Name the integration as the caller instead of the HTTP library. Keep the
# version in step with manifest.json (a test checks it).
USER_AGENT = "ha-airport-software/0.2.1"


def create_session() -> aiohttp.ClientSession:
    """A dedicated session, so login cookies never mix with other integrations."""
    return aiohttp.ClientSession(headers={"User-Agent": USER_AGENT})
