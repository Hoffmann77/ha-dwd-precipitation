// The shipped dashboard card's texts, colours and gradient: node --test tests/frontend
import { test } from "node:test";
import assert from "node:assert/strict";

// Just enough of a browser for the module to load.
globalThis.HTMLElement = class {};
globalThis.window = globalThis;
globalThis.customElements = { get: () => undefined, define: () => {} };
console.info = () => {};

const { computeView, findForecastEntity } = await import(
  "../../custom_components/dwd_precipitation/frontend/dwd-rain-warning-card.js"
);

const NOW = new Date("2026-12-01T12:00:00Z");
const at = (min) => new Date(NOW.getTime() + min * 60000).toISOString();

function forecast(wetFrom = 4, intensity = 1.2) {
  const steps = [];
  for (let i = 0; i < 25; i += 1) {
    steps.push({ start: at(5 * i - 5), end: at(5 * i), intensity: i >= wetFrom ? intensity : 0 });
  }
  return { state: "on", attributes: { forecast_5min: steps } };
}

const DRY = { start: null, end: null, beyond_horizon: null, peak_1h: null, peak_10min: null, expected_type: null };

test("soon: the same texts as the Mushroom tile", () => {
  const warning = {
    state: "soon",
    attributes: { start: at(4.67), end: at(39.67), beyond_horizon: false, peak_1h: 1, peak_10min: 0.5, expected_type: "snow" },
  };
  const v = computeView(warning, forecast(), NOW, "de");
  assert.equal(v.primary, "In 5 Minuten beginnt Regen für 35 Minuten.");
  assert.ok(v.secondary.startsWith("Bald: mäßiger Schneefall · Start in 5 Min."));
  assert.equal(v.color, "snow");
  assert.ok(v.gradient.includes("hsla(200, 25%, 70%, 0.45)"));
  assert.equal(v.icon, "mdi:weather-rainy");
  assert.deepEqual(v.badge, { icon: "mdi:umbrella", color: "blue" });
  assert.match(v.gradient, /^linear-gradient\(90deg, /);
});

test("dry with rain later, then raining with an open end", () => {
  let v = computeView({ state: "dry", attributes: DRY }, forecast(13), NOW, "de");
  assert.equal(v.primary, "Nächster Regen in 1 Std.");
  assert.equal(v.icon, "mdi:weather-cloudy");
  assert.equal(v.badge, null);
  assert.equal(v.secondary, "Aktuell trocken · Maximal im Fenster: 1,2 mm/h");

  const warning = {
    state: "rain",
    attributes: { start: at(-10), end: at(20.17), beyond_horizon: true, peak_1h: 2, peak_10min: 0.3, expected_type: "rain" },
  };
  v = computeView(warning, forecast(0), NOW, "de");
  assert.equal(v.primary, "Es regnet noch mindestens 20 Minuten.");
  assert.ok(v.secondary.startsWith("Jetzt: leichter Regen"));
  assert.equal(v.icon, "mdi:weather-pouring");
  assert.equal(v.color, "blue");
});

test("no rain at all, unavailable, heavy rain, English", () => {
  let v = computeView({ state: "dry", attributes: DRY }, forecast(99), NOW, "de");
  assert.equal(v.primary, "Kein Regen in den nächsten zwei Stunden.");
  assert.equal(v.color, "grey");
  // 24 dry steps ahead, now at the left edge, the last one at 96 %.
  const stops = v.gradient.slice("linear-gradient(90deg, ".length, -1).split(", hsla");
  assert.equal(stops.length, 24);
  assert.ok(v.gradient.includes("hsla(0, 0%, 100%, 0) 0%,"));
  assert.ok(v.gradient.endsWith("hsla(0, 0%, 100%, 0) 96%)"));

  v = computeView({ state: "unavailable", attributes: {} }, undefined, NOW, "de");
  assert.equal(v.primary, "Keine Nowcast-Daten verfügbar.");
  assert.equal(v.secondary, "DWD Nowcast nicht erreichbar");
  assert.equal(v.gradient, null);

  v = computeView({ state: "dry", attributes: DRY }, forecast(13, 12), NOW, "en");
  assert.equal(v.primary, "Next rain in 1 h.");
  assert.equal(v.color, "purple");
  assert.deepEqual(v.badge, { icon: "mdi:alert", color: "red" });
});

test("the forecast sensor of the warning's own location", () => {
  const states = {
    "binary_sensor.work_precipitation_expected": forecast(),
    "binary_sensor.home_precipitation_expected": forecast(),
    "binary_sensor.home_waesche_rain_warning": { state: "off", attributes: {} },
  };
  assert.equal(
    findForecastEntity({ states }, "sensor.home_waesche_rain_warning_status"),
    "binary_sensor.home_precipitation_expected",
  );
  assert.equal(findForecastEntity({ states }, "sensor.work_rain_warning"), "binary_sensor.work_precipitation_expected");
});
