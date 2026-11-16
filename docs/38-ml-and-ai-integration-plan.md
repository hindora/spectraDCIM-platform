# 38 — ML and AI on alarms and incidents: reviewed and revised plan

Status: **plan for review, second revision.** Nothing here is built. This
document reviews the proposal "ML and AI Integration Plan for DCIM Alarm &
Incident Management" (2026-11-13) against the platform as built (doc 37,
platform `2bcc8dd`) and the anomaly design that already exists (docs 28–33,
35), then replaces its roadmap.

**Design target: 100,000 to 200,000 devices across many sites, on capable
servers.** The 716-device simulator estate and the development host are where
the code is exercised, not what it is sized for. The first revision of this
document, and parts of docs 28, 30 and 33, reasoned from the development
host. §3 lists what that changes.

Reading order: §1 verdict. §2 how real operators do this. §3 scale. §4–§10
the work, in build order. §11 every UI change. §13 what is not built. §14
decisions that are yours. §15 ISA-18.2 / IEC 62682.

---

## 1. Does the proposal fit?

**Its principles fit exactly. Its roadmap does not: most of it re-proposes
things the platform already has or has already specified, it says nothing
about scale, and it is silent on the things actually in the way.**

The principles (one alarm system, one incident system, findings are not
alarms, the LLM explains and never acts) are the ones doc 28 set and the code
follows.

### 1.1 Item by item

| Proposal | Reality in the platform | Verdict |
|---|---|---|
| §5.1 robust z / MAD, EWMA, seasonal baselines, regression | **Built** as L0 (Hampel, flatline), L2 (state-gated rules), L3 (hour-of-day profiles, OLS residuals, EWMA + CUSUM) | Done. What is missing is the capacity to run them on millions of series (§5). |
| §5.1 Isolation Forest | Weak fit on evidence, not on cost: tree methods find point extremes, which thresholds and L0 already catch; the faults worth finding are slow drifts. | Not adopted. The multivariate method that suits a large fleet is cohort comparison (§8 D2). |
| §5.4 finding output contract | **Exists** and is richer (`anomaly_finding`, migration 0111: detector and version, layer, lane, kind, score, expected, observed, evidence, baseline, incident, alarm, feedback). | Done. |
| §2, §10 finding-to-alarm promotion policy | **Exists**: `lane`, MINOR cap, daily budgets. | Done, but the budgets are estate-wide constants and must become per-site (§4). |
| Phase 1 findings on incidents, feedback | **Built.** | Done. |
| §7.1, Phase 4 Incident Context API | **Specified, partly built**: the evidence bundle (doc 29 §7.4, doc 30 §5.3). `analytics/evidence.py` builds per-finding evidence with cited IDs. | Build as specified, with aggregation for very large incidents (§9). |
| §7, Phase 5 LLM analysis | **Fully specified, not built**: doc 30 §7, doc 31 §6.7, doc 33 Phase 5; config exists (`core/config.py:162-182`). | Build, amended for volume (§9). |
| §9 new table `incident_analysis` | **Conflicts** with `anomaly_incident.explanation`, `explained_at`, `explanation_feedback` and the `audit_log` trail. | Drop. |
| §6 ML-assisted root-cause ranking | No labels exist today. At fleet scale they will. | Deterministic scoring now, with features logged so a learned ranker can follow (§7). |
| §5.2 predictive maintenance, supervised later | Trend-to-limit is realistic now. Supervised prediction is realistic **for high-population components** (fans, power supplies, drives, battery strings) once failures are recorded. | Two steps: forecast detectors (§8 D1), fleet-learned models behind a label gate (§10). |
| §5.3 capacity forecasting | **Built** (`/analytics/forecast`, `ForecastView`). | Done. Needs the same scale check as everything else. |
| §8 Acknowledge / Assign / Notes / Resolve on the incident | **Do not exist**; "Resolve" contradicts a derived lifecycle. | Build acknowledge, owner, notes, review (§6). No manual resolve. |
| §7.2 SOP and manual retrieval | No document store exists. Operators at this scale do have SOP / MOP / EOP libraries. | Build it: response record per rule first, then a searchable document store (§9.4). |
| §12 LightGBM / XGBoost | Justified only for the fleet-learned models of §10. | Deferred behind the label gate. |
| §12 separate ML service, FastAPI | A separate **worker process** is needed at this scale (§5). An HTTP service is not: nothing calls it synchronously. | Worker yes, service no. |
| §12 MLflow | A model table with artefact, metrics and training window is enough until several teams train models. | Not adopted. |
| §12 vector retrieval | Postgres full-text search first; `pgvector` in the same database if measured recall is poor. | No separate vector store. |
| Phase 0 validate and stabilize | Right instinct, no content. | Replaced by the named fixes of §4. |

### 1.2 What the proposal misses

1. **Scale.** It never states a device count, so every "extend the existing
   sweep" line hides the largest piece of work in the plan (§3, §5).
2. **Incidents only exist for the cooling chain.** A UPS failure or a
   core-switch loss raises roots and symptoms but no incident. Power is the
   leading cause of impactful outages (Uptime, cited in doc 28).
3. **Ground truth.** The simulator's fault ledger is the only labelled data
   today; operator reviews and asset replacement records are what production
   will add. Neither is mentioned.
4. **Lifecycle defects that would poison the model's input**: no incident
   hold-down, L3 findings that may never resolve, detector state lost on
   restart.
5. **Multi-site operation**: site-scoped access, per-site egress policy,
   per-console alarm rates.
6. **Egress and prompt injection.** Device names, alarm text and ticket
   comments enter the prompt.
7. **An out-of-date UI target.** Doc 31 puts the AI panel in an
   `AnomalyDetail` pane that was never built; `/incidents/:id` exists instead.
8. **Only the incident page is covered.** Forecasts, cause scoring, operator
   review, fleet views and measurement each need a surface (§11).

---

## 2. How this works in real datacenters

| Capability | Status in production | Data source | Notes |
|---|---|---|---|
| Fixed thresholds and device fault bits | Universal | Unit controllers, BMS, UPS / PDU firmware over BACnet, Modbus, SNMP, Redfish | L1 here. |
| State-gated rule libraries (ASHRAE G36 / APAR style) | Common in BMS analytics | BMS points | L2 here. |
| Expected-behaviour drift alerts, triaged by people | Emerging, vendor-specific (EkkoSense, Vertiv Next Predict, JCI OpenBlue; vendor claims) | Same telemetry | L3 here. |
| **Cohort comparison across identical units** | Common at fleet operators: a server, PDU or CRAH is judged against its same-model peers | Redfish, SNMP | The strongest detector a large fleet has; needs population, which this target provides. |
| Capacity trend and runway | Common in DCIM (Schneider EcoStruxure IT, Sunbird, Nlyte) | PDU / RPP / UPS metering | Built. |
| UPS battery end-of-life prediction | Common | Battery monitoring system or UPS card: per-string or per-jar voltage, internal resistance, temperature; SNMP or Modbus | Trend-to-limit. |
| Filter loading, heat-exchanger fouling, approach drift | Common as BMS trend alerts | Differential-pressure and temperature points, BACnet | Trend-to-limit. |
| Vibration-based bearing prediction | Chillers and large pumps where sensors are fitted | Onboard controller or add-on sensors | |
| **Supervised component-failure prediction** | Established at hyperscale for high-population parts: drives from SMART attributes, memory from corrected-error rates, fans and power supplies from BMC telemetry. Rare for plant equipment, where each site has a handful of units and failures are years apart; OEMs do it with fleet-wide data. | Redfish, IPMI SEL, SMART | Realistic here only for the high-population classes, and only with recorded failures. |
| LLM incident summaries and copilots | Emerging. Published patterns (Microsoft RCACopilot, Meta) put deterministic evidence collection first, the model second. | The incident record | I have no independent accuracy figure for any datacenter product. |
| ML or LLM clearing, suppressing or commanding | Not accepted practice | — | Excluded. |

---

## 3. What 100k–200k devices changes

Figures marked *extrapolated* are scaled linearly from the 716-device estate
and are not measurements. Proving them is a deliverable (§5 S6).

| Area | Today | At target | Consequence |
|---|---|---|---|
| Series scored per sweep | about 12,000, in roughly 1 s, pure Python, one worker (measured 2026-10-29) | *extrapolated* 3 to 4 million; several minutes single-threaded | Cannot stay a step inside the ingest worker. Dedicated analytics workers, sharded, vectorised (§5). |
| Sweep input | Per-device reads over an 1800 s backfill window | Millions of index probes per minute | Feed rolling windows from the telemetry stream; the database is for checkpoints and history, not the hot path. |
| Locks | One advisory lock for the whole estate, for the sweep and again for the correlator | One site's storm delays every site | Lock per shard (site, split further for very large sites). |
| Budgets and caps | 10 findings per detector per day, 30 process findings per day, 60 explains per hour, all estate-wide | A 200-site estate would hit them before breakfast | Per site, scaled by device count. |
| Incident size | 709 alarms was the largest seen | *extrapolated* tens of thousands when a large site loses plant or power | `GET /incidents/{id}` returns every alarm today. Members, timeline and bundle must be paged and aggregated server-side. |
| Baselines | Thousands of rows, one nightly fit | Millions of rows | Sharded parallel fit; partition `anomaly_baseline`; cohort baselines replace many per-device ones. |
| Population | 6 chillers, 28 CRAHs, 310 servers | Thousands of identical units | Cohort detection and fleet-learned models become possible. This is the upside of scale. |
| History | Part-time (the development stack runs a few hours a day) | Continuous, with weekly and annual seasons | Fit must tolerate gaps (real sites have them too) but day-of-week and outdoor-condition terms become usable. |
| Incident volume | A handful a week | Many per day across sites | Operator review, similarity search and explain throughput all have to work as queues, not as one-off clicks. |
| Tenancy | One estate, one operator group | Sites and regions with their own staff and their own data rules | Site-scoped access and per-site explainer policy. |
| Dependencies | No numpy, by a small-host rule | Vectorised arithmetic is the cheapest way to score millions of series | numpy is adopted for the analytics worker. |

Two things do **not** change with scale: the LLM stays out of detection, and
simple statistical detectors stay the default. Both rest on benchmark
evidence (doc 28), not on hardware.

**Out of scope, but flagged.** This plan covers the analytics and incident
path. The ingest and alarm path has its own single points (one `dcim:dwell`
hash, a two-worker assumption, no partitioning or retention on `alarm`,
`count(*) OVER ()` paging). I have not audited them for this target. That
audit should exist before any scale claim is made for the product.

---

## 4. Phase A — Fix the lifecycle the AI will read

| # | Fix | Where | Why |
|---|---|---|---|
| A1 | Incident hold-down: keep an incident open `hold_down_s` (900) after its root key disappears; read `window_s` and `hold_down_s` from the `L5` row | `analytics/correlator.py` | One event currently becomes several incidents. |
| A2 | L3 findings resolve: load layer 3 in `open_findings` | `repositories/anomalies.py:424` | Inferred from code; reproduce in a test first. |
| A3 | Checkpoint dwell and EWMA / CUSUM state to `anomaly_state`, restore at start | `analytics/sweep.py` | Any restart or shard hand-over resets every accumulator. |
| A4 | Honour `cadence_s` per detector | `analytics/sweep.py` | Hourly and nightly detectors must not ride a 60 s sweep. |
| A5 | Cap `cascade_incident` at the derived-severity cap unless `major_enabled` | `analytics/correlator.py:242` | The common alarm can out-rank its members. |
| A6 | Label a severity drop `deescalated` | `repositories/alarms.py:389` | False escalation emails and ticket priority bumps. |
| A7 | Budgets and caps per site, scaled per 1,000 devices; estate totals become reports, not limits | `analytics/budget.py`, config | §3. |
| A8 | Paged incident members: `GET /anomalies/incidents/{id}/alarms` (role, tier, severity, room, text filters; server paging); `GET /incidents/{id}` returns counts and the first page only | `analytics/correlator.py`, `api/v1/anomalies.py` | §3. |
| A9 | `DCIM_ANOMALY_*` in `deploy/.env.example` and `scripts/dev.sh` | deploy | Invisible to a fresh install. |

**Exit:** a test per fix; one stopped-CRAH campaign yields exactly one
incident from first alarm to 15 minutes after the last clear; a restart
mid-drift does not reset an open finding; an incident seeded with 50,000
member alarms opens in under a second.

---

## 5. Phase S — Analytics at scale

The work the proposal does not name, and the precondition for every detector
added after it.

| # | Item | Design |
|---|---|---|
| S1 | **Analytics worker** | New process `python -m app.analytics.worker`, any number of replicas. Takes the sweep, baseline fit, forecast batch, correlator refresh and explain dispatch out of the ingest worker. The ingest worker keeps only the alarm path. |
| S2 | **Shards** | Shard = site; a site above a set series count splits by room group. A replica holds a shard through an advisory lock keyed on the shard and releases it on shutdown; others pick it up. A storm in one site cannot delay another. |
| S3 | **Stream-fed windows** | A second consumer group (`dcim-analytics`) on `telemetry.v1` keeps the rolling windows in the worker. The database is read only to restore after a restart (A3) and for nightly fits from the continuous aggregates. |
| S4 | **Vectorised scoring** | Per detector and shard, series are columns in numpy arrays: one pass for residuals, EWMA, CUSUM and dwell. Detector logic and parameters do not change; only the loop does. |
| S5 | **Correlator per shard** | `refresh_incidents` and the cooling sweep run per site under the shard lock. The cooling graph is already built per site. |
| S6 | **Load benchmark** | A generator that publishes a synthetic 200,000-device telemetry stream with realistic device mix and cadence into Redis, plus an alarm storm scenario. It reports sweep duration per shard, stream lag, memory, and incident refresh time. The simulator cannot produce this estate; the benchmark stands in for it. |

**Exit:** on the benchmark at 200,000 devices, every shard completes its 60 s
sweep inside the interval with headroom; analytics lag does not affect ingest
lag; killing a replica moves its shards without losing accumulator state.
The existing campaign scores do not move (same detectors, same results).

---

## 6. Phase B — The incident becomes an operator record

### B1. Operator fields (one migration on `anomaly_incident`)

`acknowledged_at/by`, `owner`, `notes jsonb[]`, and a **review** written after
the system resolves the incident: `cause_category` (equipment failure, control
fault, power loss, human action, sensor or data fault, test or planned work,
unknown), `root_verdict` (`confirmed` / `wrong` / `unknown`) with
`actual_root_device_id` when wrong, `resolution_note`, `reviewed_at/by`.

- The lifecycle stays derived: the system opens and resolves; the operator
  acknowledges, owns, annotates and reviews. No manual resolve.
- `POST /anomalies/incidents/{id}/acknowledge | assign | note | review`
  (operator, scoped to the incident's site), audited, each publishing
  `anomaly.incident.updated`.
- Acknowledging an incident does **not** acknowledge its alarms. An explicit
  second action may acknowledge the *folded symptom* alarms under it; the root
  alarm and any alarm kept visible are acknowledged one at a time (§15).
- Reviews are the label store. Expect them to be skipped unless the list page
  makes unreviewed incidents visible (§11).

### B2. Incidents for power and network roots

Build incidents from the dependency correlator's root / symptom groups
(`root_cause_alarm_id`) when a power or reachability root explains at least
three devices. Same table and page; tier `power` exists, add `network`. A
power root that also starves cooling merges into one incident with power on
top. At this target a feeder or UPS loss is the largest incident the platform
will ever show, so this is where A8's paging is exercised.

### B3. Similar incidents

Indexed query: same root device; else same root device model and root alarm
type; else same tier and reach pattern, preferring the same site. Returns the
recorded cause and note. Add full-text search over review notes. With
thousands of reviewed incidents this is the most useful panel on the page,
and it needs no model.

### B4. Measured impact

`impact_kw` (IT load on the racks reached) and redundancy left (units of the
root's class still running in the same room or loop, against design N).

**Exit:** every campaign incident can be acknowledged, owned and reviewed; a
UPS or feeder campaign produces one power incident.

---

## 7. Phase C — Cause scoring

Deterministic, versioned, explainable. For each candidate (the chosen root,
`other_root_alarms`, peers) the correlator stores in `evidence.candidates[]`:

| Factor | Supports when | Conflicts when |
|---|---|---|
| Position | Candidate is upstream of the member in the cooling or power graph | Members exist that it cannot reach |
| Coverage | It is upstream of a large share of members | It explains a minority |
| Timing | Its alarm leads the first symptom within the window | Symptoms precede it by more than the allowed lead |
| Own telemetry | Its measured points moved the way the alarm says | Its readings are normal while its alarm is raised |
| Expected consequences | The next tier shows the physical effect | The next tier is unaffected |
| Data quality | — | An open L0 finding masks its key series |
| History | Earlier reviewed incidents on this device or model were `confirmed` | Earlier ones were marked `wrong` |

Each candidate gets a score and two lists of evidence IDs. **The correlator's
root does not change.** If the top-scored candidate differs, the incident
carries `disputed: true`. Weights are constants under a version number.

Cost is bounded per incident: factors are computed over member counts by tier
and room, not per member alarm.

**Prepare for a learned ranker.** Store the factor values with each incident.
Once several hundred incidents carry a `root_verdict`, a simple model over
those same factors can be fitted and compared against the fixed weights on
held-out incidents. It replaces the weights only if it wins, and it still
only ranks: it never moves the root.

**Exit:** top-1 candidate equals the injected device in at least 90 % of
stored cooling campaigns; `disputed` appears on the deliberately ambiguous
runs and not on single-root runs.

---

## 8. Phase D — Detection that is missing

### D1. Forecast detectors (trend to limit)

Robust slope (Theil–Sen) over `telemetry_1h`, projected to the existing alarm
threshold. A finding opens when the projected crossing is inside the horizon
and the trend has held for a minimum span. `detection = forecast` already
exists in the taxonomy. Advisory lane. Runs as a **nightly batch per shard**,
not in the 60 s sweep, and writes the projection so list views never compute
it.

| Detector | Signal | Real-world source | Projects to | Simulator support |
|---|---|---|---|---|
| FC-1 CRAH filter loading | `filter_diff_pressure` | CRAH controller, BACnet | dirty-filter alarm | degradation fault exists |
| FC-2 CDU filter / strainer | `filter_diff_pressure` | CDU controller, Redfish or Modbus | filter alarm | exists; strainer plateau owed |
| FC-3 Heat-exchanger fouling | chiller and CDU `approach_temp` at comparable load | Chiller panel, BACnet | approach limit | exists |
| FC-4 UPS battery | `battery_health_pct`, `battery_temperature`; per-string resistance where a battery monitor exists | UPS card or battery monitor, SNMP / Modbus | replace threshold | **verify** the simulator ages batteries |
| FC-5 Generator fuel | `fuel_level_pct` | Generator controller, Modbus | low-fuel alarm | GN-1 covers leaks |
| FC-6 Circuit loading | PDU / RPP `load_pct` | Metered PDU, branch-circuit monitor | 80 % continuous-load limit | organic growth only |
| FC-7 Vibration | pump and tower `vibration` | Onboard or add-on sensor | vendor alert level | **verify** a slow-wear fault exists |

Each states days to limit as a range, and refuses when history is short or
the fit is poor.

### D2. Cohort detectors (promoted from doc 33 Phase 4)

At this target the cohort is the best baseline available: a unit against the
robust median and spread of same-model units in the same operating state.

- Servers by model and firmware: fan speed, CPU temperature and power at
  comparable inlet and utilisation.
- PDUs, CRAHs, CDUs, pumps by model: the doc 33 detectors CR-5, RM-4, SV-3.
- A cohort baseline is one row per model and state bucket, which also removes
  most per-device baseline rows.
- Minimum cohort size enforced; small sites fall back to per-device baselines.
- `kind` discrimination (sensor vs process) as specified in doc 33 task 4.3.

Zone naming (the influence matrix, doc 33 task 4.2) stays separate and still
needs spatial-air history per room.

### D3. Seasonal terms

With continuous history, L3 profiles gain day-of-week and, for plant, outdoor
wet-bulb terms. Fits remain gap-tolerant.

### D4. Provenance

`detector_version` and `baseline_id` exist. Add fit window and sample count
to forecast and cohort evidence.

**Exit:** each FC detector opens on its slow-fault campaign with positive lead
time before the hard alarm and is silent through a clean soak; cohort
detectors find an injected single-unit degradation that stays inside its
threshold; all of it inside the S6 benchmark budget.

---

## 9. Phase E — Evidence bundle and explainer

Build doc 33 Phase 5 and doc 30 §7 (all six guardrails), amended as follows.

### 9.1 The bundle

Every item has an ID the model must cite: root and member alarms (`A`), signal
summaries as min / max / slope / last (`S`), findings (`F`), topology edges
(`T`), scored candidates (`C`), changes in the window (`X`: rule edits,
maintenance windows, plant overrides), similar reviewed incidents (`H`),
response records and document passages (`R`), impact and redundancy (`I`).

**Aggregation is mandatory.** A 30,000-alarm incident enters the bundle as
counts by tier, room, device model and alarm type, with a fixed number of
exemplars per group (earliest, worst, and one per room). The bundle has a
hard token ceiling regardless of incident size. It is hashed, and it is what
`GET /incidents/{id}` shows, so the operator reads exactly what was sent.

### 9.2 Two outputs

| Kind | When | Content |
|---|---|---|
| **Analysis** | While open, on request or by policy | summary, up to 5 hypotheses with confidence and supporting / contradicting IDs, checks, unknowns |
| **Review draft** | After resolution, on request | timeline, cause, impact, what cleared it, for the operator to edit into the B1 review |

Stored in `anomaly_incident.explanation` and a new `review_draft`; every run
in `audit_log`.

### 9.3 Execution: a queue, not a request

Doc 30 runs the model call inside the API request. At this target that ties
up API workers and gives no control over concurrency.

- `POST /incidents/{id}/explain` enqueues a job and returns `202`; the result
  arrives as `anomaly.incident.updated (explained)` on the websocket.
- An explain dispatcher in the analytics worker runs jobs with a set
  concurrency (`FOR UPDATE SKIP LOCKED`, the pattern the ticket dispatcher
  uses), one per incident, deduplicated on `(incident, bundle hash, model)`.
- Rate limits per site and per user, not one estate-wide number.
- **Policy-driven automatic analysis** becomes reasonable with a queue: per
  site, an admin may enable it for power and plant tier incidents once the
  incident has been open five minutes and has stopped growing. Off by
  default. Priority: operator requests ahead of automatic ones.

### 9.4 Operating knowledge

1. **Response record** on `alarm_rule`: probable cause, consequence of not
   acting, operator action, time to respond. Shown in the alarm modal for
   every operator; enters the bundle. Shared with doc 36 gap 2 (§15).
2. **Document store** for SOPs, MOPs, EOPs and vendor manuals: upload, chunk,
   Postgres full-text index, scoped by site and by equipment class and model.
   It serves the `runbook_search` tool doc 30 §7.4 already specifies, and a
   plain "Procedures" lookup on the alarm and incident pages that works with
   the explainer off. Add `pgvector` embeddings in the same database only if
   measured recall on real documents is poor; embedding then needs a local
   model or the same egress approval as the explainer.

### 9.5 Egress and model hosting

- `none` (default), `local`, `cloud`; model and key from configuration, chosen
  and priced at build time, never hardcoded.
- **Per-site policy.** A site may forbid `cloud` while others allow it.
- `local` is a first-class mode at this target: an OpenAI-compatible endpoint
  (vLLM, llama.cpp, Ollama) on a GPU server the operator runs. Regulated and
  colocation operators will require it. Its accuracy must be measured on the
  replay set before it is offered; a smaller local model may fail the
  validator more often.
- `REDACT`: device, room and site names replaced by stable pseudonyms before
  a cloud call and mapped back after; the validator runs on the pseudonyms.

### 9.6 Where AI text may go

The incident page. Not the home page, not emails. Ticket bodies are drafted
from the bundle by template; appending the labelled analysis is an admin
opt-in per integration.

**Exit:** doc 33 Phase 5 criteria (works with `none`; validator rejection
under 10 % on replay, every rejection falls back; zero write paths; cloud
egress is the bundle only), plus: the queue holds its concurrency limit under
a burst of 500 requests; a 50,000-alarm incident produces a bundle under the
token ceiling.

---

## 10. Phase G — Fleet-learned failure models (behind a label gate)

Only for component classes with thousands of units and recorded failures:
server fans, power supplies, drives (where the BMC exposes drive health),
PDU inlets and outlets, battery strings.

- **Labels:** hardware-fault alarms (Redfish and trap events for a failed or
  predicted-failing part), asset replacement records, and incident reviews.
  Label capture is free once Phase B and the asset lifecycle are in use; it
  should start accumulating now.
- **Features:** daily roll-ups per component over a trailing window (level,
  slope, variance, cohort deviation from D2, error counts), from
  `telemetry_1d`.
- **Model:** gradient-boosted trees, trained on a schedule in the analytics
  worker, stored in a model table with training window, feature list,
  hold-out precision and recall, and version. This is where LightGBM or
  XGBoost earns its place.
- **Gate:** a class gets a model only above a minimum count of recorded
  failures, and the model emits findings only if hold-out precision at its
  operating point clears a set bar. Below either, the class stays on D1 and
  D2. The thresholds are set when the first real label counts are known.
- **Output:** a forecast-lane finding ("elevated failure risk, top
  contributing signals"), never an alarm.

**Honest limit.** The simulator has no component wear-out model, so these
models cannot be validated on it. Validation needs real fleet history, or a
hazard model added to the simulator (a decision, §14). Until then this phase
is design only.

---

## 11. UI: every surface that changes

Standing rules apply: `Notice` for in-page messages, `Pagination` + `usePaged`
for tables, chart forms and tokens from the Assets page, no KPI band under a
title, tiles only for numbers read on every visit, generated text as plain
text.

**Scale rules, new:** every list is server-paged and server-filtered; every
count comes from the server; any view that can hold more than a few hundred
rows shows groups first (site, room, model, alarm type) and rows on drill-in;
every incident, finding and forecast view is scoped to the sites the user may
see.

### 11.1 `/incidents/:id`

```text
Home › Incidents › <root device>
Title · Open/Resolved · Acknowledged by · Owner            [Acknowledge] [Assign] [Add note] [tools]
Band:  Duration · Alarms · Devices · Rooms · IT load reached · Redundancy left
Notice (warn), only when disputed: "Another candidate scores higher than the chosen root."

Cause        root, why this root, peers
             Candidates: score bar, Supports chips, Conflicts chips                   (C)
             Seen before: N similar incidents with their recorded cause                (B)
             Procedures: response record, matching documents                           (E)
Reach        root → sites / halls / rooms, worst first, counts not rows                (A8)
Evidence     root reading, intake chart (first affected, sampled), cooling trace

▸ AI-generated explanation   candidates to check, not a diagnosis   [AI]               (E)
    collapsed by default; absent when the site's explainer is none
    Summary · Hypotheses (confidence, Supports / Contradicts chips) · Checks · Unknowns
    states: not generated · queued · running · rate-limited · withheld · stale
    Was this useful?  Yes / No

Timeline rail (sticky)   waves built by the server; operator rows; day separators
Tabs:  Alarms (server-paged, grouped by room and type) · Findings · Record · Review
```

- AI section **below** Cause, Reach and Evidence, never above measured facts.
- Evidence chips scroll to the cited alarm, finding, chart or procedure.
- **Record tab:** "What was sent" (the exact bundle, copyable) and the explain
  run history from the audit log.
- **Review tab** (after resolution): cause category, root verdict with device
  picker, note, **Draft from the record**, Print / Copy as Markdown.
- Live updates over the `anomalies` topic (fixes doc 37 §14 #23).
- No "Resolve" button.

### 11.2 Other surfaces

| Surface | Change | Phase |
|---|---|---|
| `/incidents` list | Columns Owner, Reviewed; filters Site, Region, Tier (now with power, network), Unacknowledged, Unreviewed, Cause category; saved view "Mine"; band unchanged | B |
| Home `IncidentRail` | Scoped to the user's sites; acknowledged mark, owner initials, disputed mark; capped length with "All". No AI text. | B, C |
| Home `AlarmPanel` | "Found by" facet gains `forecast` | D |
| `AlarmDetailModal` | Response record under the message; Procedures link; `IncidentTree` shows acknowledged / owner; `AnomalyEvidence` links to the incident's AI section | B, E |
| `/devices/:id` | Forecast findings as "reaches its limit in about N days (range)"; fitted trend as a dashed line to the limit; cohort position ("warmer than 97 % of its model at this load") with a small distribution strip | D |
| `/racks/:id` | `RackFindings` includes forecast and cohort findings | D |
| `/analytics?view=anomaly` | Becomes the **maintenance outlook**: groups first (site → equipment class → model: "412 CRAH filters reach their limit within 30 days"), drill to units; sort by days to limit; export for work-order batching | D |
| `/floorplan` panels | Power and network incidents in `IncidentTree` | B |
| `/settings/anomaly-detectors` | FC and cohort rows; per-site budgets; **Scorecard** tab per detector and per site (confirmed vs dismissed, last campaign recall / precision / delay); **Models** tab for Phase G (class, label count, hold-out figures, version, enabled) | D, F, G |
| `/settings/alarm-rules` `RuleSheet` | Response record fields | E |
| `/settings/procedures` (new) | Document upload, scope by site and equipment, search test box | E |
| `/settings/ai` (new) | Per-site explainer mode, redaction, automatic-analysis policy, rate limits; read-only view of what a bundle contains | E |
| `/settings/notifications` | State that emails never carry generated text | — |
| `/platform` | Analytics worker health: shards, owner replica, sweep duration, stream lag; explain queue depth, failures, withheld rate | S, E |

### 11.3 What the UI must not do

- Show a confidence figure without "model's confidence".
- Show partial or unvalidated model text.
- Offer free chat.
- Present a forecast or a failure risk as a date or a certainty.
- Load an unbounded list.

---

## 12. Build order

| Phase | Content | Depends on | Rough size | Notes |
|---|---|---|---|---|
| A | Lifecycle and paging fixes A1–A9 | — | 5–6 days | |
| S | Analytics worker, shards, stream windows, vectorised scoring, benchmark | A3, A4 | 15–20 days | The largest item. Everything after it is sized against its benchmark. |
| B1, B3, B4 | Operator record, similar incidents, impact | A | 6–7 days | Starts the label store. |
| R | Doc 36 gaps 2 and 3: priority matrix with response record; alarm KPI panel per site | — | 6 days | Before E (§15). |
| C | Cause scoring, page | B1 | 5–6 days | |
| B2 | Power and network incidents | A, S5 | 7–9 days | |
| D1, D2 | Forecast and cohort detectors, maintenance outlook | S | 12–15 days | Simulator work if FC-4 / FC-7 lack slow faults. |
| E | Bundle, explain queue, page section, response record, document store, settings | B, C, R | 14–18 days | Ships with `none`. |
| F | Scorecards, replay tooling | E | 4 days plus campaigns | |
| G | Fleet-learned models | B, D2, real labels | not sized | Design only until labels exist. |

Sizes are single-developer estimates and exclude campaign time. S can run in
parallel with B and R; nothing in D, E or G should be accepted before S's
benchmark passes.

---

## 13. Deliberately not built

| Item | Reason |
|---|---|
| Isolation Forest, deep sequence models, time-series foundation models | No benchmark advantage on slow drift (doc 28); cohort and residual methods cover the same ground and can be explained |
| A synchronous ML HTTP service | Nothing needs a synchronous answer; workers on streams and queues are simpler to scale |
| MLflow or an external model registry | One model table is enough for one team |
| A separate vector database | Full-text search first; `pgvector` in Postgres if needed |
| `incident_analysis` table | Duplicates `anomaly_incident.explanation` and `audit_log` |
| Manual incident resolve | Incident state is derived from alarms |
| LLM in detection, severity, acknowledgement, clearing, suppression or any device command | Proposal §10, doc 30 §7.4; enforced by an import test |
| AI text in emails, on the home page, or by default in tickets | Generated text must not leave the page that shows its evidence |
| Free-form chat over telemetry | Unbounded input, unverifiable output |
| Supervised failure models for plant equipment | Too few units and failures per estate, at any device count |

---

## 14. Decisions for you

1. **Analytics worker (Phase S):** approve a new process type and numpy as a
   dependency. Everything about scale depends on it.
2. **Where the 200,000-device benchmark runs.** It needs a machine near the
   production class; the development host cannot show it.
3. **Power and network incidents (B2):** in or out. I recommend in.
4. **Explainer first release:** `cloud` with redaction, `local` on your GPU
   servers, or ship `none` and decide after replay results.
5. **Automatic analysis by policy:** off by default (recommended), available
   per site.
6. **Simulator hazard model:** add component wear-out and failure to the
   simulator so Phase G and FC-4 / FC-7 can be tested, or wait for real fleet
   data.
7. **Document store:** build in Phase E, or defer and ship response records
   only.
8. **Ingest and alarm path scale audit:** commission it as its own piece of
   work.
9. **Doc 31 §6.7** is superseded by §11.1 once you accept this.

---

## 15. ISA-18.2 / IEC 62682 alignment

Doc 36 is the compliance record: ISA-18.2 / IEC 62682 **partial**, two open
gaps (priority not rationalised; no alarm performance KPIs). Neither standard
covers ML or LLMs; they fix what an alarm is and how an alarm system is
managed. Clause numbers follow doc 36's usage; check them against the
standard's text before quoting them elsewhere.

| Requirement | Effect on this plan | Where |
|---|---|---|
| **An alarm requires a timely operator response.** | Findings, forecasts, failure-risk scores, cause scores and AI text are never alarms. A forecast may raise a derived alarm only through the lane policy, capped at MINOR. | §8, §9, §10 |
| **Rationalisation**: documented cause, consequence, operator action, time to respond; priority from consequence and urgency (doc 36 gap 2). | The response record of §9.4, built with the priority matrix. Generated "checks to perform" never replace the rationalised action; the page shows the response record first. | §9.4, §11 |
| **Suppression is designed, visible and reversible.** | Correlators suppress by design and keep symptoms retrievable. Cause scoring, learned ranking and the explainer never suppress, shelve or fold. | §7 |
| **Highly managed alarms.** | `category = fire` stays outside correlation, forecasting and folding. | existing |
| **Acknowledgement means an operator has seen the alarm.** | No automatic acknowledgement. Bulk acknowledge from an incident covers folded symptoms only. | §6 B1 |
| **Flood handling** (more than 10 alarms in 10 minutes, EEMUA 191). | Common alarm already compliant; A1 and A5 keep it so. At this target the measure is per operator console, so floods are assessed per site. | §4 |
| **Chattering and fleeting alarms are defects.** | A1, A3, A6; forecast findings need a minimum trend span. | §4, §8 |
| **Monitoring and assessment** (doc 36 gap 3). | KPI panel **per site and per console**: alarms per 10 minutes, floods, stale, chattering, priority distribution, plus derived alarms per day by detector and the share raised by `analytics` and `correlation`. A phase that pushes a console above 1 alarm per 10 minutes on average does not ship. | §12 R, `/platform` |
| **Management of change.** | Detector parameters, lanes, budgets, scoring weights, learned models and prompt templates are alarm-system settings: versioned, admin-only, audited, per site where they differ. | §7, §9, §10 |
| **Audit.** | Explain runs, withheld output, votes, reviews and acknowledgements are in `audit_log`. | §6, §9 |
| **HMI.** | Generated text carries an "AI" label that survives greyscale; forecasts and risk scores never use a severity colour. | §11 |

Doc 36 gaps 2 and 3 land **before Phase E**: the explainer cites priorities
and response actions, and the KPI panel is how each phase shows it did not
degrade the alarm system.

Model accuracy, prompt safety and data egress have no clause in either
standard. Those controls come from doc 30 §7.4 and, for AI in operational
technology, the CISA guidance and NIST AI 600-1 cited in doc 28.
