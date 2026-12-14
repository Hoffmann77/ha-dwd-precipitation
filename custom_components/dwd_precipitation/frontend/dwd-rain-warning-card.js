/*
 * DWD rain warning card, shipped with the DWD Precipitation integration.
 *
 * The dashboard tile "DWD Regenwarnung" without any add-on: the next rain as
 * text, an icon with a badge, and the two-hour forecast as a colour gradient
 * behind it. The integration serves this file and registers it with the
 * frontend, so nothing has to be installed from HACS.
 *
 *   type: custom:dwd-rain-warning-card
 *   entity: sensor.home_rain_warning      # or a warning's ..._rain_warning_status
 *   forecast_entity: binary_sensor.home_precipitation_expected   # optional
 *
 * Plain custom element, no libraries: it uses only elements every Home
 * Assistant frontend has (ha-card, ha-icon).
 */

const CARD_VERSION = "1.0.1";

const TEXTS = {
  de: {
    unavailable: "Keine Nowcast-Daten verfügbar.",
    unreachable: "DWD Nowcast nicht erreichbar",
    rainingAtLeast: (m) => `Es regnet noch mindestens ${m} Minuten.`,
    raining: (m) => `Es regnet noch ${m} Minuten.`,
    startsAtLeast: (s, l) => `In ${s} beginnt Regen, voraussichtlich mindestens ${l} Minuten.`,
    startsFor: (s, l) => `In ${s} beginnt Regen für ${l} Minuten.`,
    starts: (s) => `In ${s} beginnt Regen.`,
    next: (s) => `Nächster Regen in ${s}${s.endsWith(".") ? "" : "."}`,
    none: "Kein Regen in den nächsten zwei Stunden.",
    minutes: (m) => `${m} Minuten`,
    hours: (h, m) => `${h} Std.${m ? ` ${m} Min.` : ""}`,
    now: (t, c, x) => `Jetzt: ${t} · ${c} mm/h · max. ${x} mm/h`,
    soon: (t, s, x) => `Bald: ${t} · Start in ${s} Min. · max. ${x} mm/h`,
    dry: (x) => `Aktuell trocken · Maximal im Fenster: ${x} mm/h`,
    kinds: {
      rain: "Regen",
      drizzle: "Nieselregen",
      freezing_drizzle: "gefrierender Nieselregen",
      freezing_rain: "gefrierender Regen",
      sleet: "Schneeregen",
      snow: "Schneefall",
      graupel: "Graupel",
      hail: "Hagel",
      large_hail: "Hagel mit großen Körnern",
      thunderstorm: "Gewitterregen",
    },
    kind: "Niederschlag",
    levels: ["leichter", "mäßiger", "starker", "sehr starker"],
  },
  en: {
    unavailable: "No nowcast data available.",
    unreachable: "DWD nowcast not reachable",
    rainingAtLeast: (m) => `Rain for at least ${m} more minutes.`,
    raining: (m) => `Rain for ${m} more minutes.`,
    startsAtLeast: (s, l) => `Rain starts in ${s}, likely for at least ${l} minutes.`,
    startsFor: (s, l) => `Rain starts in ${s} for ${l} minutes.`,
    starts: (s) => `Rain starts in ${s}.`,
    next: (s) => `Next rain in ${s}${s.endsWith(".") ? "" : "."}`,
    none: "No rain in the next two hours.",
    minutes: (m) => `${m} minutes`,
    hours: (h, m) => `${h} h${m ? ` ${m} min` : ""}`,
    now: (t, c, x) => `Now: ${t} · ${c} mm/h · max. ${x} mm/h`,
    soon: (t, s, x) => `Soon: ${t} · starts in ${s} min · max. ${x} mm/h`,
    dry: (x) => `Dry now · peak in the window: ${x} mm/h`,
    kinds: {
      rain: "rain",
      drizzle: "drizzle",
      freezing_drizzle: "freezing drizzle",
      freezing_rain: "freezing rain",
      sleet: "sleet",
      snow: "snow",
      graupel: "graupel",
      hail: "hail",
      large_hail: "large hail",
      thunderstorm: "thunderstorm rain",
    },
    kind: "precipitation",
    levels: ["light", "moderate", "heavy", "very heavy"],
  },
};

// Mushroom-like colours: the shape gets the colour at 20 %, the icon in full.
const COLORS = {
  grey: "var(--grey-color, #9e9e9e)",
  blue: "var(--blue-color, #2196f3)",
  purple: "var(--purple-color, #926bc7)",
  red: "var(--red-color, #f44336)",
  // Snow: a light blue-grey, readable on light and dark themes alike.
  snow: "var(--blue-grey-color, #607d8b)",
};

const FREEZING = ["freezing_drizzle", "freezing_rain"];
const SEVERE = ["hail", "large_hail", "thunderstorm"];

function minutesUntil(iso, now) {
  return Math.max(Math.round((new Date(iso) - now) / 60000), 0);
}

/** Everything the card shows, from the warning's and the forecast's states. */
export function computeView(warning, forecast, now = new Date(), language = "de") {
  const t = TEXTS[language] || TEXTS.en;
  const state = warning ? warning.state : "unavailable";
  const a = (warning && warning.attributes) || {};
  const steps = ((forecast && forecast.attributes && forecast.attributes.forecast_5min) || []).filter(
    (w) => w.end && new Date(w.end) > now,
  );
  const fmt = new Intl.NumberFormat(language, { maximumFractionDigits: 2 });
  const fmt1 = new Intl.NumberFormat(language, { maximumFractionDigits: 1 });
  const duration = (m) => (m >= 60 ? t.hours(Math.floor(m / 60), m % 60) : t.minutes(m));

  const startsIn = a.start ? minutesUntil(a.start, now) : null;
  const remaining = a.end ? minutesUntil(a.end, now) : 0;
  const openEnd = Boolean(a.beyond_horizon);
  const length = a.start && a.end ? Math.round((new Date(a.end) - new Date(a.start)) / 60000) : 0;
  const unavailable = ["unavailable", "unknown"].includes(state);
  const raining = state === "rain";
  const soonNow = state === "soon" && startsIn !== null && startsIn <= 5;

  let later = null;
  for (const w of steps) {
    if (Number(w.intensity) > 0) {
      later = minutesUntil(w.start, now);
      break;
    }
  }
  const intensities = steps.map((w) => Number(w.intensity) || 0);
  const current = intensities.length ? intensities[0] : 0;
  const peakNow = intensities.length ? Math.max(0, ...intensities) : 0;

  let primary;
  if (unavailable) primary = t.unavailable;
  else if (raining) primary = openEnd ? t.rainingAtLeast(remaining) : t.raining(remaining);
  else if (startsIn !== null) {
    const s = soonNow ? t.minutes(startsIn) : duration(startsIn);
    if (openEnd) primary = t.startsAtLeast(s, length);
    else if (length > 0) primary = t.startsFor(s, length);
    else primary = soonNow ? t.starts(s) : t.next(s);
  } else if (later !== null) primary = t.next(duration(later));
  else primary = t.none;

  const kind = a.expected_type || "";
  const peak = Math.max((Number(a.peak_10min) || 0) * 6, Number(a.peak_1h) || 0);
  const level = t.levels[peak < 2.5 ? 0 : peak < 10 ? 1 : peak < 50 ? 2 : 3];
  const word = t.kinds[kind] || t.kind;
  const described = ["hail", "large_hail"].includes(kind) ? word : `${level} ${word}`;
  const maxText = fmt1.format(peakNow);
  let secondary;
  if (unavailable) secondary = t.unreachable;
  else if (raining) secondary = t.now(described, fmt.format(current), maxText);
  else if (soonNow) secondary = t.soon(described, startsIn, maxText);
  else secondary = t.dry(maxText);

  let color;
  if (peakNow <= 0) color = "grey";
  else if (FREEZING.includes(kind)) color = "red";
  else if (kind === "snow") color = "snow";
  else if (SEVERE.includes(kind) || peakNow >= 25) color = "red";
  else if (peakNow >= 10) color = "purple";
  else if (peakNow >= 1) color = "blue";
  else color = "grey";

  const icon = raining ? "mdi:weather-pouring" : soonNow ? "mdi:weather-rainy" : "mdi:weather-cloudy";
  let badge = null;
  if (peakNow >= 6) badge = { icon: "mdi:alert", color: "red" };
  else if (soonNow) badge = { icon: "mdi:umbrella", color: "blue" };

  return { primary, secondary, color, icon, badge, gradient: gradient(steps, kind, now) };
}

/** The forecast as a left-to-right colour gradient, now at the left edge. */
export function gradient(steps, kind, now = new Date()) {
  if (steps.length < 2) return null;
  let span = (new Date(steps[steps.length - 1].end) - now) / 1000;
  if (span <= 0) span = 1;
  const stops = [];
  for (const w of steps) {
    const y = Number(w.intensity) || 0;
    let c;
    if (y <= 0) c = "hsla(0, 0%, 100%, 0)";
    else if (FREEZING.includes(kind)) c = "hsla(0, 100%, 50%, 0.5)";
    else if (kind === "snow") c = "hsla(200, 25%, 70%, 0.45)";
    else if (SEVERE.includes(kind) || y >= 25) c = "hsla(0, 100%, 50%, 0.5)";
    else if (y >= 10) c = "hsla(280, 100%, 50%, 0.5)";
    else if (y >= 1) c = "hsla(210, 100%, 50%, 0.45)";
    else c = "hsla(200, 80%, 75%, 0.25)";
    const pos = Math.round((((new Date(w.start) - now) / 1000) / span) * 100);
    if (pos >= -4) stops.push(`${c} ${Math.max(pos, 0)}%`);
  }
  return stops.length > 1 ? `linear-gradient(90deg, ${stops.join(", ")})` : null;
}

/** The location's "Precipitation expected" sensor that belongs to ``entityId``. */
export function findForecastEntity(hass, entityId) {
  const candidates = Object.keys(hass.states).filter(
    (id) =>
      id.startsWith("binary_sensor.") &&
      Array.isArray(hass.states[id].attributes.forecast_5min) &&
      (!hass.entities || !hass.entities[id] || hass.entities[id].platform === "dwd_precipitation"),
  );
  if (candidates.length <= 1) return candidates[0];
  // Several locations: the one whose object id shares the longest start
  // with the warning's (sensor.home_... -> binary_sensor.home_...).
  const own = entityId.split(".")[1] || "";
  const shared = (id) => {
    const other = id.split(".")[1];
    let i = 0;
    while (i < own.length && own[i] === other[i]) i += 1;
    return i;
  };
  return candidates.reduce((best, id) => (shared(id) > shared(best) ? id : best));
}

const STYLE = `
  :host { display: block; height: 100%; }
  ha-card { height: 100%; box-sizing: border-box; cursor: pointer; overflow: hidden;
    display: flex; flex-direction: column; justify-content: center; }
  .container { display: flex; align-items: center; gap: 10px; padding: 12px; min-width: 0; }
  .icon { position: relative; flex: none; width: 36px; height: 36px; }
  .shape { width: 36px; height: 36px; border-radius: 50%; display: flex;
    align-items: center; justify-content: center; transition: background-color 280ms;
    background-color: color-mix(in srgb, var(--dwd-color) 20%, transparent); }
  .shape ha-icon { --mdc-icon-size: 20px; color: var(--dwd-color); display: flex; }
  .badge { position: absolute; top: -3px; right: -3px; width: 16px; height: 16px;
    border-radius: 50%; display: flex; align-items: center; justify-content: center;
    background-color: var(--dwd-badge); }
  .badge ha-icon { --mdc-icon-size: 12px; color: var(--white-color, #fff); display: flex; }
  .info { display: flex; flex-direction: column; min-width: 0; padding-right: 8px; }
  .primary { font-weight: var(--ha-font-weight-bold, 700); font-size: 14px; line-height: 20px;
    color: var(--primary-text-color); text-shadow: 0 1px 2px rgba(0, 0, 0, 0.15); }
  .secondary { font-weight: var(--ha-font-weight-medium, 500); font-size: 12px; line-height: 16px;
    color: var(--secondary-text-color); text-shadow: 0 1px 2px rgba(0, 0, 0, 0.15); }
`;

class DwdRainWarningCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) throw new Error("entity is required");
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    const old = this._hass;
    this._hass = hass;
    const forecast = this._forecastId();
    if (
      !old ||
      old.states[this._config.entity] !== hass.states[this._config.entity] ||
      (forecast && old.states[forecast] !== hass.states[forecast]) ||
      old.language !== hass.language
    ) {
      this._render();
    }
  }

  connectedCallback() {
    // Countdowns move on between releases.
    this._timer = setInterval(() => this._render(), 30000);
    this._render();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  getCardSize() {
    return 1;
  }

  getGridOptions() {
    return { columns: "full", rows: "auto", min_rows: 1 };
  }

  static getConfigForm() {
    return {
      schema: [
        {
          name: "entity",
          required: true,
          selector: { entity: { filter: { integration: "dwd_precipitation", domain: "sensor" } } },
        },
        {
          name: "forecast_entity",
          selector: { entity: { filter: { integration: "dwd_precipitation", domain: "binary_sensor" } } },
        },
      ],
    };
  }

  static getStubConfig(hass) {
    const ids = Object.keys(hass.states).filter(
      (id) => id.startsWith("sensor.") && /_rain_warning(_status)?$/.test(id),
    );
    return { entity: ids[0] || "sensor.home_rain_warning" };
  }

  _forecastId() {
    if (!this._hass || !this._config) return undefined;
    return this._config.forecast_entity || findForecastEntity(this._hass, this._config.entity);
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.innerHTML = `<style>${STYLE}</style>
        <ha-card><div class="container">
          <div class="icon"><div class="shape"><ha-icon></ha-icon></div>
            <div class="badge"><ha-icon></ha-icon></div></div>
          <div class="info"><span class="primary"></span><span class="secondary"></span></div>
        </div></ha-card>`;
      const open = () =>
        this.dispatchEvent(
          new CustomEvent("hass-more-info", {
            detail: { entityId: this._config.entity },
            bubbles: true,
            composed: true,
          }),
        );
      this.shadowRoot.querySelector("ha-card").addEventListener("click", open);
    }
    const lang = (this._hass.locale && this._hass.locale.language) || this._hass.language || "de";
    const view = computeView(
      this._hass.states[this._config.entity],
      this._hass.states[this._forecastId()],
      new Date(),
      lang.startsWith("de") ? "de" : "en",
    );
    const root = this.shadowRoot;
    const card = root.querySelector("ha-card");
    card.style.backgroundImage = view.gradient || "";
    card.style.setProperty("--dwd-color", COLORS[view.color]);
    root.querySelector(".shape ha-icon").setAttribute("icon", view.icon);
    const badge = root.querySelector(".badge");
    badge.style.display = view.badge ? "" : "none";
    if (view.badge) {
      badge.style.setProperty("--dwd-badge", COLORS[view.badge.color]);
      badge.querySelector("ha-icon").setAttribute("icon", view.badge.icon);
    }
    root.querySelector(".primary").textContent = view.primary;
    root.querySelector(".secondary").textContent = view.secondary;
  }
}

if (!customElements.get("dwd-rain-warning-card")) {
  customElements.define("dwd-rain-warning-card", DwdRainWarningCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "dwd-rain-warning-card",
    name: "DWD Regenwarnung",
    description: "Next rain and the two-hour forecast of a DWD Precipitation rain warning.",
    documentationURL: "https://github.com/steigerbalett/ha-dwd-precipitation",
  });
  console.info(`%c DWD-RAIN-WARNING-CARD %c ${CARD_VERSION} `, "color:white;background:#1565c0", "");
}
