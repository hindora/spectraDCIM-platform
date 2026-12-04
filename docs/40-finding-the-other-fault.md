# 40 — Finding the other fault during an incident

Status: **plan.** Written 2026-11-26 against platform `2d3c862`, during a live
all-chillers run (forced `Alarm_HighPressure` on six chillers, both sites).
§10 is the order of work; all four phases are built.

## 1. The problem

Twelve minutes into the run the home page read Cooling & Environment 870,
IT 310, and 1,268 conditions were open. An operator looking at that page
cannot tell whether a CRAH fan that failed for its own reasons is among them.

The platform already knew most of the answer. Of the 1,268:

| | Folded under the chiller incidents | Not folded |
|---|---|---|
| IT equipment | 375 | 0 |
| Environmental | 804 | 48 |
| Cooling | 31 | 10 |

The home counters count everything on purpose (`repositories/sites.py`: a
strip that read "6" during a stopped plant with 659 alarms open hid the size
of the event). That reason stands. What is missing is the second number, and
the 58 "not folded" is itself wrong: an honest count is 2, the two incidents.

## 2. What was already there

- `alarm.is_symptom` + `root_cause_alarm_id`: folded under a cause, hidden
  from the list by default.
- `attributes->'l5'`: tied to a cooling root, folded or not. A consequence
  worse than its cause stays visible, one per kind per room.
- `anomaly_incident.member_alarm_ids`: roots, peers and members of an open
  incident. `cascade_incident`: the one common alarm an incident raises once
  three devices are affected.
- `/sites/overview` returns `by_category_folded` and `folded`. The home page
  reads neither.
- The alarm panel has a `Standing` filter (Cause / Consequence / Stands
  alone) inside a menu, built on `is_symptom`.

## 3. One definition, used everywhere

An open condition is **under a cause** when either holds:

1. `is_symptom` (any layer: management, fieldbus, power, cooling); or
2. it belongs to an open incident and is not that incident's lead.

Everything else is **independent**. An incident is answered through exactly
one alarm, its **lead**: the `cascade_incident` alarm when there is one, else
the incident's root alarm, else (a room incident, which has no root) its
earliest member.

So an incident of any size adds exactly 1 to the independent count, and a
fault that has nothing to do with it adds 1 more. That is the number the
operator needs to see move.

Two columns on `alarm` carry it, written by the correlator in the transaction
that writes the incident, so every count is a plain predicate with no join:

    incident_id    uuid NULL      -- the open incident this alarm belongs to
    incident_lead  boolean        -- this alarm speaks for that incident

    under_cause := is_symptom OR (incident_id IS NOT NULL AND NOT incident_lead)

Not derived at query time from `member_alarm_ids`: at 100k–200k devices an
incident can hold tens of thousands of members and the home page asks every
thirty seconds.

This axis is separate from **folded** (`is_symptom`). Folded decides what the
list hides and what notifies. Under-a-cause decides what the counters and the
filter split on. A critical inlet in Hall B that stays visible as its room's
representative is not folded and is under a cause.

## 4. Making the count honest (the correlator)

Read off the live run; each is a case where the answer was "independent" and
should not have been.

| # | Seen live | Why | Change |
|---|---|---|---|
| C1 | 4 of 6 chiller alarms outside both incidents | A plant root joins an incident only if some member picked it; every member picks the earliest chiller | Open root-eligible plant alarms in the incident's site join as peers, as unit alarms already do by room |
| C2 | `equipment_alarm` (high CHW supply) on the root chiller stood alone | `pick_root` never ties an alarm to its own device | A later cooling condition on a machine that already carries the incident's root is a member: one machine, one story |
| C3 | 24 `humidity_low`, 24 `dew_point_high` stood alone | Only thermal types are symptoms | Humidity-family alarms follow the heat: tied to a root when the same room already has heat tied to it |
| C4 | Roots, peers and the common alarm all counted | No lead | §3 |

Guards, so a second real fault is not swallowed:

- C1 takes only capacity-loss conditions (`root_eligible`). A dirty filter or
  low delta-T at the same site stays independent.
- C1 has a start bound: the alarm began no earlier than `LEAD_S` before the
  incident's root. A chiller that has been in alarm since yesterday is not
  part of this morning's event.
- C2 excludes `NOT_A_CAPACITY_LOSS` types and anything that began more than
  `LEAD_S` before the root.
- C3 needs heat in the same room tied to the same root, and the humidity
  alarm must not predate the root by more than `LEAD_S`. Low humidity in a
  room that is not hot is a humidifier fault and stays independent.
- C3 never applies to `humidity_*` on a cooling unit; only rack and room
  sensors.
- Nothing here changes what is a root. `NOT_A_CAPACITY_LOSS` still keeps
  humidity from explaining heat.
- Fan, PSU, link, power and unreachable alarms are never tied by this layer.
  A server fan that dies in a hot hall stays independent, which is the whole
  point.
- Fire rooms and maintenance-shelved alarms: unchanged, still excluded.

Expected on a rerun of this fault: independent = 2 (one lead per site).

## 5. The home page

### 5.1 Strip counters

The big number becomes what is independent. The size of the event stays on
the face of the counter, in the line that already exists under the name.

    quiet                         during the run
    ┌───────────────────┐         ┌───────────────────────┐
    │ 12  ❄             │         │ 2  ❄                  │
    │ Cooling & Environ │         │ Cooling & Environment │
    │ 3 alarms          │         │ 2 alarms              │
    │                   │         │ +880 under a cause    │
    └───────────────────┘         └───────────────────────┘

- Number: independent conditions in the group. Tone and `zero` follow it.
- Under the name: `N alarms` counts the independent alarms. Under that, when
  anything is under a cause, `+N under a cause` in faint ink. Its own line:
  a counter is 158px wide and the two do not fit on one. Both lines are
  always rendered, so the baseline does not move.
- Nothing independent but something under a cause: the number is `0` in the
  domain's ink, not the faint zero, and the line reads `+310 under a cause`.
  A domain in the middle of an incident must not look quiet.
- Two click targets. The number opens the panel on INDEPENDENT; the
  `+N under a cause` text opens it on UNDER A CAUSE. Whatever was clicked is
  the number the panel totals to.
- Tooltip says all three: "Cooling and environment: 2 independent, 880 under
  a cause, 882 open."
- The middle Alarms counter gets the same treatment over alarms only.

### 5.2 Site and room cells

A cell prints the independent count. With none independent and some under a
cause it is drawn outlined rather than filled and prints the under-a-cause
count in faint ink. Outline against fill is the second channel; the hue does
not change. Tooltip as above. A click opens the panel on whichever number
the cell printed.

### 5.3 The panel (superseded by 5.6)

Built in phase 2 and removed the same day at the operator's request: three
halves to choose between was one choice too many. Kept here as the record of
what was tried. The `standing=independent|under_cause` filter it used stays
in the API.


A segmented strip on the Live tab, above the filter bar, replacing the
Standing menu:

    ┌──────────┬────────────────┬──────────────────┐
    │ ALL  882 │ INDEPENDENT  2 │ UNDER A CAUSE 880 │
    └──────────┴────────────────┴──────────────────┘

The house segmented control at 28px, counts in faint ink, ALL first. Room
rows, facet counts, CSV and the trend all follow it, as they follow every
other filter. Not shown on History: a cleared condition has dropped its mark.
The `standing` API parameter keeps its old values and gains `independent` and
`under_cause`.

Empty states, each a sentence:

- INDEPENDENT, none: "Nothing here stands on its own. All 880 open conditions
  follow a cause."
- UNDER A CAUSE, none: "Nothing here follows a cause."

### 5.4 Grouped by cause (built)

On UNDER A CAUSE the table's first level is the cause, not the room:

    ▸ CHL1-DC1-CP: chiller high pressure and 2 more plant machines   692   CRITICAL   07:50
    ▸ CHL3-DC2-CP: chiller high pressure and 2 more plant machines   560   CRITICAL   07:50
    ▸ OOB2-DC1-HA-R1-03 unreachable                                   21   MAJOR      06:12

A row opens to the rooms under it, then the conditions, with the one pager.
An incident row links to `/incidents/:id`. Causes that are not incidents (a
dead switch with unreachable devices folded under it) are rows too, linked to
the device.

A condition is under its open incident if it has one, else under the alarm
it is folded beneath (`cause_key_sql`). `GET /estate/alarm-causes` returns
the causes; `/estate/alarms`, `/estate/alarm-trend` and `/alarms` take
`cause=` back, so a cause row, its rooms and their conditions are one
population. A fold whose root row has gone has no key: it is a row named "A
cause no longer on record" that says its conditions are under ALL.

Phase 3 also fixed a phase-2 defect: `/alarms` rejected `standing=independent`
and `standing=under_cause`, so a room opened under either half read "Could
not load this room".

### 5.5 New while an incident is open (built)

Per site, while an incident is open there, an alarm is **new outside the
incident** when it is of class alarm, nobody has acknowledged it, it is in no
incident and under no cause, it began after the earliest open incident at
the site did, it is less than 15 minutes old, and it is more than 75 s old.
The last condition is one correlation sweep and slack: a consequence the
sweep has not tied yet is not "something else", and without it every event
would flash a NEW line in its first minute.

The rail gets one line after each site's incidents, "N alarms outside the
incident", that opens the Alarms panel on INDEPENDENT for that site. Those
conditions carry a NEW mark. The line leaves when each is acknowledged,
clears, or turns 15 minutes old. Alerts never raise it. A second incident at
the same site is not counted here: it has its own row on the rail.

Not built from the earlier draft: sorting the panel newest first. The panel
is ordered by room; the NEW mark is what finds the row.

### 5.6 The live board (built; replaces 5.3 and the live room table)

Operator's call, 2026-11-26: the panel needs no ALL / INDEPENDENT / UNDER A
CAUSE choice. The Live tab of every alarm panel is one list, worst first:

    ▸ CHL1-DC1-CP: chiller high pressure and 2 more …   4 rooms   499   CRITICAL   2h
    ▸ CHL3-DC2-CP: chiller high pressure and 2 more …   4 rooms   392   CRITICAL   2h
      NEW UPSA-DC1-UR: UPS output overload             UPS Room · DC1     CRITICAL   2m

- A cause (an incident, or an alarm with conditions folded beneath it) is
  one row that opens to its rooms and then to their conditions.
- An alarm under no cause is a row of its own and opens to its detail.
- An incident's lead and a fold's root are not listed again: the cause row
  says them. Only when that cause row is in the same list - a power
  incident's lead stays on a cooling panel whose list has no row for it.
- Order: severity, then causes before single alarms, then size, then newest.
- `GET /estate/alarm-board` returns it, paged in the database over a total
  order, with `q` searching titles and the devices, conditions, rooms and
  sites under each row.
- The Live filters pick ROWS (2026-12-04). Severity, Class and Handled are the
  row's own; Device and Condition are what is under it. The number beside a
  value is the rows it leaves, and the heading is the rows too, with the
  alarms and alerts in them beside it. They used to pick conditions, so MAJOR
  listed a CRITICAL incident, and a panel of one row was headed 499. `Found
  by` is on History only.
- An incident is shown as one only once it is a cascade: its common alarm
  is up (consequences on three devices, `CASCADE_MIN_DEVICES`, the ISA-18.2
  flood point). Before that its row is its root alarm - "CHL1-DC1-CP:
  Chiller high pressure", linked to the device - with what has followed it
  so far under it. Operator's call, 2026-11-26: when a chiller's alarms
  arrive it is the chiller; it becomes the incident later. The counters do
  not move at the switch: it is one row either way. The incident rail and
  the incident pages are unchanged and show it from the moment it opens.
- Once a cascade, always an incident on the panel, until it resolves. The
  common alarm clears when fewer than three devices are still affected, and
  the lead passes to the last open member; neither ends the row. The panel
  groups every condition by the counters' key (`board_key_sql`), so an
  incident's lead is inside its row at every stage. Operator's call, same
  day, after the network room's last two hot CPUs were listed one by one
  while their incident was still open.
- History is the same table (2026-12-04, replacing the rooms): what was raised
  in the window, newest first, with when it began, how long it lasted and
  whether it is over. An incident holds everything it ever held, as its page
  does. Anything else is one row per device and condition, saying how many
  times it came back. The conditions in the rows add up to the trend chart.
- A row's counts are what is INSIDE it, and are headed so: a row is answered
  once. The incident's own common alarm is not among them, and one reading past
  two limits (inlet high, inlet critical) is one condition, at the worse of
  them while that is up (`lower_band_sql`). The chart and the incident page
  count the same way; a device's own list still shows both.
- The class is decided on each condition. An incident is an alarm once it has
  held one, and otherwise an alert; its common alarm takes the same class
  (it was always an alarm, also over warnings alone).
- The ALARMS cells on Thermal and Power count these rows too, so a cell is
  the length of the list it opens.
- The counters and cells print the length of this list (operator's call,
  same day: IT read 0 during the plant failure while its panel listed the
  two incidents). Each condition maps to the row that says it
  (`board_key_sql`: its cause, else its incident if it is the lead, else
  itself) and a counter is the number of distinct rows in its domain - per
  strip group in one DISTINCT, never summed from the categories, so a cause
  reaching cooling and environmental is one Cooling row. The number of
  conditions under a cause stays on the line beneath.
- History's CSV is its rows, every one the filters leave.

## 6. Edge cases

Counting

- **No incident, no folds.** Identical to today, to the pixel: number = all
  open, line = `N alarms`.
- **Folds without an incident** (dead OOB switch, 21 unreachable folded). The
  root is independent, the 21 are under a cause. No incident row exists and
  none is needed.
- **Incident too small for a common alarm** (under three devices). The root
  alarm is the lead.
- **Room incident** ("3 devices hot, no cooling alarm"). No root, no common
  alarm: the earliest member is the lead, or the incident would add nothing
  to the independent count and vanish from it.
- **Lead in another category.** A power-tier incident's lead is a `power`
  alarm; its consequences are `cooling` and `it_equipment`. Cooling then
  reads `0 +431 under a cause`, Power reads 1. Correct: the thing to answer
  is in Power.
- **Lead acknowledged.** Still open, still the lead, still counted.
- **Lead or members shelved.** Shelved conditions are in no count today and
  stay out.
- **Alarm in two incidents.** Cannot happen: device incidents take `l5`-tied
  alarms and room incidents take only untied ones.
- **Alerts and alarms.** The split applies to both classes. `N alarms` is the
  independent alarms, so it can never exceed the number above it.
- **Sums.** independent + under a cause = open, per category, per room, per
  site, and the categories still partition the total. Tested, not assumed.

Time

- **The first minute.** A consequence folded at raise time is under a cause
  at once. A visible member, a peer or a new lead waits for the next sweep
  (60 s), so the independent count can read high for up to a minute as an
  event starts. `mark()` copies the root's `incident_id` to shorten this.
  Stated in the tooltip of nothing; it is a minute.
- **The lead changes** (root alarm, then a common alarm once three devices
  are hit). Count stays 1. One statement sets the new lead and unsets the old.
- **Root clears before its consequences.** Members stay tied until they
  clear (existing rule), the incident stays open, the lead stays the common
  alarm.
- **Incident resolves with a root still open** (all heat gone, chiller alarm
  still up). The root loses its `incident_id` and is independent again. The
  count rises at the end of the event. Honest: it is an open fault with no
  consequence left.
- **Re-raise.** An alarm row that goes back to open must not carry a resolved
  incident's id. Every refresh clears `incident_id` on open alarms that are
  not in a current membership, whatever put it there.
- **Cleared rows keep `incident_id`.** Harmless to every live count
  (`state <> 'CLEARED'`), and it records which incident a condition was in.
- **Two workers.** Stamping happens inside `refresh_incidents`, already under
  the cooling-correlation advisory lock.
- **An event longer than an hour.** A consequence used to be tied only to a
  root that began at most `LAG_S` (1 h) before it. An hour into the
  all-chillers run every new hot CPU fell outside that and read as
  independent, and the room rule was minutes from opening "devices hot, no
  cooling alarm". The hour now runs from the root's latest open consequence,
  so a cause still producing heat keeps explaining it, and a cause the room
  has been holding against for an hour still explains nothing new.
- **A fold beneath an incident member** (a chiller's trap duplicate folded
  under its own polled alarm) is in that incident, not a cause of its own.
- **Stack off overnight.** On wake everything is stale at once; staleness
  alarms are visibility alarms, never tied by this layer, and count as
  independent. Unchanged by this work.

Correctness of the fold

- **A second real fault inside the blast radius.** Covered by type (§4
  guards). The residual risk is a thermal alarm with its own local cause, a
  blocked tile under one rack during a plant outage: indistinguishable by
  type, and tied. Mitigation in a later phase: a member far hotter than its
  row is flagged as an outlier on the incident page. Listed as a known limit.
- **Heat in a room the plant does not serve.** `ancestors()` already bounds
  this by site and room.
- **Humidity alarm that predates the heat.** Stays independent (C3 guard).
- **A plant machine already in alarm before the event.** Stays independent
  (C1 start bound).
- **Sequencer rotation.** Chiller alarms raise and clear as standby machines
  are called; peers come and go. The incident's identity is anchored
  (existing rule) so the lead does not move.

Interface

- **Clicked number = panel number.** The counter passes which side was
  clicked; the panel opens with that segment pressed.
- **Deep links.** `/alarms?room=` drill opens on ALL, as today.
- **Scope.** A site or room cell applies the same split inside its scope.
- **Old API clients.** `by_category`, `by_category_alarms`, `folded` keep
  their meaning. New fields are additive.
- **Width.** `+880 under a cause` must fit the counter at the compact zoom
  (0.85) on a 1366px laptop; if it does not, it shortens to `+880 caused`.
  Checked in the browser, not guessed.
- **Wall display, greyscale.** The split never rests on colour: a number and
  words on the strip, outline against fill in the cells.
- **Notifications and ticketing.** The rules are untouched: they follow
  `is_symptom` and the common alarm, as now. C3 folds humidity alarms that
  used to stand alone (alerts only), so those stop notifying where symptoms
  are excluded.

## 7. What this does not do

- It does not hide anything. Every condition is still listed and still
  counted; the counters gain a second number.
- It does not change the rules for what notifies or tickets. One population
  does move under them: a humidity alarm that follows the heat (C3) is now
  folded when it is an alert, and a folded condition is skipped by any email
  or ticket rule with `exclude_symptoms` on (the default). A humidity alarm
  is never folded by this rule and notifies as before.
- It does not tie power or network consequences to incidents. Those folds
  keep working through `is_symptom`.
- It does not solve the local-cause thermal alarm (§6).

## 8. Against ISA-18.2 / IEC 62682

Checked against docs/36, which records the editions used and what the
platform already claims. Clause numbers are docs/36's; this plan was not
re-read against the standard's text and makes no new compliance claim.

| Clause | What it asks | This plan |
|---|---|---|
| 10.4 designed suppression | Automatic, by plant state, reversible, never silent; suppress only what asks for the same response as its cause | C3 is new designed suppression in the existing pattern: heat in the same room from the same root, ends when the alarm clears, stays listed and counted. It folds humidity ALERTS only. A humidity ALARM is tied to the incident (counted under the cause) and stays annunciated and notified, because it can ask for a different action: condensation when chilled water returns onto warm, wet air, or static at the dry end. C1 and C2 suppress nothing: they add visible alarms to an incident. |
| 10.4 / EEMUA flood | Expected consequences under one common alarm | Unchanged. The lead of a cascade is that common alarm. |
| Suppressed alarms stay accessible | A suppressed alarm can always be listed | UNDER A CAUSE lists every one; ALL is unchanged. |
| 16 monitoring and assessment | Rates and floods measured over everything annunciated | Not affected, and still not built (docs/36 gap 3). The independent count is an operator's working number, not a performance metric: any KPI must go on counting every annunciated alarm, which is why the total stays on the counter and the trend still counts everything. |
| 5 philosophy, MOC | Suppression logic is rationalised, documented and change-controlled | Partial, as docs/36 already says. This document is the record for C1-C3; there is no change-control step beyond review and tests. |
| 6.2.3 priority | Priority from consequence and time to respond | Not affected. Still not compliant (docs/36 gap 2). |

One real tension. docs/36 and `repositories/sites.py` chose to print every
open condition on the counters, citing the standard's view of alarm load.
This plan makes the independent count the large figure and the load the
small one. The standard does not prescribe which is larger on a display; it
does require that the load is not hidden, and it is not.

## 9. Scale

- Counts: two more `FILTER` columns per category on a query that already
  scans open alarms once.
- Stamping: one `UPDATE … WHERE id = ANY(:ids) AND incident_id IS DISTINCT
  FROM :inc` per incident per sweep; it writes only rows that changed.
- Partial index on `alarm (incident_id) WHERE incident_id IS NOT NULL`.
- C1–C3 add no query per alarm: they work on the lists the sweep already
  holds.

## 10. Order of work

One deploy per phase (the run host is tight on memory).

1. **Correlator.** Migration (two columns, index). Lead and membership
   stamping, C1, C2, C3. Unit tests for every guard in §4 and every counting
   case in §6. Deploy API and both workers; rerun the all-chillers fault and
   read independent = 2.
2. **Counts and the strip.** `under_cause` beside `folded` in
   `/sites/overview` and the drill; `standing=independent|under_cause`. Strip
   counters, site and room cells, panel strip. Browser check at both themes
   and the compact zoom, during the fault and at rest.
3. **Grouped by cause** (§5.4).
4. **New during an incident** (§5.5).

Left for later, named so it is not forgotten: the same split on the room and
site drawers and the world map, and the outlier flag.
