---
title: Upgrading
description: What changes when you upgrade DWD Precipitation, including the entities renamed in 2026.11.0.
---

Every release is described in the
[release notes on GitHub](https://github.com/Hoffmann77/ha-dwd-precipitation/releases).
This page covers the changes that need your attention, or that you might
otherwise notice as a surprise.

## 2027.1.0

### Home Assistant no longer waits for a slow download

On a slow connection to the DWD server, downloading the first files could
hold up the start of Home Assistant by minutes. The integration now waits at
most 8 seconds for them. What takes longer, usually the RV forecast, is
downloaded in the background, and its sensors are `unavailable` until it is
there. With a normal connection nothing changes. See
[Availability and staleness](../how-it-works/availability.md#after-a-restart).

### Missed hours: one missing file no longer blocks the others

`Timespan without precipitation` catches up on hours it missed. If DWD had
never published one of them, the hours before it were not checked, so rain in
them did not reset the counter. Only the missing hour is now left out.

### New: Hourly precipitation history

**Hourly precipitation history**, opt-in with the option *Add the "Hourly
precipitation history" sensor*: the gauge-adjusted rain of each past hour,
by default the last 72, for blueprints that look at rain over several hours
or days. If a blueprint asks you to turn on *Add technical details to the
sensors* for its own record of RW hours, it can read this sensor instead.
See [Hourly precipitation history](../entities/hourly-history.md).

### Rain events: two hours of measured steps

The `Rain events` sensor has a new attribute, `measured`: the measured radar
steps of the last two hours. Its other attributes are unchanged and `schema`
stays `1`, so blueprints keep working. See
[Rain events](../entities/rain-events.md#the-timeline).

### Fewer lost saves after a crash

The rain events' record used to be written only when Home Assistant stopped,
on a dry day. It is now written at least every 6 hours, so a power cut
loses less of it.

## 2026.11.0

### Renamed entities

Entity names now state the window they cover in a consistent way (see
[Reading the names](../entities/overview.md#reading-the-names)). Installs set
up before 2026.11.0 keep their entity ids; only the names changed, so your
automations, scripts and dashboards keep working. New installs get the new
ids:

| New name | Id on installs from before 2026.11.0 | Id on new installs |
|----------|--------------------------------------|--------------------|
| Precipitation last 60 min | `sensor.<name>_precipitation_now` | `sensor.<name>_precipitation_last_60_min` |
| Precipitation next 60 min | `sensor.<name>_precipitation_next_1h` | `sensor.<name>_precipitation_next_60_min` |
| Precipitation next 60–120 min | `sensor.<name>_precipitation_next_1_2h` | `sensor.<name>_precipitation_next_60_120_min` |
| Peak hourly precipitation next 120 min | `sensor.<name>_peak_hourly_precipitation_next_2h` | `sensor.<name>_peak_hourly_precipitation_next_120_min` |
| Peak intensity next 60 min | `sensor.<name>_peak_intensity_next_1h` | `sensor.<name>_peak_intensity_next_60_min` |
| Peak intensity next 60–120 min | `sensor.<name>_peak_intensity_next_1_2h` | `sensor.<name>_peak_intensity_next_60_120_min` |
| Precipitation type now | `sensor.<name>_precipitation_type` | `sensor.<name>_precipitation_type_now` |
| Precipitation previous hour | `sensor.<name>_precipitation_last_1h` | `sensor.<name>_precipitation_previous_hour` |
| Precipitation total | `sensor.<name>_precipitation_total_hourly` | `sensor.<name>_precipitation_total` |

All other entities kept both their names and their ids.

If you want the new ids on an older install, rename the entities in their
settings (or use **Recreate entity IDs** on the device page) and update your
automations, scripts and dashboards to match. No new id is one that an older
version gave another entity, so nothing clashes.

### New entities

- **Precipitation intensity now** (mm/h): the current rain rate. See
  [RADVOR RV](../entities/radvor-rv.md#precipitation-intensity-now).
- **Precipitation next 120 min** (mm): the whole two-hour forecast total. See
  [RADVOR RS](../entities/radvor-rs.md#precipitation-next-120-min).
- **Peak intensity next 120 min** (mm/h): the heaviest rate in the next two
  hours. See [RADVOR RV](../entities/radvor-rv.md#peak-intensities).
- **Rain events**, opt-in with the option *Add the "Rain events" sensor*. See
  [Rain events](../entities/rain-events.md).
- **Rain warnings**: your own warnings, such as "Laundry, 60 minutes ahead",
  added with **Add rain warning** on the location's entry. They need Home
  Assistant 2025.4 or newer. See [Rain warnings](../entities/rain-warnings.md).

### Precipitation previous hour is a clock hour

`Precipitation previous hour` (formerly *Precipitation last 1h*) used to be
the hour ending at :50. It is now the last full clock hour, such as
11:00–12:00, which lines up with Home Assistant's hourly statistics. It
arrives about 27 minutes after the hour.

`Precipitation total` moves to clock hours with it. A total carried over
from an older version moves on its first update and leaves the 10 minutes in
between out once, rather than counting 50 minutes twice. See
[ADR 0002](/development/adr/0002-rw-reads-the-clock-hour).

### Timespan without precipitation: choice of source

The new option *Measured with* chooses between radar and rain gauges
(DWD's gauge-adjusted hour, RW) and radar only (`Precipitation last 60 min`, RS). New
installs use RW; **existing installs keep RS**, so upgrading changes nothing.
Switch in the options if you prefer RW; the counter keeps its value. See
[Timespan without precipitation](../entities/dry-streak.md).

### Precipitation total daily disabled on new installs

`Precipitation total daily` counts each day's rain on the following day in
the statistics, so new installs get it disabled; `Precipitation total` is the
one to use. **Installs that already had it keep it enabled.** See
[Running totals](../entities/totals.md#precipitation-total-daily).
