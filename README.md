# airport-software Home Assistant Integration

Reports aircraft status from an [airport-software](https://www.airport-software.com)
reservation system instance into Home Assistant.

## What you get

Per aircraft (one HA device per tail number), always:

- `binary_sensor.<tail>_in_use` — on when the aircraft's key is checked out
  (at fetch time) or the aircraft is reserved (estimate between fetches);
  attributes `source` and `last_fetched`
- `sensor.<tail>_condition` — `ready` or `maintenance`, with `open_info_count`
  and `remarks` attributes
- `sensor.<tail>_remaining_hours` — hours remaining to the next inspection
  (can be negative if overdue)

Optionally (each on by default, toggle off during setup if you don't want
them):

- `binary_sensor.<tail>_free_rest_of_day` — on only if the aircraft has no
  further booking today AND becomes available at or before your configured
  cutoff time (default 18:00). The actual available-from time (e.g.
  "immediate" or an `HH:MM` time) is always available as the
  `available_from` attribute, even when the boolean is off because it's
  past the cutoff.
- `sensor.tower_duty_now` — who's currently on Flugleitung (tower) duty,
  club-wide (not per-aircraft), resolved from the tower duty calendar.
  State is the on-duty name(s), or `"none"` if today's schedule has a gap
  right now. A `note` attribute carries any partial-coverage caveat shown
  on the site (e.g. "until 14:00").
- `sensor.next_expiring_qualification` — days remaining until your
  soonest-expiring license/qualification/medical item (negative if already
  past due). A `severity` attribute is `ok` (>30 days or never expires),
  `info` (≤30 days), `warning` (≤14 days), or `issue` (past due), with
  `label`, `subcode`, and `end_date` attributes for the specific item.

Both of these keep showing their last known value if a poll can't confirm
the current status (e.g. a transient hiccup fetching or parsing the
calendar/qualification page) instead of blanking out — they only go
`unavailable` if the very first fetch after startup fails.

### When data is fetched

The integration asks the site for as little as possible (about 9 page requests
a day, Home Assistant local time):

| Data | Fetched | In between |
|------|---------|------------|
| Aircraft status | 07:00, 12:00, 15:00 | "in use" is estimated from reservations, the rest stays |
| Tower duty | once a day, from 07:00 | who is on duty is worked out from the saved calendar |
| Qualification | once a day, from 07:00 | remaining days follow the date |

The times are approximate: each scheduled fetch runs at a minute within that
hour which varies by installation and day. A failed fetch is retried hourly
until 21:00. Nothing is scheduled between 22:00
and 06:00. A restart or reload fetches once. For a fresh value at any time, call
`homeassistant.update_entity` on one of the entities (for example from a
dashboard button). The entry's "disable polling" option stops all scheduled
fetches.

The estimate keeps the fetched key status until the next reservation starts or
ends, then follows the reservations. It cannot see late returns, no-shows,
spontaneous flights or bookings changed since the last fetch, and it needs the
"free for the rest of the day" feature, which provides the reservation times.

### Login

The integration ticks "Remember me" and stores the login cookies in Home
Assistant's `.storage` directory, so it does not log in again after a restart.
Those cookies give access to your account. They are deleted when the password is
rejected, on re-authentication and when you remove the integration.

## Dashboard

The integration ships a dashboard that builds itself from your aircraft. Go to
**Settings → Dashboards → Add dashboard** and pick **Airport software** under
community dashboards. If it is not listed, reload the browser page. You can also
create an empty dashboard and set this in its raw configuration editor:

```yaml
strategy:
  type: custom:airport-software
```

"Refresh aircraft" fetches the aircraft status from the site right away.

## Installation

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=netaviator&repository=ha-airport-software&category=integration)

### Add the repository to HACS

1. Click the badge above — it opens your Home Assistant instance with the
   "Add custom repository" dialog already filled in (owner, repository, and
   category), so you just need to confirm.
2. If the badge doesn't work for you (e.g. My Home Assistant isn't linked
   to this instance), add it manually instead:
   - In Home Assistant, go to **HACS**.
   - Click the **⋮** (three-dot) menu in the top right → **Custom
     repositories**.
   - Repository: `https://github.com/netaviator/ha-airport-software`
   - Category: **Integration**
   - Click **Add**.

### Install and configure

3. In HACS, search for **airport-software** and install it.
4. Restart Home Assistant.
5. Go to **Settings → Devices & Services → Add Integration**, search for
   "airport-software", and enter your club's base URL, member number, and
   password.
6. Optionally adjust or disable the "free for the rest of the day" cutoff,
   tower duty, and qualification status features during setup.

## Releasing

1. Set `version` in `custom_components/airport_software/manifest.json`, commit
   and push.
2. Tag that commit with the same number and push the tag:
   `git tag v0.2.0 && git push origin v0.2.0`

GitHub Actions then runs the tests, checks that tag and version match, and
publishes a release with `airport_software.zip`. For a manual install, unpack
it into `config/custom_components/airport_software/` and restart Home Assistant.

## A note on credentials

This integration logs in with your real member credentials on every
re-authentication. **Repeated failed logins can lock your account** — the
integration is designed to stop polling immediately (and prompt you to
re-enter your password) on the very first rejected login, rather than
retrying, but you should still double check your credentials carefully
when first setting this up.

## Manual verification (not part of the automated test suite)

Automated tests never perform a live login, to avoid any risk of locking a
real account. Before relying on this integration, verify once by hand:

1. Configure the integration with your real base URL, member number, and
   password.
2. Confirm entities appear for each aircraft and their values match what
   you see on the site's own booking overview and "Heute verfügbar" pages.
3. If enabled, confirm `sensor.tower_duty_now` matches the Flugleitung
   calendar and `sensor.next_expiring_qualification` matches your own
   "Berechtigungsstatus" page.
