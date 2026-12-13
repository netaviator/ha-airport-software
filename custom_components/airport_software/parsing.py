"""Pure-function HTML parsing for airport-software pages.

No network I/O lives here — client.py owns the HTTP layer and calls
into these functions with already-fetched response bodies.
"""
import datetime as dt
import html as html_module
import re
from dataclasses import replace

from .models import AircraftStatus, QualificationStatus, TowerDutyStatus

_HIDDEN_FIELD_RE = re.compile(r'<input[^>]*type="hidden"[^>]*>')
_NAME_RE = re.compile(r'name="([^"]+)"')
_VALUE_RE = re.compile(r'value="([^"]*)"')


def extract_hidden_fields(page_html: str) -> dict[str, str]:
    """Return {name: value} for every hidden <input> in an ASP.NET page."""
    fields: dict[str, str] = {}
    for match in _HIDDEN_FIELD_RE.finditer(page_html):
        tag = match.group(0)
        name_match = _NAME_RE.search(tag)
        if not name_match:
            continue
        value_match = _VALUE_RE.search(tag)
        fields[name_match.group(1)] = value_match.group(1) if value_match else ""
    return fields


_ERROR_DIV_RE = re.compile(r'<div id="ctl00_fehlertext" class="meldungen_err">')


def login_failed(response_html: str) -> bool:
    """True if a login POST response is the login page re-rendered with an error."""
    return bool(_ERROR_DIV_RE.search(response_html))


_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
_ZUSTAND_TABLE_RE = re.compile(
    r'<div id="ctl00_MainContentPlaceHolder_divZustand">\s*<table[^>]*>(.*?)</table>\s*</div>',
    re.DOTALL,
)
_INFO_COUNT_RE = re.compile(r"\((\d+)\s+Infos?\)")
_HOURS_RE = re.compile(r"(-?\d+):(\d+)")
_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


def _strip_tags(fragment: str) -> str:
    """Strip HTML tags from a fragment that has no embedded fake tags.

    Only safe to use on cells that don't contain tooltip onmouseover
    attributes with literal <p> tags inside them (see the remaining-hours
    cell, which uses _parse_remaining_hours instead for exactly this
    reason).
    """
    fragment = _BR_RE.sub("\n", fragment)
    fragment = _TAG_RE.sub("", fragment)
    return html_module.unescape(fragment).strip()


def _parse_remaining_hours(cell: str) -> float:
    """Extract HH:MM from the remaining-hours cell.

    Deliberately does NOT strip tags first: this cell's <a> tag carries an
    onmouseover="...showTip('<p>...</p>')..." attribute containing literal,
    unescaped <p> tags inside a JS string. A generic tag-stripper would stop
    at the first '>' inside that attribute and mangle the result. Searching
    directly for the digit:digit pattern sidesteps the problem entirely.
    """
    match = _HOURS_RE.search(cell)
    if not match:
        raise ValueError(f"could not parse remaining hours from cell: {cell!r}")
    sign_str, minutes_str = match.groups()
    negative = sign_str.startswith("-")
    hours = int(sign_str.lstrip("-"))
    total = round(hours + int(minutes_str) / 60, 2)
    return -total if negative else total


def _parse_row(row_html: str) -> AircraftStatus:
    cells = _CELL_RE.findall(row_html)
    if len(cells) != 5:
        raise ValueError(f"expected 5 cells in status row, got {len(cells)}: {row_html!r}")

    tail_number = _strip_tags(cells[0])
    in_use = "key_out.png" in cells[1]

    condition_text = _strip_tags(cells[2])
    if condition_text.startswith("Wartung"):
        condition = "maintenance"
        open_info_count = 0
    else:
        condition = "ready"
        info_match = _INFO_COUNT_RE.search(condition_text)
        open_info_count = int(info_match.group(1)) if info_match else 0

    remaining_hours = _parse_remaining_hours(cells[3])
    remarks = _strip_tags(cells[4])

    return AircraftStatus(
        tail_number=tail_number,
        in_use=in_use,
        condition=condition,
        open_info_count=open_info_count,
        remaining_hours=remaining_hours,
        remarks=remarks,
    )


def parse_status_table(page_html: str) -> list[AircraftStatus]:
    """Parse the aircraft status table into a list of AircraftStatus."""
    table_match = _ZUSTAND_TABLE_RE.search(page_html)
    if not table_match:
        raise ValueError("status table not found in page")
    rows = _ROW_RE.findall(table_match.group(1))
    data_rows = [row for row in rows if "<th" not in row]
    return [_parse_row(row) for row in data_rows]


_FLYNOW_TABLE_RE = re.compile(
    r'<div id="ctl00_MainContentPlaceHolder_divBookingList">\s*<table[^>]*>(.*?)</table>\s*</div>',
    re.DOTALL,
)
_IMMEDIATE_MARKER = "Sofort"
_END_OF_DAY_MARKER = "Ende des Tages"


def _time_to_minutes(value: str) -> int:
    hours_str, minutes_str = value.split(":")
    return int(hours_str) * 60 + int(minutes_str)


def _from_sort_key(available_from_text: str) -> int:
    """Sort key for a 'Verfuegbar ab' value, with 'Sofort' earliest of all."""
    if available_from_text == _IMMEDIATE_MARKER:
        return -1
    return _time_to_minutes(available_from_text)


def parse_flynow_slots(page_html: str) -> dict[str, tuple[tuple[str, str], ...]]:
    """Each aircraft's open slots today as (from, until) page texts."""
    table_match = _FLYNOW_TABLE_RE.search(page_html)
    if not table_match:
        raise ValueError("flynow table not found in page")
    slots_by_tail: dict[str, tuple[tuple[str, str], ...]] = {}
    for row in _ROW_RE.findall(table_match.group(1)):
        if "<th" in row:
            continue
        cells = _CELL_RE.findall(row)
        if len(cells) != 4:
            raise ValueError(f"expected 4 cells in flynow row, got {len(cells)}: {row!r}")
        tail_number, start, end = (_strip_tags(cell) for cell in cells[:3])
        slots_by_tail[tail_number] = slots_by_tail.get(tail_number, ()) + ((start, end),)
    return slots_by_tail


def parse_flynow_table(
    page_html: str, cutoff: str = "18:00"
) -> dict[str, tuple[str, bool]]:
    """Parse booking_flynow.aspx into {tail_number: (available_from_today, free_rest_of_day)}.

    Aircraft with no open slot for the rest of the day are simply absent
    from the source table, and therefore absent from this result — callers
    must treat a missing tail number as (None, False).

    An aircraft can appear as multiple rows (multiple open slots today,
    separated by a booking in between). free_rest_of_day is True only when
    EVERY one of its slots ends at "Ende des Tages" (in practice, exactly
    one slot) AND that slot's available-from time is at or before `cutoff`
    ("Sofort" always counts as before cutoff). Any slot with a specific end
    time means a booking exists later today, so the aircraft is not free
    for the *rest* of the day even if a later slot also runs to end of day.

    available_from_today is always the earliest available-from time across
    all of that aircraft's slots today, regardless of free_rest_of_day.
    """
    cutoff_minutes = _time_to_minutes(cutoff)
    slots_by_tail = parse_flynow_slots(page_html)

    result: dict[str, tuple[str, bool]] = {}
    for tail_number, slots in slots_by_tail.items():
        earliest_from_text = min(slots, key=lambda slot: _from_sort_key(slot[0]))[0]
        available_from_today = (
            "immediate" if earliest_from_text == _IMMEDIATE_MARKER else earliest_from_text
        )

        has_gap = any(until != _END_OF_DAY_MARKER for _, until in slots)
        if has_gap:
            free_rest_of_day = False
        else:
            eod_from_text = slots[0][0]
            within_cutoff = (
                eod_from_text == _IMMEDIATE_MARKER
                or _time_to_minutes(eod_from_text) <= cutoff_minutes
            )
            free_rest_of_day = within_cutoff

        result[tail_number] = (available_from_today, free_rest_of_day)

    return result


_GERMAN_MONTHS = {
    "Januar": 1, "Februar": 2, "März": 3, "April": 4, "Mai": 5, "Juni": 6,
    "Juli": 7, "August": 8, "September": 9, "Oktober": 10, "November": 11, "Dezember": 12,
}
_KALENDER_HEADER_RE = re.compile(r"Kalender: Flugleitung (\w+) (\d{4})")
_KALENDER_TABLE_RE = re.compile(
    r'<div id="ctl00_MainContentPlaceHolder_divKalenderList">\s*<table[^>]*>(.*?)</table>\s*</div>',
    re.DOTALL,
)
_DAY_HEADER_RE = re.compile(r"<th[^>]*>[^,<]*,\s*(\d{1,2})</th>")
_TIME_RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")
_TOOLTIP_NOTE_RE = re.compile(r"boxcontent\\'>([^<]*)<")


def _clean_duty_name(cell: str) -> str:
    """Extract the plain name text preceding any tooltip <a> link.

    Cells can look like "Beispiel, Max  <a ...tooltip markup...>" where the
    tooltip's onmouseover attribute contains literal, unescaped <p> tags —
    the same quirk as the remaining-hours cell in the overview table — so
    this takes everything before the <a rather than stripping all tags.
    """
    before_link = re.split(r"<a\s", cell)[0]
    return html_module.unescape(before_link).strip()


def _extract_duty_note(cell: str) -> str | None:
    match = _TOOLTIP_NOTE_RE.search(cell)
    return html_module.unescape(match.group(1)).strip() if match else None


def parse_tower_duty(page_html: str, now: dt.datetime) -> TowerDutyStatus | None:
    """Who is on Flugleitung (tower) duty at `now`."""
    header_match = _KALENDER_HEADER_RE.search(page_html)
    if not header_match:
        return None
    month = _GERMAN_MONTHS.get(header_match.group(1))
    year = int(header_match.group(2))
    if month is None:
        return None

    table_match = _KALENDER_TABLE_RE.search(page_html)
    if not table_match:
        return None

    for row in _ROW_RE.findall(table_match.group(1)):
        day_match = _DAY_HEADER_RE.search(row)
        if not day_match:
            continue
        try:
            row_date = dt.date(year, month, int(day_match.group(1)))
        except ValueError:
            continue
        if row_date != now.date():
            continue

        cells = _CELL_RE.findall(row)
        for i in range(0, len(cells) - 1, 2):
            time_match = _TIME_RANGE_RE.search(cells[i])
            if not time_match:
                continue
            start_h, start_m, end_h, end_m = (int(g) for g in time_match.groups())
            start = dt.time(start_h, start_m)
            current = now.time()
            in_window = (
                current >= start
                if end_h == 24
                else start <= current <= dt.time(end_h, end_m)
            )
            if in_window:
                name_cell = cells[i + 1]
                return TowerDutyStatus(
                    on_duty=_clean_duty_name(name_cell),
                    note=_extract_duty_note(name_cell),
                )
        return TowerDutyStatus(on_duty=None, note=None)

    return None


_QUALIFICATION_TABLE_RE = re.compile(
    r'<table[^>]*id="ctl00_MainContentPlaceHolder_grdAuswahl"[^>]*>(.*?)</table>',
    re.DOTALL,
)
_NEVER_EXPIRES = dt.date(9999, 12, 31)
_INFO_THRESHOLD_DAYS = 30
_WARNING_THRESHOLD_DAYS = 14


def _parse_german_date(value: str) -> dt.date:
    day, month, year = value.split(".")
    return dt.date(int(year), int(month), int(day))


def _classify_severity(days_remaining: int | None) -> str:
    if days_remaining is None:
        return "ok"
    if days_remaining < 0:
        return "issue"
    if days_remaining <= _WARNING_THRESHOLD_DAYS:
        return "warning"
    if days_remaining <= _INFO_THRESHOLD_DAYS:
        return "info"
    return "ok"


def parse_qualification_status(page_html: str, today: dt.date) -> QualificationStatus | None:
    """The soonest-expiring (or already-expired) qualification/license item.

    Returns None if the qualification table isn't present in the page at
    all (parse failure). Returns a QualificationStatus with every field
    None (except severity="ok") if the table is present but every entry
    never expires (Ende == 31.12.9999).
    """
    table_match = _QUALIFICATION_TABLE_RE.search(page_html)
    if not table_match:
        return None

    candidates: list[tuple[dt.date, str, str]] = []
    for row in _ROW_RE.findall(table_match.group(1)):
        if "<th" in row:
            continue
        cells = _CELL_RE.findall(row)
        if len(cells) != 5:
            continue
        label = _strip_tags(cells[0])
        end_date = _parse_german_date(_strip_tags(cells[2]))
        subcode = _strip_tags(cells[4])
        if end_date == _NEVER_EXPIRES:
            continue
        candidates.append((end_date, label, subcode))

    if not candidates:
        return QualificationStatus(
            label=None, subcode=None, end_date=None, days_remaining=None, severity="ok"
        )

    end_date, label, subcode = min(candidates, key=lambda c: c[0])
    days_remaining = (end_date - today).days
    return QualificationStatus(
        label=label,
        subcode=subcode,
        end_date=end_date.isoformat(),
        days_remaining=days_remaining,
        severity=_classify_severity(days_remaining),
    )


def refresh_qualification(
    qualification: QualificationStatus, today: dt.date
) -> QualificationStatus:
    """The same item with days remaining and severity as of `today`."""
    if qualification.end_date is None:
        return qualification
    days_remaining = (dt.date.fromisoformat(qualification.end_date) - today).days
    return replace(
        qualification,
        days_remaining=days_remaining,
        severity=_classify_severity(days_remaining),
    )
