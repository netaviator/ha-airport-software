"""Data model for a single aircraft's status."""
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class AircraftStatus:
    tail_number: str
    in_use: bool
    condition: Literal["ready", "maintenance"]
    open_info_count: int
    remaining_hours: float
    remarks: str
    available_from_today: str | None = None
    free_rest_of_day: bool = False
    # Today's open slots as (from, until) page texts; None if not fetched.
    open_slots: tuple[tuple[str, str], ...] | None = None
    estimated: bool = False


@dataclass(frozen=True)
class TowerDutyStatus:
    on_duty: str | None
    note: str | None = None


@dataclass(frozen=True)
class QualificationStatus:
    label: str | None
    subcode: str | None
    end_date: str | None
    days_remaining: int | None
    severity: Literal["ok", "info", "warning", "issue"]
