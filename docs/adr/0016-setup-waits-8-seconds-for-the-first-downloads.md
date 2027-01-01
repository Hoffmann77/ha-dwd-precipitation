# 0016 — Setup waits at most 8 seconds for the first downloads

Status: accepted (2027.1.0)

## Context

Setup downloaded every product once, in parallel, and waited for all of them.
Home Assistant's startup waits for setup, so the slowest download decided how
long everything else had to wait. That is usually RV, the one product that
needs its whole archive (3.5-17.5 MB).

[#163](https://github.com/Hoffmann77/ha-dwd-precipitation/issues/163) reports
what that costs on a slow connection to DWD OpenData: 36 s for an 11.6 MB RV
archive, and a setup of 157 s that held up the whole system. Every other
product had arrived within 6 s. No limit applied: a request is only given up
after 30 s without any data, and is then started once more from the beginning.

## Decision

- Each first refresh runs as a background task of the entry. Setup waits for
  them for `FIRST_REFRESH_WAIT`, 8 s, and no longer than they take.
- **A download still running then is not cancelled.** It goes on, and its
  coordinator publishes the release like any later one. The entities exist
  from the start and are `unavailable` until then. Unloading the entry cancels
  it.
- The entry is "not ready" only if every product *failed*. One that is still
  downloading has not failed, and is not in the warning about products DWD did
  not serve.
- 8 s is enough for everything but RV on the connection reported, and below
  the 10 s at which Home Assistant warns about a slow integration.
- **No option.** With a fast connection it would change nothing. With a slow
  one, turning it off would only bring the delay back.
- What needs a first release at startup copes with one that comes later. The
  rain events and the hourly history listen from before the first refresh, and
  the totals count a release whenever it arrives. A restored dry streak has its
  gap check ([0011](0011-dry-streak-gaps-checked-against-rw.md)). A new one,
  whose start rests on RW and SF, moves back when they arrive, unless it has
  rained since.

## Alternatives turned down

- **Not waiting at all.** Startup would never be held up, but every sensor
  would be `unavailable` for a moment after every restart, on fast connections
  too, and automations can react to that. Setup could also not tell that DWD
  is unreachable, which is when Home Assistant should retry the entry.
- **Always leaving RV for later**, as the issue proposes. That takes its
  sensors away for about a minute after every start, for everyone.
- **A time limit that cancels the download** (`asyncio.wait_for`). The next
  attempt would start the same slow download from zero.
