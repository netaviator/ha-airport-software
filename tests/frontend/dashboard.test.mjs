import assert from "node:assert/strict";
import test from "node:test";

import { buildDashboard } from "../../custom_components/airport_software/frontend/dashboard.js";

const entity = (entity_id, translation_key, device_id, extra = {}) => ({
  [entity_id]: { entity_id, translation_key, device_id, platform: "airport_software", ...extra },
});

const HASS = {
  devices: { b: { name: "D-BBBB" }, a: { name: "D-AAAA" } },
  entities: {
    ...entity("binary_sensor.b_use", "in_use", "b"),
    ...entity("binary_sensor.a_use", "in_use", "a"),
    ...entity("binary_sensor.a_free", "free_rest_of_day", "a"),
    ...entity("sensor.a_cond", "condition", "a"),
    ...entity("sensor.a_hours", "remaining_hours", "a"),
    ...entity("sensor.tower", "tower_duty_now", null),
    ...entity("sensor.quali", "next_expiring_qualification", null),
    "sensor.other": { entity_id: "sensor.other", platform: "other", device_id: "a" },
  },
};

const sections = (hass) => buildDashboard(hass).views[0].sections;
const cardEntities = (section) => section.cards.map((card) => card.entity).filter(Boolean);

test("one section per aircraft, sorted by registration", () => {
  const headings = sections(HASS).slice(1).map((section) => section.cards[0].heading);
  assert.deepEqual(headings, ["D-AAAA", "D-BBBB"]);
});

test("aircraft section lists its own entities in a fixed order", () => {
  assert.deepEqual(cardEntities(sections(HASS)[1]), [
    "binary_sensor.a_free",
    "binary_sensor.a_use",
    "sensor.a_cond",
    "sensor.a_hours",
  ]);
});

test("first section shows club data and a refresh of the status only", () => {
  const club = sections(HASS)[0];
  assert.deepEqual(cardEntities(club), ["sensor.tower", "sensor.quali"]);
  const refresh = club.cards.find((card) => card.type === "button");
  assert.equal(refresh.tap_action.perform_action, "homeassistant.update_entity");
  assert.deepEqual(refresh.tap_action.target.entity_id, ["binary_sensor.a_use"]);
});

test("hidden entities are left out", () => {
  const hass = {
    ...HASS,
    entities: { ...HASS.entities, ...entity("sensor.a_hours", "remaining_hours", "a", { hidden: true }) },
  };
  assert.ok(!cardEntities(sections(hass)[1]).includes("sensor.a_hours"));
});

test("says so when there is nothing to show", () => {
  const [card] = sections({ devices: {}, entities: {} })[0].cards;
  assert.equal(card.type, "markdown");
});
