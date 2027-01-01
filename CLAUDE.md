# DWD Precipitation — Codebase Guide

## What this is

A HomeAssistant custom component that pulls DWD (German Weather Service) radar composites and exposes per-location precipitation sensors. It fetches Cartesian grids, finds the grid cell that contains the user's configured lat/lon, and reports the cell value.

Why things are the way they are, and what they were before, is in
`docs/adr/` (architecture decision records); this guide states the rules.

## Architecture

```
__init__.py           Entry point. Builds one coordinator per product from
                      PRODUCT_CLASSES, refreshes them concurrently, and asks
                      each to register its own release schedule.
coordinator.py        BaseProductUpdateCoordinator: the per-product HA
                      DataUpdateCoordinator. Owns release timing, the
                      fetch/stale/retry lifecycle, and the backoff ramp.
products.py           One BaseProductUpdateCoordinator subclass per DWD
                      product. Each handles its own URL, fetch, parse, and
                      grid lookup.
entity.py             DwdCoordinatorEntity, the base of every entity: unique
                      id, device, availability (data_is_reportable), and the
                      description mechanism (DwdEntityDescriptionMixin:
                      product_key, sub_key, attrs_fn, metadata_attrs_fn);
                      RainWarningEntity, the base of a rain warning's two.
sensor.py             HA SensorEntity descriptors; sub_key picks each value
                      from coordinators[product_key].data.
binary_sensor.py      "Precipitation expected" (RV), on the same descriptions;
                      its forecast_5min series is always exposed, unlike the
                      sensors' diagnostics (blueprints read it).
diagnostics.py        The entry's "Download diagnostics": per product the
                      release read and due, staleness deadline, retries,
                      last error and cell coverage; the options; counts of
                      the hourly history and the rain warnings. Name,
                      coordinates and warning names are redacted (TO_REDACT).
number.py             Each rain warning's lead-time slider: changes the
                      running RainWarning and saves the subentry; the update
                      listener then skips the reload (_apply_lead_times).
dry_streak.py         DryStreak: the anchor, the gap hours and the order of
                      their steps; plus the persisted payload and the pure
                      helpers. The TimespanWithoutPrecipitationSensor in
                      sensor.py only hands it readings, stores and shows it.
hourly_history.py     HourlyHistory: the entry's RW hours (store, fill,
                      view) for the "Hourly precipitation history" sensor;
                      follows the RW coordinator (see "Hourly history").
precipitation_total.py
                      RunningTotal: the total, its pending backfill and the
                      order of its steps; plus the persisted payload and the
                      pure helpers. The PrecipitationTotalSensor in sensor.py
                      only hands it releases, stores it and shows it.
config_flow.py        UI config flow: collects name + lat/lon; options form
                      with one section per group of sensors, stored flat; the
                      rain-warning subentry flow (user + reconfigure).
options.py            DwdOptions: the entry's options as one typed snapshot,
                      with every option's default in DEFAULT_OPTIONS. Read as
                      coordinator.options / entry.runtime_data.options; never
                      entry.options.get() elsewhere. Likewise a rain warning's
                      subentry data: DEFAULT_RAIN_WARNING, rain_warning_rule();
                      and tracks_rain_events() (option or any warning).
const.py              Option keys and defaults, payload sub-keys (KEY_*),
                      HymecNG's class labels, and other HA constants.
utils.py              async_get() HTTP helper (headers, status, separate 206
                      cap, stall timeout); DownloadCache (one download per
                      URL for an entry's products); FailureLatch. HA-free.
rain_events_tracker.py
                      RainEventsTracker: one entry's rain events in HA
                      (store, background fill, save policy).
save_deadline.py      SaveDeadline: the fixed idle-save time an entry's
                      stores share (6 h; a release does not move it).
stored_state.py       StateFile/StoredState: one feature's file of an entry:
                      load once, discard if unreadable, save soon or at the
                      deadline, save at unload, delete (see "Stored state").
release_grid.py       ReleaseGrid: a product's release times on its own
                      clock (see "Release timing"). HA-free, no relative
                      imports: the parser and live tiers import it as is.
release_backlog.py    ReleaseBacklog: the missed releases the totals, the dry
                      streak and the hourly history still need, and the
                      rounds that fetch them (see "Missed releases").
release_schedule.py   ReleaseSchedule: the grid plus delay and grace: which
                      release is due, when to fetch, when a value is stale.
radar/                The HA-free core: parsers and pure domain logic (no
                      heavy external deps). Its modules import each other
                      relatively, which works both inside HA and in the
                      parser tier (which imports it as `radar`).
  __init__.py         Exports what the integration reads (the cell readers
                      and their grid errors); the whole-grid readers are for
                      the test tiers and scripts/, from radar.odim.
  urls.py             Every product's OpenData URL pattern (product_url,
                      radvor_prefix), for the products, scripts/ and the
                      live tiers alike.
  grid.py             The grid a file describes in its /where group, and
                      the cell holding a location on it (see "Grid lookup").
  odim.py             ODIM_H5 (HDF5) reader for every product (RS, RV,
                      HymecNG, RW/SF in their HDF5 edition): the cell at a
                      location, on the file's own grid; for HymecNG with rain
                      events also the 5 km window around it.
  tar_range.py        Reads selected members of a remote tar by HTTP range
                      requests (see "Range reads").
  nowcast.py          RV lead grid and the nowcast logic: start/end
                      detection, peak intensities, rolling-hour sums.
  rain_events.py      Rain-event logic behind the Rain events sensor
                      (see "Rain events").
  rain_warning.py     The rain-warning filter over that view: WarningRule,
                      judge(), RainWarning (see "Rain warnings").
  nearby.py           nearest_class(): the type of the nearest precipitation
                      in a HymecNG window, for the warnings' expected_type
                      (an estimate, never the measured type of ADR 0012).
                      area_max(), nearest_above(), compass(), rain_track(),
                      closest_approach(): the neighbourhood evaluation's
                      rain around the location in RV windows, and whether
                      it heads for the location (option
                      neighbourhood_evaluation; RadvorRV._approach).
  isotime.py          iso()/parse_utc() for attributes and stored payloads.
```

## Data flow

One coordinator per product, each on its own schedule — there is no shared
poll loop.

1. A time-change tracker (`schedule.fetch_times()`) fires at the product's
   release time and calls `coordinator.async_refresh()`
2. `_async_update_data()` computes `latest_release`, and returns the cached
   payload untouched if that release was already fetched
3. `_fetch_and_parse(latest_release)` downloads the file on the event loop,
   then hands the bytes to the product's blocking `_parse()` through
   `hass.async_add_executor_job`, which reads the cell holding `self.coords`
   on the grid the file describes and returns `(data, metadata)`. Decoding never runs on the event loop: a
   radar grid is one gzip chunk of 1.3 M cells, ~6 ms to inflate even on a fast
   machine, times 25 members for RS/RV — many users run HA on a Raspberry Pi
   `_fetch_and_parse` has no side effects, so `async_fetch_release(ts)` can
   fetch any past release (the totals' backfill) without moving the
   coordinator. What adopting a release should also do goes in
   `_async_on_new_release(release, data, metadata)`, called once per adopted
   release before it is published, never raising. What follows a product across
   releases (the rain-events tracker, the hourly history) is no business of
   the product: it listens (`async_add_release_listener`, wired in setup),
   awaited from that hook, so what it adds to `data` is published with the
   release. A result that is ready later goes in with `async_amend(key, value)`.
4. The coordinator wraps those in a `CoordinatorData`. Every product has the
   same shape: `data` and `metadata` are dicts keyed by the same sub-keys
   (`KEY_*` in `const.py`, except RV's own), `metadata` holding each value's `ProductMetadata`
   (or `None`). RADOLAN has one, `amount` (`None` for a nodata cell, which the
   ODIM reader returns as NaN); HymecNG `precipitation_type`; RS `last_60`,
   `next_60`, `next_60_120` (members `_000`/`_060`/`_120`) and `next_120`
   (`_060 + _120`); RV its derived values (`max_060`, `start_at`,
   `rain_within_2h`, `peak_1h`, ...)
5. An entity's value is `coordinator.data.data[description.sub_key]` and its
   metadata `coordinator.data.metadata[description.sub_key]`
   (`DwdCoordinatorEntity._value` / `_metadata`)

## Failure handling

Fetches fail routinely — DWD publishes a few minutes late often enough that a
404 on the first attempt is the normal case, not an incident. Three rules keep
that from turning into noise:

- **Retry with a per-product backoff.** The first failure arms a 60 s retry,
  and each further consecutive failure adds 10 s, capped at the product's
  `MAX_FAST_POLL_INTERVAL` (5 min; 15 min for the daily `sf_2350`). Only a
  successful fetch resets the ramp — a newly-due release does not, so a long
  DWD outage settles at the cap instead of hammering OpenData every minute.
  The ramp runs whether or not the entity is currently available; it is
  cancelled only on success or config-entry unload.
- **Nothing is scheduled on a bare constant.** Every install would otherwise
  fetch on the same second and, after a shared DWD outage, retry in lockstep
  forever. Each coordinator takes a whole-second `_fetch_jitter` in
  `[0, MAX_FETCH_JITTER]` (30 s) from `fetch_jitter_for(entry_id, product_key)`
  and puts it in its schedule: `schedule.delay = RELEASE_DELAY + _fetch_jitter`. That offset is
  *derived*, not drawn, so an install keeps it across restarts and reloads: the
  schedule in a user's log is the one they saw last week, and changing an
  unrelated option does not move their fetch times. It is a sha256 digest
  rather than `hash()` or `random.seed()`, since str hashing is salted per
  process and only a digest is contractually stable across runs; a test pins
  one value, because changing the derivation reschedules every existing
  install. Retries are the opposite case and get a fresh +/-`RETRY_JITTER`
  (15%) each attempt: a fixed offset would preserve the lockstep a shared
  outage creates rather than break it.

  The fetch jitter belongs in the *delay*, not in a sleep before the request.
  The schedule, the release lookup and the staleness deadline are all derived
  from `schedule.delay`, so adding it there shifts them together and the margin
  between the fetch grid and the deadline is untouched — a test asserts the
  margin is identical for every jitter value. Delaying the fetch on its own
  would eat that margin instead, and the tightest one is only 60 s. The offset
  is whole seconds because `fetch_times()` is built from a whole-second
  grid, and never negative, so a fetch is never earlier than the calibrated
  publication lag. `RELEASE_DELAY` stays the pristine class constant that
  `scripts/check_release_delay.py` checks.

- **Staleness is a deadline on the overdue release, not an age limit on the
  cached one.** `schedule.stale_at(release)` starts its clock when the release *after*
  the cached one should have been on OpenData, and runs for
  `OVERDUE_GRACE` — so the tolerance answers "how long do we go on trying
  for a release that is already due", a property of the retrying rather than of
  the publication cadence. Entities read `coordinator.data_is_reportable` for
  their availability, so a value that ages out stops being reported even if no
  further fetch is attempted; `_schedule_stale_check()` arms a callback on the
  deadline after each success so HA looks again when nothing else would make it.

  `data_is_reportable` folds the deadline together with the
  `unavailable_when_stale` option, and is the *only* place that decision is
  made. `_async_update_data` asks it the same question to decide whether a
  failed fetch is worth an `UpdateFailed`: the two are exact complements, and
  spelling them out separately is how an entity ends up reporting a value the
  coordinator has already given up on.

  Anchoring matters: measured from the *cached* release, the tolerance
  expires exactly when some later fetch is due, so a routinely late file
  blanks the sensors (ADR 0007 has the incident). Anchored on the overdue
  release, the deadline only collides with the fetch grid if `OVERDUE_GRACE`
  is a whole multiple of `RELEASE_INTERVAL` — a rule a test enforces per
  product. Landing on a *retry* is harmless by contrast: a retry is itself the
  attempt whose failure decides the verdict.

  Every product spells out its own `OVERDUE_GRACE`, most of them as
  `DEFAULT_OVERDUE_GRACE` (6 min, defined next to the fast-poll constants);
  `sf_2350` uses 30 min, because a daily total will not be replaced today
  anyway. Note this does not scale with
  `RELEASE_INTERVAL` — the hourly and daily products give up on a missed release
  just as promptly as the 5-minute ones, because the question is how long DWD is
  given to publish, not how stale the value is allowed to be.

  The schedule's `grid` (`ReleaseGrid`, see "Release timing") walks the
  release grid in the product's *own* time
  reference. `sf_2350` is `USE_LOCAL_TIME`, so its releases are 23 or 25 hours
  apart on DST changeover days; adding `RELEASE_INTERVAL` to a UTC timestamp
  would put the autumn deadline before the file it is waiting for could exist.

  For the same reason `async_track_releases()` registers a `USE_LOCAL_TIME`
  product with `async_track_time_change` rather than
  `async_track_utc_time_change`: `fetch_times()` describes the
  product's own grid. The registration lives on the coordinator rather than in
  `async_setup_entry` because the grid and the clock it is read in are one
  decision (ADR 0007: registering `sf_2350` in UTC fetched it hours late).
- **One failing product must not take the entry down.** `async_setup_entry`
  refreshes all products concurrently and raises `ConfigEntryNotReady` only if
  *every* one fails. A single dead product (DWD retiring one, say) leaves its
  own entities unavailable and logs a warning, while the rest keep working.
- **A slow download must not hold up HA's startup** (ADR 0016). HA waits for
  setup, so the first refreshes run as background tasks of the entry and setup
  waits for them `FIRST_REFRESH_WAIT` (8 s) at most, with `asyncio.wait`: what
  is still running (usually RV) is not cancelled, and publishes like any later
  release. So nothing may assume that a coordinator has data once the entities
  are added: `data` and `curr_release` can be `None` then, as they always could
  for a failed product. There is deliberately no option for it.
- **A cell without data is logged on the change, not per release.** A radar
  dropping out of DWD's composite turns the location's cell into nodata while
  every fetch still succeeds, so nothing above would log it. Each product names
  the sub-keys whose `None` means "no data here" (`COVERAGE_KEYS`: RS's three
  hours, RV's analysis `amount_000`, HymecNG's type, RADOLAN's `amount`), and
  `_track_coverage` compares each adopted release with the last: one WARNING
  when data goes (naming the radars missing from the file's `/how` `nodes`,
  `ProductMetadata.radars`, against the last release with data), one INFO when
  it is back, nothing in between. No data in the *first* release read gets its
  own WARNING, since nothing yet tells an outage from a location the product
  never covers. The state is in memory, so a restart or reload during an
  outage logs that first-release warning again.

`_describe_fetch_error()` writes the message a user actually sees. HA logs it
once per run of failures, so it is the only explanation they get: it must name
what DWD did, say whether the user's configuration is implicated (usually it is
not), and state that retries continue. Keep these strings plain ASCII — log
viewers and Windows consoles mangle typographic punctuation.

## DWD products

| Class | Key | Format | Update | Description |
|-------|-----|--------|--------|-------------|
| `RadvorRS` | `rs` | ODIM_H5 (tar) | 5 min | RADVOR nowcast, 25 rolling 60-min accumulations; exposes the 0/60/120 min leads, read by range, and the 120-min total (60 + 120) (see "RS product specifics") |
| `RadvorRV` | `rv` | ODIM_H5 (tar) | 5 min | RV nowcast, 25×5-min grids; derives the current intensity (lead 0 × 12, mm/h, with the raw 5-min amount), the next three steps as intensities (leads 5, 10, 15), peak intensity (mm/h) over the first hour, the second and both, precip start/end timing (episode/clearing end algorithm, user-selectable), a rain-within-2h flag (whose metadata carries the raw 25-point forecast series, exposed by default), an outlook (`now`/`expected`/`none_expected`, None when dry with a step missing), and the wettest future hour with its rolling-hour series (see "Peak hourly precipitation") |
| `HymecNG` | `hymecng` | ODIM_H5 (single .hd5) | 5 min | Precipitation-*type* composite (rain/snow/freezing rain/hail/…); one enum "Precipitation type now" sensor |
| `RadolanRW` | `rw` | ODIM_H5 (RADOLAN HDF5 edition) | 1 h | 1-hour precipitation analysis (gauge-adjusted), the run ending on the hour: one clock hour per release (see "RW 10-minute runs") |
| `RadolanRW10` | `rw_10min` | same as RW | 10 min | RW's 10-minute runs: the sliding hour ending at each :x0. Built only for a dry streak counting RW (see "RW 10-minute runs") |
| `RadolanSF` | `sf` | ODIM_H5 (RADOLAN HDF5 edition) | 1 h | 24-hour precipitation analysis |
| `RadolanSFLastYesterday` | `sf_2350` | same as SF | daily | Yesterday's 24 h total |

## Entity naming

Every entity name is set via `translation_key` + `translations/en.json` — never a
hardcoded `name=` / `_attr_name`. HA derives the entity id by slugifying the
English name, so the name is also the id: `Precipitation next 60–120 min` →
`sensor.<device>_precipitation_next_60_120_min`. Keep names slug-friendly.

A name states a window only when the window is part of the *value* (ADR 0001
has the reasoning and the names before 2026.11.0). Three forms:

| form | meaning | examples |
|------|---------|----------|
| `last <N>` | measured accumulation over a sliding window ending at the latest release | `Precipitation last 60 min`, `Precipitation last 24h` |
| `next <N>` | forecast value over a future window | `Precipitation next 60 min`, `Precipitation next 60–120 min`, `Peak intensity next 60 min` |
| calendar period | the last complete clock hour / calendar day | `Precipitation previous hour`, `Precipitation yesterday` |

**Units follow the product.** The RADVOR nowcast (RS/RV) states its windows in
minutes, matching its 5-minute steps and the `minutes_until` attributes:
`next 60–120 min` says what it covers. RADOLAN keeps hours and days
(`last 24h`, `previous hour`, `yesterday`); `last 1440 min` would be absurd,
and none of them ever collided. `24h` keeps its released spelling (no space,
unlike `60 min`) because a space would change its slug for nothing.

`Precipitation last 60 min` is RS `_000`: the rolling hour, every 5 minutes,
from the same product as `next 60 min` / `next 60–120 min`. RW is a clock hour
(the run ending on the hour, see "RW 10-minute runs"), so it is `Precipitation
previous hour`. No two names share a window, so none needs a source qualifier:
radar vs. gauge-adjusted is explained in the docs, not carried in names.

**Never reuse an old slug for a different value.** A rename keeps the key, so
existing installs keep their entity ids and only see the new name; new
installs get the new slug. A new slug must not be one a released version gave
another entity: on an old install that entity still holds it, and HA's
"recreate entity ids" would put the new one on `_2`. `tests/entity_ids.py`
records the released ids by key; the setup test checks new installs against
it, and a docs test checks that the docs' Upgrading page (English and
German) maps every renamed one from its old id to its new one.

`now` means the latest 5-minute analysis, ending at the release time:
`Precipitation intensity now` (RV lead 0 × 12, mm/h) and `Precipitation type
now` (HymecNG). The docs state that "now" is the analysis window, which
ended 3–10 minutes before the value appears. A window total is never `now`.

`Precipitation next 120 min` (RS `_060 + _120`) and `Peak intensity next 120
min` (RV, the max over leads 5–120) cover the whole horizon, so no sum or max
of two sensors is needed in a template. The total is RS's two forecast hours
added, not RV's 24 steps summed, so it is exactly the sum of the two sensors
shown next to it; it is `None` when either hour is, since half a forecast is
not a 120-minute total.

Everything else carries no window, and should keep it that way. The RV 2 h
horizon in particular is a property of the *algorithm*, not of the value, so it
belongs in the docs rather than in four entity names:

- `Precipitation start` / `Precipitation end` answer *when*; outside the horizon
  the state is simply `unknown`.
- `Precipitation expected` is a flag; `off` already covers "not in the horizon".

`Precipitation total` / `Precipitation total daily` are the exception to the
window rule: they hold no window at all (an ever-growing sum since setup). They
are `TOTAL_INCREASING` and keyed on the release timestamp, never on the value
changing: two equally wet hours are two releases, and a release seen twice is
counted once. RW backs `Precipitation total`, the one to use: it is up to date
within the hour, and HA's statistics see each hour one hour late (11:00-12:00
is added at ~12:27), so only the last hour of a day spills into the next.
`sf_2350` backs the daily one, whose rain every day lands in the *next* day's
statistics; it stays (removing it would orphan users' entities), but
`entity_registry_enabled_default=False`. That only
applies when HA first registers the entity, so installs that had it keep it
enabled, and new ones get it disabled; enabling it reloads the entry and it
starts from 0, like any new total. The `sf_2350` coordinator runs either way,
for `Precipitation yesterday`. They are separate entities rather
than one with a source option, because switching the source would make a
`TOTAL_INCREASING` sensor jump (ADR 0005).

**Backfill.** Missed releases (`missed_releases`, at most `max_backfill`: 47
for RW, 1 for `sf_2350`, what OpenData keeps besides the current release: 48 h
of RW runs and 48 hourly SF files) go on a `ReleaseBacklog` (see "Missed
releases"), stored as `pending` in the restore data with the total, so a
restart resumes it (`start_backfill` at startup). A newly counted release is
the retry trigger, not every coordinator update: during a DWD outage the
coordinator's own fast-poll retries would otherwise refetch the backlog each
minute. Both `missed_releases` and `split_fetchable` cut at the same release,
`grid.back(current, max_backfill)`, so a DST day counts as one release and the
walk never goes further back than the window however long the outage: a gap
older than it is logged once (INFO) and left out, as is a pending entry that
aged out. The state is written once per round.

## Missed releases

The totals, the dry streak and the hourly history fetch what they missed
through one `ReleaseBacklog` each (`release_backlog.py`, ADR 0015). Owners
`add()` what they need, `start(latest)` a round, get each fetched release in
`take` and the outcome in `finished`, and store `releases` themselves if they
must survive a restart. The rules are the same for all:

- One round at a time, newest first; releases that join meanwhile are picked
  up by the running round. A release leaves the list only once fetched.
- `is_outage(err)` (`utils.py`) decides after a failure: a 404/410 or an
  unreadable file is skipped and the round goes on, so one hour DWD never
  published cannot hold up the ones before it; anything else (connection,
  timeout, other HTTP errors) ends the round, so an outage costs one request.
- A skipped release is asked for again only once `latest` has moved on; the
  latest itself every time, since its 404 usually means DWD is late.
- Each owner decides when to start: the total with a newly counted release,
  the dry streak with a new reading, the history with an adopted release; never
  with a coordinator's own retries.

The rain-events fill is not one of them: it has a time budget and a fixed
order across three kinds of data.

`Peak intensity next 60 min` / `next 60–120 min` drop the `Precipitation` head
noun on purpose: they are mm/h rather than mm, and the shorter head stops them
reading as near-duplicates of `Precipitation next 60 min` / `next 60–120 min`
in the entity list.

Entity `key`s are separate from names: they are the unique-id suffix, stay
product-prefixed (`radvor_*` / `radolan_*` / `hymecng_*`), and must not change
once released, since renaming one orphans the user's entity.

## Adding a new DWD product

1. Subclass a base in `products.py`: `WholeFileProduct` for one file per
   release decoded whole (HymecNG, RADOLAN), `RadvorProduct` for a RADVOR
   tar (RS, RV); `BaseProductUpdateCoordinator` itself only if neither fits
2. Set `PRODUCT_KEY`, `PRODUCT_LABEL`, `RELEASE_INTERVAL`, `RELEASE_DELAY`,
   `RELEASE_OFFSET` and `OVERDUE_GRACE` (spelled out even when it is just
   `DEFAULT_OVERDUE_GRACE` — a test enforces this), plus
   `MAX_FAST_POLL_INTERVAL` if the default does not fit, and `COVERAGE_KEYS`
   (the sub-keys that are `None` without data for the cell; a test checks
   every product has them)
3. Add its URL pattern to `radar/urls.py` (`_get_url` derives the URL from
   `PRODUCT_KEY`). A `WholeFileProduct` implements the blocking
   `_parse(content, ts)`; the base downloads the file and runs `_parse` in the
   executor. A `RadvorProduct` implements `_fetch_and_parse` (RS reads three
   members by range, RV the whole tar). Keep `_fetch_and_parse` free of side
   effects (anything else goes in `_async_on_new_release`)
4. The cell comes from the grid each file describes in /where
   (`radar/grid.py`), so a product on another polar-stereographic grid needs
   nothing more; one in another projection needs that projection in `grid.py`
5. Add sensor descriptors in `sensor.py` (new `*_SENSORS` tuple)
6. Register the class in `__init__.py` `PRODUCT_CLASSES` tuple
7. Register sensors in `sensor.py` `async_setup_entry`, and add each
   `translation_key`'s name to `translations/en.json` and `translations/de.json`
   (the two files must keep identical keys)
8. Add it to `PRODUCTS` in `scripts/check_release_delay.py`, so its
   `RELEASE_DELAY` is checked against what DWD actually does

## Release timing

Every release computation goes through the coordinator's `schedule`, a
`ReleaseSchedule(grid, delay, grace)` built on each use (so a change of HA's
time zone applies). It is the one place the delay and the grace are applied:
`latest_due(now)`, `stale_at(release)`, `fetch_times()`; never combine the grid
and the delay by hand. Its `grid` is a
`ReleaseGrid(RELEASE_INTERVAL, RELEASE_OFFSET, tz)` on the product's own clock
(HA's local zone for `USE_LOCAL_TIME`, else UTC): `at_or_before`,
`next_after`, `previous`, `back`, `walk`. `schedule.latest_due(now)` is the
most-recent release that is ours to fetch:
```
latest = grid.at_or_before(now - delay)          (now in UTC)
       = floor((now - RELEASE_DELAY - jitter - RELEASE_OFFSET) / RELEASE_INTERVAL)
         * RELEASE_INTERVAL + RELEASE_OFFSET      (on the grid's wall clock)
```
`RELEASE_DELAY` = how long after the nominal product time it's available on OpenData.
`RELEASE_OFFSET` = minute/second alignment of nominal product times within the interval.
A wall time that occurs twice (the autumn hour) means its first occurrence;
no product sits in that hour.

`scripts/check_release_delay.py` (run by `.github/workflows/release-delay.yml`,
scheduled) averages the *observed* availability delay across a rolling window of
recent files — for each file, its `Last-Modified` header (authoritative GMT)
minus the nominal timestamp in its name — and flags any product the instant its
mean lag exceeds its configured `RELEASE_DELAY` — the harmful direction, where
the coordinator fetches before DWD has published (`--grace`, in seconds, defaults to 0; the workflow passes `-10`, flagging a
mean within 10 s of `RELEASE_DELAY`). It
imports the product classes and checks their own constants, so it runs in the
`ha-test` environment.

The workflow only opens/updates a tracking issue (and fails the job) once a
product is flagged on **two consecutive scheduled runs** — a single flagged run
just records the streak (via `actions/cache`) without notifying, so one-off
measurement noise doesn't page anyone. The streak resets to zero as soon as a
run comes back clean.

## Publishing releases

HACS installs from a release asset, not the source tree: `hacs.json` sets
`zip_release` + `filename: dwd_precipitation.zip`, and
`.github/workflows/release.yml` builds that zip. That is what gives HACS a
download count — it reports the asset's GitHub `download_count` for the version
it offers, so the number is per release, not cumulative.

To release (including an RC): save it as a **draft**, then run the workflow
manually with its tag. It builds from the draft's target commit, attaches the
zip and only then publishes, so HACS never offers a release without its asset.
It cannot be automatic: GitHub sends workflows no `created` event for drafts.
A release published directly still gets its zip from the `published` trigger,
but installs fail for the minute or so until it lands.

- The workflow never replaces an existing zip, because re-uploading resets the
  `download_count`. Delete the asset by hand if one really must be rebuilt.

- The zip holds the *contents* of `custom_components/dwd_precipitation/` at its
  root, with no enclosing folder: HACS extracts it straight into
  `config/custom_components/<domain>/`.
- The workflow stamps the tag into the zipped `manifest.json`, so the installed
  version always matches the release even if the bump commit was forgotten.
- HACS reads `hacs.json` from the version it offers, then uses that one manifest
  for every version in its picker — so a release without the asset cannot be
  installed through HACS. Backfill one with the same manual run on its tag. `hide_default_branch` is set because a branch has no asset at all.

## Grid lookup

Every product reads the cell holding the location on the grid **its own file
describes** in its ODIM `/where` group, not on a copy of DWD's grid in the
code (ADR 0010): if DWD moves or resizes a grid, the integration keeps reading
the cell that holds the location. `radar/grid.py` builds the `Grid`; the cell
readers in `radar/odim.py` take the location, read `/where`, and require the
payload to be exactly that grid (which also bounds what a crafted file can
make them inflate, with `MAX_CELLS` on the declared size).

The lookup returns the cell that *contains* the location: project it, then
**floor** its offset from the grid's outer lower-left corner. Never round, and
never take the nearest grid coordinate unless those coordinates are pixel
centres — the corner references are pixel *edges*, and treating them as
centres shifts the lookup by half a cell, which picks a neighbouring cell for
~3 locations in 4 (ADR 0008). A location off the grid raises `OutsideGrid`,
which the coordinator reports as such rather than as a DWD fault.

**Tolerant of spelling, strict on geometry.** Only north-polar stereographic
on an ellipsoid is computed. `projdef` is read in any parameter order, as
bytes or str, with the ellipsoid as `+a`/`+b` or named (`+ellps`/`+datum`
WGS84, GRS80); `+units=m`, `+no_defs`, `+type`, `+wktext` and a zero
`+towgs84` are ignored. Anything else that could move a cell (another
projection, an unknown parameter, a datum shift) raises `UnsupportedGrid`:
refused, never read at the wrong cell. RS, RV and HymecNG describe DE1200 one
way, RW and SF (the RADOLAN edition) another (parameter order, corners rounded
to 8 decimals); both give the same cells. A built grid is cached per
description (`lru_cache`), since every member of a release repeats it.

The config flow cannot read a grid before any file exists, so it only checks
a latitude/longitude box around DE1200 (`COVERAGE_LAT`/`COVERAGE_LON`, a test
checks the box holds the whole grid); a location in the box but off a
product's grid is reported when that product is read.

The reference tier checks the fixture file's grid against wradlib's own grid
(`mode="edge"`), not against a reimplementation of our arithmetic, and pins
wradlib's DE1200 grid to the fixture's corner attributes. Fixture coordinates
are cell *centres*; a corner would sit on the boundary of four cells. The same
wradlib reference (`tests/wradlib_ref.py`) runs daily on live DWD files for
every product via `.github/workflows/live-wradlib.yml` (`tests/live_wradlib/`):
each file's own grid must put fixed locations on wradlib's DE1200 cells with
the same values, and every member's full grid must decode identically. That
is where a DWD grid change shows, since the integration itself follows it.

### DE1200
The grid every product is on today: 1200 rows × 1100 cols of 1 km,
`+proj=stere +lat_ts=60 +lat_0=90 +lon_0=10` on WGS84. The ODIM
`LL_*`/`UL_*`/`UR_*`/`LR_*` attributes are the *outer* corners of the edge
pixels (LL projects to x = −500 m, y = −1 199 500 m); pixel centres sit on
whole kilometres, the north-west one at the projection origin (RV format
description §3.1). Row 0 is the north edge. This is wradlib's
`dwd-radolan-wgs84-de1200` grid; `tests/factories/odim.py` keeps its
description (`DE1200_WHERE`) as test data.

### RADOLAN (RW, SF)
Read in their **HDF5 edition** (`raa01-<p>_10000-<yymmddHHMM>-dwd---bin.hdf5`),
which is ODIM_H5 on DE1200 like RS, with `_parse` reading
`read_odim_composite_at` (ACRR, gain 0.1, nodata 65535 -> NaN -> `None`). The
legacy binary edition (.bz2, national 900x900 grid) is not read; ADR 0004 has
the switch, how the two editions compare, and why SF's `RELEASE_DELAY` was
31 min (30 min 30 s since 2026-11).

## The radar/ directory

wradlib is not a runtime dependency (it pulls in many heavy packages that
cannot be installed in standard HA environments); it is used only by the
reference tiers.

`radar/odim.py` is original code that uses `h5py` directly. It exposes
`read_odim_composite` (physical quantities like RS/RV's `ACRR`, scaled by
gain/offset), `read_odim_composite_at` (the same for the cell holding a
location — what RS/RV/RADOLAN use, since scaling and masking the whole grid to
keep one value was over half the decode time; libhdf5 still inflates the
single whole-grid chunk, so reading fewer *cells* cannot save more) and
`read_odim_classification` (HymecNG's `CLASS` quantity — discrete class
indices returned unscaled, with the `nodata`/`undetect` sentinels preserved so
the caller can tell "outside coverage" from "dry"), with
`read_odim_classification_at` as its one-cell form, which HymecNG uses. Both
cell readers find the cell on the file's own grid (see "Grid lookup"). Every
reader adds the file's `/how` `nodes` (the radars the composite was built
from, as a tuple) to the dataset `what` it returns, as `nodes`; RADOLAN files
list them too. `_odim_metadata` turns it into `ProductMetadata.radars`, which
no attribute shows: it only names the radars a lost cell is missing.
`read_odim_grid` and the whole-grid readers have no runtime caller: they are
the oracle for the parser, reference and live tiers and for `scripts/`.

## Dependencies

Listed in `manifest.json` `requirements`. Only packages with binary PyPI wheels
that install cleanly in HA are acceptable. Do **not** add wradlib, pyproj, xarray,
GDAL, or other packages with complex build requirements.

Current runtime deps: `numpy`, `h5py`

## Distribution

The repository is in the HACS default catalog (`hacs/default`), which the
Marketplace built into Home Assistant 2026.11 reads too; HA 2026.11 blocks
HACS itself and moves its installs over on its own. What either needs:
`hacs.json` in the root (no install or update without it; its
`homeassistant` is the minimum HA version per release), a `version` in
`manifest.json` equal to the release tag, published GitHub releases, and the
brand images (`custom_components/dwd_precipitation/brand/`). hassfest and the HACS action
(`validate.yaml`) check both files. The manifest's `categories` is
`weather_alerts.forecasts`, as for core's `met`: the catalog passes it to the
Marketplace for browsing. hassfest accepts the key from 2026.11 (an unknown
category only warns for a custom integration); the HACS action warns without
it and fails on an unknown one. The install buttons pass the lowercase
category (`category=integration`): `marketplace_repository` for 2026.11 and
newer, `hacs_repository` for older versions, where it opens HACS.

## Checks

Besides the three test tiers, CI (`tests.yml`) runs ruff (F rules only) and
pyright (basic mode, settings in `pyproject.toml` `[tool.pyright]`) on the
component. Pyright checks against HA's own types, so it runs in the
`typecheck` dependency group, which is `ha-test` plus pyright. `ha-test`
is HA's own plugin, `pytest-homeassistant` (imported as
`pytest_homeassistant.common`), each release pinning the HA version of the
same number; Renovate moves the two together, to every beta as well as
every final (`ignoreUnstable: false`), so the suite runs on a release
before it is out. It needs `-p no:respx` (in `addopts`), and pins no numpy, so
`ha-test` pins HA's.

Keep pyright at 0
errors: fix a finding, or ignore it on its line with the reason. The one
such case is the config flow's `vol.Schema`, which HA's annotations call
`probatio.Schema`; HA installs probatio as voluptuous at runtime, and
importing probatio ourselves would break every HA from before that alias.
`reportIncompatibleVariableOverride` is off: HA entities override
`entity_description` and their cached properties by design.

Entities that override `async_added_to_hass` also define
`async_entity_id_changed` (calling only `super()`): that opts them in to HA
2026.11's in-place entity id change instead of a remove and re-add, the
fallback HA drops in 2027.11.

## Documentation site

`website/` is a Docusaurus site, published to GitHub Pages
(`https://hoffmann77.github.io/ha-dwd-precipitation/`) by `docs-deploy.yml`
when a release is published, so it describes the latest release; no
versioned docs. `docs-build.yml` builds it on PRs, and the build throws on a
broken link, anchor or Markdown link. Three docs instances, each with its own
sidebar file:

- `website/docs/` — user docs, at the site root (no homepage: `intro.md` is `/`)
- `website/development/` — contributor docs, at `/development`
- `docs/adr/` — the ADRs, read in place at `/development/adr`, number kept in
  the URL (`numberPrefixParser: false`); a new record joins the sidebar by
  file name

**Every page exists in English and German**, ADRs included:
`website/i18n/de/docusaurus-plugin-content-docs{,-development,-adr}/current/`
mirrors the three folders file for file, and `tests/parser/test_website.py`
fails on a page missing on either side. So a change to a page, or a new ADR,
comes with its German counterpart. German pages say "du", use the entity
names from `translations/de.json`, and give every heading the id of the
English heading it translates (`## Quelle {#dry-streak-source}`), so anchor
links work in both languages. UI labels (navbar, footer, sidebar
categories) are in the JSON files next to them (`npm run write-translations`
adds new keys); `code.json` keeps only overrides of the theme's own German.
`.md` is CommonMark and `.mdx` MDX (`markdown.format: 'detect'`).

The README has a German twin too, `README.de.md` (HACS shows only
`README.md`): both start with the language switch and the documentation
callout, and `test_website.py` checks they have the same headings and link
the same docs pages, the German one under `/de/`.

npm, Node from `website/.nvmrc`; Renovate groups the `@docusaurus/*`
packages. Locally: `npm ci`, then `npm start` (or `npm run start:de`) in
`website/`; search only works in a build (`npm run build && npm run serve`).

## RS product specifics

- **URL**: `https://opendata.dwd.de/weather/radar/composite/rs/composite_rs_YYYYMMDD_HHMM.tar`
- **Archive**: one `.tar` per 5-minute release, containing 25 `.hd5` files (`_000-hd5` to `_120-hd5`)
- **Format**: ODIM_H5 H5rad 2.3, `object=COMP` (Cartesian composite)
- **Quantity**: `ACRR` (accumulated rainfall, mm), `gain=0.001`, `offset=-0.001`
- **Accumulation window**: each grid is a **60-minute** sum, *not* an instantaneous
  rate — `_000`'s `what/startdate..enddate` spans T−60 min to T (verified against
  `tests/fixtures/composite_rs_sample.hd5`: 06:50 → 07:50 for a 07:50 file). So
  `_000` is "precipitation over the past hour" — exposed as `Precipitation last
  60 min` (see "Entity naming") —
  `_060` covers T→T+60, and `_120` covers T+60→T+120.
- **Grid**: `xsize=1100`, `ysize=1200`, `xscale=yscale=1000.0 m`
- **Projection**: `+proj=stere +lat_ts=60 +lat_0=90 +lon_0=10 +x_0=543196.835... +y_0=3622588.861...` (WGS84)
- **Rolling windows**: the members in between are the same 60-minute sum sliding
  in 5-minute steps — lead L covers T+L−60 → T+L, so neighbours overlap by 55 min.
  RS is radar-only, like RV: every member is the sum of the twelve RV 5-minute
  steps in its hour, exactly in almost every cell (ADR 0009). Only RADOLAN
  RW/SF are gauge-adjusted.
- **Fetching**: `RadvorRS._fetch_and_parse()` reads only `_000`/`_060`/`_120`,
  by range (see "Range reads"), whatever the options, and decodes them off the
  loop. The payload is keyed `last_60`/`next_60`/`next_60_120`
  (`_000`/`_060`/`_120`) and `next_120` (`_060 + _120`).

## Peak hourly precipitation

`Peak hourly precipitation next 120 min` is the wettest rolling hour wholly in the
future (windows ending at +60..+120, `FUTURE_HOUR_LEADS`; ties go to the earlier
window), with the window as `data_start`/`data_end` (`None` on a dry forecast)
and the rolling-hour series as `rolling_1h`. RV builds it: `rolling_hour_sums`
adds twelve 5-minute steps per window, from the 25 members RV decodes anyway,
and the series has the 13 windows wholly in the forecast.

With `full_rolling_series` on, the series starts an hour earlier (25 points).
The windows ending at T..T+55 also need the analyses of the 11 releases before
T: `RadvorRV._async_on_new_release` keeps each adopted release's analysis for
an hour (in memory), and `_fetch_and_parse` hands them to `_parse`
(`_past_hour`). The extra points appear only when all 11 are known, so after a
restart, or a release that was never adopted, the series has 13 points for up
to an hour. Missed analyses are not fetched: a background fill like the
rain-events tracker's is not worth it for an attribute nothing records. The
value, its window and the 13 future points are the same either way; a test
asserts it.

RS is summed RV (ADR 0009): exactly in almost every cell, while on wet
releases up to 1.8 % of the wet cells were measured off on DWD's own numbers,
a few by up to 0.54 mm. `tests/live/test_live_download.py` checks it daily by
that share (`_MIN_EXACT_WET`: same coverage, at least 90 % of wet cells
exact). So the series' first point is `Precipitation last 60 min` (RS `_000`)
in almost every cell. A missing RV step counts as 0 because that is what RS
reports at the coverage edge, and both round to the ODIM 0.001 mm resolution
(`MM_DECIMALS`). The entity key
`radvor_peak_1h_120` is product-neutral because RS used to feed it with the
option on.

## Dry streak source

`Timespan without precipitation` resets when a past-hour total reaches
`precipitation_reset_threshold`. The `dry_streak_source` option picks the
product, and its values are product keys, so `async_setup_entry` binds the
entity to `coordinators[source]` directly (options reload the entry, so
binding once at setup is enough):

- `rw` — RW, gauge-adjusted, ~27 min late, counted from its **10-minute
  runs** (`rw_10min`, see "RW 10-minute runs"): the reset shows up to an hour
  sooner than with the hourly run alone, at the same adjustment. The reading
  is `amount`; the reset time is its `source_timestamp`, the end of that
  sliding hour.
- `rs` — RS `_000`, radar only, a rolling hour every 5 min. The reading is
  `last_60`.

Both are 60-minute totals in mm, so the threshold means the same either way.
The unique id does not depend on the source, so the entity and its `dry_since`
survive a switch. There is deliberately no fallback to the other product when
the selected one fails: the entity follows its coordinator's availability.

**Gaps** (ADR 0011). A reading without data cannot reset the streak, so the
streak (`DryStreak`) keeps `watched_until`, the end of the newest hour the source reported.
A new reading whose hour starts after it left time unwatched (no data for the
cell, DWD failing, HA down: `watched_until` is restored with `dry_since`), and
`unwatched_hours` lists the RW clock hours overlapping that stretch. They go
on a `ReleaseBacklog` (see "Missed releases"), stored as `gap_hours` with the
anchor, and are fetched with `rw.async_fetch_release` within `RW_KEPT` (47,
shared with the RW total's `max_backfill`); an hour at or above the threshold
moves `dry_since` to its end, never back. An hour leaves the list once fetched
(dry, wet or without data), and only a *new* reading starts a round, so a
coordinator's own retries never refetch. Hours not released yet wait for a
later reading. RW for both sources: for `rw` it is the same family the source
reads (the :00 run of `rw_10min`). SF is not used for gaps: a 24 h total
against an hourly threshold can only place rain to within a day.

**Startup.** A restored anchor is moved forward by RW's last hour and SF's last
24 hours (`start`), a new install's anchor is the oldest dry time the two prove.
Either may still be downloading then. A restored streak does not need them,
since its downtime is a gap; a new one stays `provisional` and moves back when
they arrive (`prove_start`), until it rains.

The default is `rw`, but **existing installs keep `rs`**. The config entry is at
version 1.2: `async_migrate_entry` writes `dry_streak_source: "rs"` into every
1.1 entry that lacks it, and the config flow writes the default into every new
entry. So every entry stores its source, and changing
`DEFAULT_DRY_STREAK_SOURCE` later never moves an existing install.

## RW 10-minute runs

DWD runs RW every 10 minutes, each run the hour ending at that :x0.
`RadolanRW` (`rw`) reads the run ending on the hour, so every value is a clock
hour; `RadolanRW10` (`rw_10min`) is the same file family on a 10-minute grid
(same URL pattern, same parsing, HDF5 edition). Both have a `RELEASE_DELAY` of
27 min, since every run minute is published alike (ADR 0002 has the measurement).

- **Why :00.** Only a clock hour can be called "previous hour" and line up
  with HA's hourly statistics, and the :00 run is as complete, as timely and
  as strongly adjusted as the :50 one (ADR 0002; `scripts/compare_rw_runs.py`
  measures it, rerun it before relying on that for anything new). SF is only
  published at :50, so `rw` and `sf` windows are 10 minutes apart.
- **`rw_10min` is built only when used** (`is_needed(options)`, checked in
  `async_setup_entry`): when the dry streak counts RW. Otherwise the entry
  makes no extra requests. When built, its :00 run is the file `rw` fetches
  too; both go through the entry's `DownloadCache` (`SHARES_FILES` on the
  RADOLAN products, which also covers `sf`/`sf_2350`), which downloads a URL
  once and keeps it for `SHARED_DOWNLOAD_TTL` (5 min). Failures are not kept,
  and the multi-MB RADVOR tars never go through it. No sensor shows the
  sliding RW hour (ADR 0003); a stored `rw_last_hour_mode` from a pre-release
  is ignored.
- **Never for the totals.** Consecutive runs overlap by 50 minutes, so summing
  them counts each hour six times; `Precipitation total` and its
  missed-release walk stay on the hourly grid of `rw`. The startup downtime
  correction of the dry streak also keeps using `rw`.
- **Off-grid restored totals.** A total stored before 2026.11.0 has a
  `last_release` at :50. `counted_on_grid()` maps it once onto the :00 release
  before the first window that starts after it (ADR 0002), so 10 minutes are
  left out once rather than 50 counted twice. On-grid releases, including
  `sf_2350`'s 23- and 25-hour DST days, map to themselves.

## Range reads

RS/RV tars are plain ustar archives, 25 members in lead order, served as static
files with range support. `radar/tar_range.py` (`fetch_tar_members`) reads the
members a caller needs; `RadvorProduct._async_read_members` wraps it with
`async_get`. Used by RS (3 members, whatever the options) and the RV backfill
(the analysis only). Measured on 12 live archives: RS takes 4 requests and 19-20 %
of the bytes (archives are 3.5-17.5 MB), an RV analysis 1-2 requests and 4-7 %.

- A 128 KiB head gives member 0 and the file size. The last wanted member is
  found from the end of the file first, then the rest by *interpolating*
  between known headers: member sizes shrink with lead, so extrapolating from
  the head alone misses the middle member by up to a whole member.
- Windows are scanned at 512-byte alignment for blocks that start with the
  member-name prefix and pass `tarfile`'s checksum, so HDF5 data cannot pass
  for a header.
- DWD promises neither the layout nor range support. Anything unexpected — a
  200, an unexpected first member, a header not found within `MAX_REQUESTS`,
  a 206 that does not match the request, a file replaced between requests
  (`If-Range` turns that into a 200) — falls back to the whole archive,
  with one WARNING per run of fallbacks and an INFO once range reads work
  again (values are unaffected, the data volume is not). A
  failed fetch (404, network) is not a fallback case and raises as usual.
- Not worth it elsewhere: RV needs all 25 members every release, HymecNG is one
  gzip chunk, RADOLAN files are a single small HDF5 (RW ~30 KB).

## Stored state

The rain-events tracker and the hourly history each keep a file per entry, two
separate ones (ADR 0014), through one `StoredState` each (`stored_state.py`).
A `StateFile` names the file, its version and its parser; its key and version
are pinned by a test, since changing either abandons what users have stored.

- Loaded once, on first use, behind a lock. A file that cannot be loaded
  (damaged, another version's) or whose parser raises is discarded once with
  the file's own warning, and the state starts empty.
- `save_soon()` writes within `SOON` (10 s); `save_idle()` at the entry's
  `SaveDeadline`: a due time `IDLE_SAVE_DELAY` (6 h) ahead that later releases
  do not move, made in setup and shared by every file of the entry, so a dry
  day costs four writes. Not a plain long `async_delay_save`: HA restarts that
  timer on every call, so a store saved with every release would only ever
  write at shutdown.
- Unload writes at once (an options reload must read it back). Setup deletes
  the file of a feature that is off, `async_remove_entry` both.

The owner keeps its data, its validation, and the decision what is urgent. The
totals and the dry streak use HA's restore data instead.

## Rain events
The `Rain events` sensor (`sensor.<device>_rain_events`, key
`radvor_rv_rain_events`) publishes the tracker's view (schema 1) as its
attributes, a contract with blueprints: field names and semantics in the
docs page `website/docs/entities/rain-events.md`. `radar/rain_events.py` holds the logic;
`RainEventsTracker` (`rain_events_tracker.py`) its life in HA (store, fill,
save policy, warnings); `RainEventsSensor` in sensor.py is the entity. The
tracker is `entry.runtime_data.rain_tracker`. `build_rain_tracker` makes it in
one go at setup, once every product exists and before the first refresh: every
part is a required keyword (an absent one an explicit `None`), so a forgotten
part is a `TypeError` rather than a gap in the events. It listens to the
releases of RV and HymecNG, which do not know about it.
`value_key` picks what it follows: RV's own cell, or with the neighbourhood
evaluation on the wettest cell nearby. Building one also sets HymecNG's
`reads_nearby`, so the types around the location are decoded only then.

- **Built when needed.** `build_rain_tracker` builds a tracker only when
  `tracks_rain_events(entry, options)`: the `rain_events` option (Advanced,
  default off) or any rain-warning subentry (ADR 0013; ADR 0006 had the
  option gate all of it). Without one there is nothing to track, so an entry
  that uses neither makes no fill requests and writes nothing. The option
  only controls the entity: turning it off removes the entity from the
  registry (rather than leaving "no longer provided"), and setup deletes the
  store once neither needs it, so using it again starts clean.
- **Own entity** (ADR 0006: not an attribute of `Precipitation expected`, as
  in pre-releases). The state is
  `overall_status()`: `ongoing` if any event is, else `upcoming`, else `none`
  (an `unseen` event alone is `none`), so a blueprint can trigger on the state.
  All `VIEW_KEYS` are unrecorded. A tracker failure leaves the view out, so
  the state is `unknown`, not a guess.

- **Steps.** The measured step ending at T is the RV analysis (lead 0) of
  release T, and no other release has it, so the integration keeps measured
  steps itself. The published series is 12 measured + 24 forecast steps; the
  tracker keeps at least `MEASURED_STEPS` (24, two hours), published on their
  own as `measured_start` + `measured`, so a blueprint can reach back to the
  newest RW hour. That is retention only (`_prune`): the timeline, the fill
  and the events still use the published hour and `_keep_from`, and a test
  asserts the events are the same with 12. With an hourly history that may
  fetch, the tracker is built with the newest RW hour held
  (`newest_rw_hour`), and the fill round also fetches the unknown steps of
  `measured` after it (`late_steps_to_fill`), after the published hour's
  analyses and types, within the same budget. They are recorded with
  `record_late`: shown in `measured`, but in `state.late`, which
  `_event_step` turns into unknown for every event computation, so a value
  arriving after the events were judged never moves one. A step
  is wet strictly above `wet_step_milli(rain_event_threshold)` thousandths
  (integer arithmetic; selects exactly the steps above option/12).
- **Recomputed, not accumulated.** The state keeps every measured step from
  the start of the oldest ongoing event (two steps earlier, which decide
  `start_clipped`) and from its onset snapshot. Each release rebuilds the
  timeline and recomputes every event's amounts and peaks from its own steps.
  This is a deliberate deviation from the spec's incremental accumulators: same
  values, but a late fill can never be counted twice and `observed` can never
  go down (ADR 0006). A multi-day event is a few KB of store.
- **Unknown steps bridge, bounded.** An unknown step never splits a run;
  for *ending* an event it counts as dry only once it has left the window (it
  can no longer be filled), which then ends the event as `end_clipped`. More
  than `MAX_UNKNOWN_BRIDGE` (36 steps, 3 h) unknown in a row count as dry, so
  a restart mid-storm keeps the event and a multi-day outage does not glue new
  rain onto an old event.
- **Ended events** move to `last_ended` and are final; their span is kept in
  `ended_spans` while it is in view, so their rain is not picked up again.
- **Fill before matching.** `RainEventsTracker._async_fill_missed` fetches each unknown
  measured step in the window (analysis only, by range), newest first,
  sequentially, within `RAIN_FILL_BUDGET`; the first failure ends the round,
  with one warning per run of failures (running out of budget is not one).
  A release without data for the cell is recorded as such and not refetched.
  The order is load-bearing: updating first and recomputing after the fill
  can swap event ids and lose `forecast_at_onset` when it rained during a
  downtime. Since setup waits for RV's first refresh, a release with steps
  to fill hands fill + update + publish to an entry background task
  (`_async_fill_and_track`), and the sensor keeps the view it showed before
  (none right after a restart). Later releases queue behind a running round,
  so the tracker always sees releases in order.
- **Persistence.** A file of its own (`RAIN_EVENTS_FILE`, see "Stored
  state"), saved soon while something is at stake (an event, an unknown step,
  a wet step in the published hour, a new `last_ended`), else at the idle
  deadline. `RainEventsState.from_dict` checks every field `update()` reads;
  a discarded file costs the event ids and up to an hour of history, where
  keeping it would fail every release. The views are stored too, and must be: an
  `unseen` event is republished from its last view, and the stored view
  answers the same release after a restart without processing it twice.
- **Isolation.** A tracker failure is logged once and leaves the attribute
  out; it never fails the RV update the other sensors depend on.
- **Precipitation type** (ADR 0012). Each measured step can carry the
  HymecNG label of the moment it ends (`RainEventsState.types`, by step end;
  `type_nodata` for a file without one, not refetched). HymecNG records it
  through `async_record_type`, usually before RV adopts the same release;
  recording by step time leaves nothing to race, and a late type counts from
  the next release. The fill round fetches missed types after the analyses,
  wet steps in the published hour only (`types_to_fill`). Published as
  `observed.types` (wet measured steps per label) and `type` (the latest
  wet measured step's). **Measured only:** an upcoming event's `type` is
  `null`, and nothing is estimated (no neighbouring cell, regional summary or
  temperature rule); a label is published as DWD gives it, even
  `no_precipitation` on a wet step. Old stores and views read as no type known.
- **Threshold.** `rain_event_threshold` is independent of
  `precipitation_threshold` (no `max()`); changing it drops the events (new
  ids) but keeps the measured steps and `last_ended`.

## Hourly history

`Hourly precipitation history` (`sensor.<device>_hourly_precipitation_history`,
key `radolan_rw_history`, diagnostic) publishes the RW clock hours the entry
keeps, for blueprints that sum rain over many hours (ADR 0014):

- **Opt-in, three options** (section `hourly_precipitation_history`; the
  section name must not be an option key): `hourly_history` (default off),
  `hourly_history_hours` (1-168, default 72) and `hourly_history_fetch`
  (default on). Off removes the entity from the registry and setup deletes
  the store, like Rain events.
- **Follows the RW coordinator**, never an entity (`build_hourly_history` at
  setup; `entry.runtime_data.hourly_history`, and `RadolanRW.history` for the
  lookup below):
  the total can be disabled, and the history must not depend on it. Not on
  `RadolanRW10`, which inherits from `RadolanRW`: its sliding hours are not
  clock hours.
- **Kept, not fetched again.** Its release listener records the adopted
  hour; `RadolanRW.async_fetch_release` records every hour another caller
  downloads (the total's backfill, the dry streak's gap check) and answers an
  hour already held from the history, with the clock-hour window as metadata.
  That is the one exception to `async_fetch_release` having no side effects.
- **Fill.** With the fetch option, every adopted release starts a round of the
  history's `ReleaseBacklog` (see "Missed releases") for the missing hours
  OpenData still keeps (`RW_KEPT`, in `const.py`), with one INFO per run of
  rounds with a failure. Its list is recomputed from the hours held, not
  stored. The fill downloads through `async_download_hour`, past the lookup.
- **View.** The window ends at the newest RW hour *due*
  (`schedule.latest_due(now)`), so a late hour shows in
  `missing` instead of vanishing. `hours` maps each held hour's end to its mm
  (`None`: no data for the cell); `missing` lists the rest; `hours_kept`.
  The state is the newest hour held. Always available: the hours held stay
  valid while DWD is late. All three attributes are unrecorded.
- **Rolling totals.** `RollingTotalSensor` (keys `radolan_rw_last_<N>h`,
  `ROLLING_TOTAL_HOURS` in `const.py`, no 24: that is SF's) sums the N hours
  ending at the newest hour held (`HourlyHistory.total`), `None` while any
  is missing or without data. Only with the history, and only for N up to
  `hourly_history_hours`; the others are removed from the registry.
  Availability is RW's (`data_is_reportable`), unlike the history sensor.
- **Persistence.** A file of its own (`HISTORY_FILE`, see "Stored state"),
  saved at the idle deadline and soon after a fill round that fetched hours.
  If it had to be discarded, the fill refetches what OpenData keeps.

## Rain warnings

User-defined warnings ("Laundry, 60 min"), each a config subentry of type
`rain_warning` (ADR 0013), on the Rain events tracker and nothing else:

- **A filter, not an event model.** `radar/rain_warning.py` judges the
  tracker's view (`data["rain_events"]` on `rv`): `rain` if an ongoing event
  passes the filter, `soon` if an upcoming one that passes it starts within
  `lead_time` minutes of now, else `dry`; no view (`None`) is unknown, never
  dry. The filter compares the event's `total` block (`mm`,
  `peak_1h.mm`, `peak_10min.mm`) with the optional minimums, `combine` "any"
  or "all"; no minimum passes every event. The `type` attribute is the
  event's measured `type` from the view (ADR 0012): `None` while upcoming,
  never an estimate.
- **Per release.** A verdict is judged once per view object
  (`RainWarning.evaluate` keys on identity), at the `now` of the first entity
  asking, so both entities agree and the memory moves once per release. No
  tick: the state changes with RV updates only, `start` is a timestamp.
- **`on_since`** on the status sensor: when the warning turned on for the
  verdict's event (now for a new event id, None while dry), kept across
  restarts as RestoreEntity extra data `{event_id, on_since}` and used only
  for the same event id. The blueprint skips an event when the automation's
  `last_triggered` is at or after it (a restart or reload broke its run).
- **Memory, in memory only.** A pass is kept per event id until the event
  leaves the view, and inherited through `absorbed`; an upcoming event that
  was `soon` stays `soon` for one `unseen` release, and a held one is not
  held again. A restart judges afresh.
- **Subentry data** is typed like the options: `DEFAULT_RAIN_WARNING` and
  `rain_warning_rule()` (`lead_time` int 5-120 step 5, minimums float or
  absent, `combine`). The flow stores only the minimums that were set, and
  rejects an empty name or one another warning of the entry has, compared by
  `slugify`.
- **Own device per warning.** HA keeps a device in one subentry; adding a
  subentry's entities to the location's device moves it (reported now, an
  error from 2027.8). So `RainWarningEntity` puts both on a device
  `(DOMAIN, f"{entry_id}_{subentry_id}")` named `f"{entry.title}
  {subentry.title}"`: `binary_sensor.<location>_<warning>_rain_warning`
  (on for rain/soon) and `sensor.<location>_<warning>_rain_warning_status`
  (enum, the unrecorded `rain_warning.ATTRIBUTES`). Unique ids
  `<entry_id>_<subentry_id>_rain_warning` / `..._rain_warning_status`.
  Entities are added per subentry with `config_subentry_id`.
- **Lifecycle.** Adding, reconfiguring or deleting a subentry runs the
  update listener, which reloads the entry; HA removes a deleted subentry's
  device and entities. `entry.runtime_data.rain_warnings` holds one
  `RainWarning` per subentry id, built at setup.
- **Minimum HA 2025.4** (`hacs.json`): the subentry flow uses `_get_entry`
  and `_get_reconfigure_subentry`.

## Options form

The options form has one `data_entry_flow.section` per group of sensors,
`OPTION_SECTIONS` in `config_flow.py`, in this order: `rain_forecast`
(`precipitation_threshold`, `start_end_mode`, `precipitation_end_algorithm`),
`dry_streak` (`precipitation_reset_threshold`, `dry_streak_source`),
`rain_event_tracking` (`rain_events`, `rain_event_threshold`; collapsed unless
`tracks_rain_events`) and `advanced_options` (`extra_state_attributes`,
`full_rolling_series`, `unavailable_when_stale`; always collapsed). A test
checks every option is in exactly one section. Only the *form* is nested:
`async_step_init` flattens every section before saving, so every key stays
flat in `entry.options` and no migration is needed. A new option gets its key
and default in `DEFAULT_OPTIONS`, a field of the same name on `DwdOptions`,
which is built from that table (a missing field fails the first
`from_options`), and a place in `OPTION_SECTIONS`; the form and every consumer
take the default from there. `DwdOptions` is a snapshot, which is enough
because saving the options reloads the entry.

The strings live under `options.step.init.sections.<section>`. They are for
users without our background: a label says what to choose, in the words of the
form ("Only count rain heavier than", with the unit from the selector, not in
the label), and the help text says in a sentence or two what it changes, in
plain words. The details go to the docs: the step description and the help
texts (`data_description`, Markdown) link there through the `{docs_url}`
placeholder (`DOCS_URL` in `const.py`), German ones to `{docs_url}/de/...`. A
section's description is plain text, so it cannot hold a link. A test checks
every link finds its page and anchor, and that both languages link the same.
`website/docs/getting-started/configuration.md` follows the form section by
section, its headings the form's labels with the anchors they had before
(`{#rain-detection-threshold}`). HA 2026.10 installs `probatio`
as `voluptuous` at import time, which is why `vol.Schema` inside `section`
serializes; a script importing `voluptuous` before `homeassistant` sees the
real one and cannot serialize the form.

## HymecNG product specifics

- **URL**: `https://opendata.dwd.de/weather/radar/composite/hymecng/composite_HymecNG_YYYYMMDD_HHMM_000-hd5`
- **Archive**: none — one plain `.hd5` file per 5-minute release (single `_000` grid)
- **Format**: ODIM_H5 H5rad 2.3, `object=COMP`, `quantity=CLASS`, `gain=1`, `offset=0`
- **Grid**: DE1200, described in /where exactly as RS/RV describe it
- **Encoding**: `uint8` class index 0–10; `nodata=255` (outside coverage → sensor `unknown`), `undetect=254` (scanned, no echo → `no_precipitation`)
- **Classes** (`PRECIP_TYPE_BY_INDEX` in `const.py`): 0 no_precipitation, 1 not_classified, 2 drizzle, 3 rain, 4 freezing_drizzle, 5 freezing_rain, 6 sleet, 7 snow, 8 graupel, 9 hail, 10 large_hail
- **Sensor**: one `SensorDeviceClass.ENUM` "Precipitation type now" sensor (key `hymecng_precipitation_type`); state labels are translated via the `precipitation_type_now` entity translation key
