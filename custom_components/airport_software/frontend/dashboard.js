/** Dashboard strategy: builds a dashboard from this integration's entities. */
const DOMAIN = "airport_software";
const AIRCRAFT_KEYS = ["free_rest_of_day", "in_use", "condition", "remaining_hours"];
const CLUB_KEYS = ["tower_duty_now", "next_expiring_qualification"];
const EXTRA_STATE_CONTENT = {
  free_rest_of_day: ["state", "available_from"],
  in_use: ["state", "source"],
};

const tile = (entry) => ({
  type: "tile",
  entity: entry.entity_id,
  ...(EXTRA_STATE_CONTENT[entry.translation_key] && {
    state_content: EXTRA_STATE_CONTENT[entry.translation_key],
  }),
});

const pick = (entries, keys) =>
  keys.flatMap((key) => entries.filter((entry) => entry.translation_key === key));

const heading = (text, icon) => ({ type: "heading", heading: text, icon });

function statusCards(statusEntity) {
  if (!statusEntity) return [];
  const fetched = `state_attr('${statusEntity}', 'last_fetched')`;
  return [
    {
      type: "button",
      name: "Refresh aircraft",
      icon: "mdi:refresh",
      tap_action: {
        action: "perform-action",
        perform_action: "homeassistant.update_entity",
        target: { entity_id: [statusEntity] },
      },
    },
    {
      type: "markdown",
      content: `Last fetched {{ as_timestamp(${fetched}) | timestamp_custom('%d.%m. %H:%M') }}`,
    },
  ];
}

function aircraftSections(hass, entries) {
  const deviceIds = [...new Set(entries.map((entry) => entry.device_id).filter(Boolean))];
  return deviceIds
    .map((id) => {
      const device = hass.devices[id] ?? {};
      return { id, name: device.name_by_user || device.name || id };
    })
    .sort((a, b) => a.name.localeCompare(b.name))
    .map(({ id, name }) => ({
      type: "grid",
      cards: [
        heading(name, "mdi:airplane"),
        ...pick(entries.filter((entry) => entry.device_id === id), AIRCRAFT_KEYS).map(tile),
      ],
    }));
}

export function buildDashboard(hass) {
  const entries = Object.values(hass.entities).filter(
    (entry) => entry.platform === DOMAIN && !entry.hidden
  );
  const aircraft = aircraftSections(hass, entries);
  const [firstInUse] = pick(entries, ["in_use"]).sort((a, b) =>
    a.entity_id.localeCompare(b.entity_id)
  );
  const club = pick(entries, CLUB_KEYS).map(tile);
  const cards = [...club, ...statusCards(firstInUse?.entity_id)];
  const overview = cards.length
    ? [heading("Club", "mdi:radio-tower"), ...cards]
    : [{ type: "markdown", content: "No airport-software entities found." }];

  return {
    views: [
      {
        title: "Aircraft",
        icon: "mdi:airplane",
        type: "sections",
        sections: [{ type: "grid", cards: overview }, ...aircraft],
      },
    ],
  };
}

class AirportSoftwareDashboardStrategy extends (globalThis.HTMLElement ?? Object) {
  static async generate(_config, hass) {
    return buildDashboard(hass);
  }
}

if (globalThis.customElements) {
  customElements.define("ll-strategy-dashboard-airport-software", AirportSoftwareDashboardStrategy);
  window.customStrategies = window.customStrategies || [];
  window.customStrategies.push({
    type: "airport-software",
    strategyType: "dashboard",
    name: "Airport software",
    description: "Aircraft, tower duty and qualification at a glance.",
  });
}
