# 0015 — Missed releases share one backlog, and a missing file does not hold up the rest

Status: accepted (2027.1.0)

## Context

Three features catch up on releases missed while Home Assistant was down or
DWD failed: the running total, the dry streak's gap check
([0011](0011-dry-streak-gaps-checked-against-rw.md)) and the hourly history
([0014](0014-rain-history-is-kept-not-fetched.md)). Each had its own loop for
it, and they had drifted apart:

- The total went oldest first and tried every release, whatever failed. With
  DWD unreachable that was up to 47 failing requests, again with every new
  hour.
- The dry streak and the history went newest first and stopped at the first
  failure. An outage cost them one request, but one hour DWD never published
  stopped every round at the same place: the hours before it were not fetched
  until they were too old, and rain in them never reset the streak.

## Decision

- One `ReleaseBacklog` keeps what is needed and runs the rounds: one at a
  time, newest first, a release leaving the list only once fetched. Its owners
  say what they need, take what was fetched, and store the list if they have
  to. The sum of the total does not depend on the order.
- **What failed decides what happens next** (`is_outage`). A 404 or 410, or a
  file that arrived and could not be read, is a problem with that one file: it
  is skipped and the round goes on. A connection error, a timeout or any other
  HTTP error means DWD is not serving, and ends the round.
- A skipped release is asked for again once a newer release is due, not with
  every round: the dry streak starts one every 5 minutes when it counts RS.
  The newest release due is exempt, since a 404 for it usually means it is
  only late.
- The rain-events fill keeps its own loop. It shares a time budget between
  three kinds of data in a fixed order, and its steps leave the window within
  an hour or two, so a missing one cannot block for long.

## Alternatives turned down

- **Stop at the first failure for all three**, newest first. Simplest, and one
  request per outage, but the total would then lose the rain of every hour
  before one DWD never published.
- **Try everything for all three**, as the total did. Correct, but it repeats
  dozens of requests during an outage, each of which may take half a minute to
  time out.
- **Give up on a release after some number of 404s.** DWD does publish late
  by hours after an outage of its own; asking once an hour until the file is
  too old costs at most 47 small requests.
