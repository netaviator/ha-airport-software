import datetime as dt
from dataclasses import replace

import pytest

from custom_components.airport_software.estimate import estimate_in_use
from custom_components.airport_software.models import AircraftStatus

SLOTS = (("Sofort", "10:00"), ("14:00", "Ende des Tages"))
FETCHED_AT = dt.datetime(2026, 1, 14, 7, 0)
STATUS = AircraftStatus(
    tail_number="D-ABCD", in_use=False, condition="ready", open_info_count=0,
    remaining_hours=1.0, remarks="", open_slots=SLOTS,
)


def at(hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 1, 14, hour, minute)


def test_keeps_fetched_value_before_first_boundary():
    assert estimate_in_use(STATUS, FETCHED_AT, at(9, 59)) == STATUS


@pytest.mark.parametrize("now", [at(10), at(13, 59)])
def test_reserved_between_slots(now):
    result = estimate_in_use(STATUS, FETCHED_AT, now)
    assert (result.in_use, result.estimated) == (True, True)


def test_free_again_at_next_slot():
    result = estimate_in_use(STATUS, FETCHED_AT, at(14))
    assert (result.in_use, result.estimated) == (False, True)


@pytest.mark.parametrize("slots", [None, ()])
def test_no_slots_keeps_fetched_value(slots):
    status = replace(STATUS, open_slots=slots)
    assert estimate_in_use(status, FETCHED_AT, at(15)) == status


def test_fetched_key_out_is_kept_without_boundary():
    status = replace(STATUS, in_use=True, open_slots=(("Sofort", "Ende des Tages"),))
    assert estimate_in_use(status, FETCHED_AT, at(15)) == status
