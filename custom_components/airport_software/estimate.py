"""Work out "in use" between fetches from today's open booking slots."""
from __future__ import annotations

import datetime as dt
from dataclasses import replace

from .models import AircraftStatus

_DAY_START = "Sofort"
_DAY_END = "Ende des Tages"
_MINUTES_PER_DAY = 24 * 60


def _minutes(value: str) -> int:
    if value == _DAY_START:
        return 0
    if value == _DAY_END:
        return _MINUTES_PER_DAY
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def estimate_in_use(
    status: AircraftStatus, fetched_at: dt.datetime, now: dt.datetime
) -> AircraftStatus:
    """The status as of `now`, for a status fetched earlier the same day.

    The fetched key status stands until a reservation starts or ends after the
    fetch. From then on, the aircraft counts as in use outside its open slots.
    """
    slots = [(_minutes(start), _minutes(end)) for start, end in status.open_slots or ()]
    fetched = fetched_at.hour * 60 + fetched_at.minute
    current = now.hour * 60 + now.minute
    passed = any(
        fetched < boundary <= current and boundary < _MINUTES_PER_DAY
        for slot in slots
        for boundary in slot
    )
    if not passed:
        return status
    is_open = any(start <= current < end for start, end in slots)
    return replace(status, in_use=not is_open, estimated=True)
