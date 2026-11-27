# 37 — Alarm and incident system: architecture as built

Status: **descriptive.** This document records what runs today (platform
`2bcc8dd`, simulator `5b820a8`, 2026-11-13), read out of the code with file and
line references. It is not a plan. Where the code and an earlier design doc
disagree, the code is stated and the drift is listed in §14. Line numbers are
accurate at the commits above and will drift; the file names will not.

Reading order: §2 for the one-page picture, §4–§7 for alarms, §8–§9 for
anomalies and incidents, §10 for who gets told, §11–§12 for the API and UI.

---

## 1. Scope and vocabulary

Three things carry three different claims, and the system keeps them apart
on purpose:

| Thing | Claim | Table | Lifecycle | Reaches the console as |
|---|---|---|---|---|
| **Alarm** | An abnormal condition on a device (or on the platform itself) that may need a response. Severity CRITICAL/MAJOR is an *alarm*; MINOR/WARNING/INFO is an *alert* (`response_class`). | `alarm` | ACTIVE → ACKNOWLEDGED → CLEARED | Home alarm strip, AlarmPanel, device/rack tabs, websocket, email, tickets |
| **Finding** | An advisory from a detector: data-quality, a state-gated rule, or a learned-baseline residual. Persists with first/last seen and operator feedback. Not an alarm, except in the *alert lane* where one derived alarm is raised per finding. | `anomaly_finding` | open → acknowledged / dismissed / confirmed → resolved | Device/rack findings panels, evidence panel on a derived alarm, detector settings |
| **Incident** | One root cause with its consequences, built from alarms that the cooling correlator has marked. A finding can be attached as evidence; it is never a root. | `anomaly_incident` | open → resolved | Home incident rail, `/incidents`, `/incidents/:id` |

The simulator is the device plane: every alarm in the live estate ultimately
comes from a simulated device answering a poll, sending a trap, or pushing a
Redfish event.

---

## 2. Component view

```mermaid
flowchart LR
  subgraph SIM["Datacenter Network Simulator (WSL, :8001)"]
    DSS["DeviceStateStore<br/>physics + plant staging"]
    RE["RuleEngine → TrapEngine<br/>SNMPv2c traps"]
    AG["Protocol agents<br/>snmpsim · BACnet · Modbus · Redfish · gNMI"]
    FI["Fault injection API<br/>/faults · /bacnet/plant/overrides"]
    DSS --> RE
    DSS --> AG
    FI --> DSS
  end

  subgraph COL["Go collectors ×16 (one per site/plane shard)"]
    POLL["Pollers<br/>SNMP · BACnet · Modbus · Redfish · gNMI"]
    TRAP["Trap receiver :1162<br/>v2c + v3 USM"]
    RFE["Redfish EventService listener<br/>(off by default)"]
    MAP["Mapping bundle<br/>traps.yaml · redfish/events.yaml"]
    TRAP --> MAP
    RFE --> MAP
  end

  subgraph REDIS["Redis 7"]
    S1[("telemetry.v1")]
    S2[("events.v1")]
    S3[("endpointstate.v1")]
    S4[("collectorhb.v1")]
    PS[("pub/sub dcim:ws:*")]
    KV[("dcim:dwell · dcim:ev:* · dcim:alarm-rules:version")]
  end

  subgraph ING["Ingest workers ×2 (python -m app.ingest.worker)"]
    H["Stream handlers"]
    AE["AlarmService + engine<br/>dwell · hysteresis · raise/clear"]
    CORR["Correlators<br/>dependency · link · cooling"]
    SW["Sweeps<br/>staleness · reconcile · late roots · incidents"]
    AN["Anomaly sweep (flag)<br/>L0 · L2 · L3 detectors"]
    OUT["Outboxes<br/>email · tickets"]
    FAN["Fanout → pub/sub"]
    H --> AE --> CORR --> OUT
    SW --> AE
    AN --> AE
    AE --> FAN
  end

  subgraph PG["PostgreSQL 16 + TimescaleDB"]
    T1[("alarm · alarm_rule · alarm_rule_override")]
    T2[("alarm_history (hyper, 2 y) · event (hyper, 30 d)")]
    T3[("anomaly_* : detector · finding · incident · baseline · budget_day")]
    T4[("notification_* · integration_* · jira_link")]
  end

  subgraph API["FastAPI :8000 (/api/v1)"]
    R1["/alarms · /alarm-rules · /devices/{id}/alarm-rules"]
    R2["/anomalies/findings · /anomalies/incidents · /anomalies/detectors"]
    R3["/notifications · /settings/smtp · /integrations"]
    WS["/ws hub<br/>PSUBSCRIBE dcim:ws:*"]
  end

  subgraph UI["React 18 + Vite 5 + TanStack Query 5 (:5173)"]
    HOME["Home: strip · AlarmPanel · IncidentRail"]
    MODAL["AlarmDetailModal (?alarm=)"]
    INC["/incidents · /incidents/:id"]
    DEV["/devices/:id · /racks/:id · connectivity drawer"]
    SET["/settings/alarm-rules · anomaly-detectors · notifications"]
  end

  AG -- poll --> POLL
  RE -- UDP trap --> TRAP
  AG -- Redfish event POST --> RFE
  POLL --> S1
  POLL --> S3
  TRAP --> S2
  RFE --> S2
  COL --> S4
  S1 & S2 & S3 & S4 --> H
  AE <--> KV
  AE --> T1
  AE --> T2
  SW --> T3
  AN --> T3
  OUT --> T4
  FAN --> PS
  PS --> WS
  T1 & T2 & T3 & T4 --> API
  API --> UI
  WS --> UI
  OUT -. SMTP / Jira REST .-> EXT["Mail server · Jira / JSM"]
  EXT -. webhook .-> R3
```

Processes in the dev stack (`scripts/dev.sh`): API, Vite, 2 ingest workers,
16 collectors; Postgres and Redis in Docker Desktop. Two workers are required:
one worker never recovers a restart offset on the consumer group.

---

## 3. Tech stack

| Layer | Technology | Where it is pinned |
|---|---|---|
| Device plane | Datacenter Network Simulator: Python, snmpsim shards (7), bacpypes BACnet, pymodbus, FastAPI Redfish/REST, gNMI | simulator repo |
| Collector | Go, gosnmp (custom trap socket with `IP_PKTINFO`), msgpack, Redis client; signed release bundles; HA via VRRP VIP | `collector/`, `contracts/schema/messages_v1.yaml` (schema v1, package `dcim.telemetry.v1`) |
| Transport | Redis 7 streams with consumer group `dcim-ingest`; pub/sub for browser fan-out | `backend/app/contracts/messages_gen.py:232-246`, `backend/app/core/config.py:93-96` |
| Backend | Python ≥3.11, FastAPI ≥0.115, SQLAlchemy 2 async + asyncpg (raw `text()` SQL, no ORM models for alarm/anomaly tables), Pydantic 2, redis.asyncio, structlog, prometheus-client. No lock file: versions are floors. | `backend/pyproject.toml:6-30` |
| Database | `timescale/timescaledb-ha:pg16`; hypertables for samples, `event`, `alarm_history`; continuous aggregates `telemetry_1m/5m/1h/1d`; Alembic migrations 0001–0133 | `deploy/docker-compose.yml:13`, `backend/alembic/versions/` |
| Frontend | React 18.3, react-router-dom 6, TanStack Query 5, Vite 5, TypeScript 5.5; hand-built charts (`components/TimeChart.tsx`, `Plot.tsx`, `Sparkline.tsx`); plain CSS with tokens, no Tailwind | `frontend/package.json` |
| Integrations | SMTP email (own outbox + dispatcher); Jira Cloud / Jira DC / JSM Ops (outbox, policy, fingerprint, inbound webhook with HMAC) | `backend/app/notifications/`, `backend/app/integrations/` |
| Test | pytest with a per-run test DB for live suites (`DCIM_TEST_DATABASE_URL`); Go tests for traps; GitHub CI on push | `backend/tests/`, `collector/internal/**/*_test.go` |

---

## 4. Where alarms come from

Every path produces the same thing: a candidate `(device, alarm_type, instance, severity, source)` that one lifecycle function applies (doc 09 §3). The `source` column records which path.

| # | Source | What raises it | `source` | Path in code |
|---|---|---|---|---|
| 1 | **Polled threshold / state rule** | A gauge or boolean sample breaches an `alarm_rule` for the required dwell | `threshold`, `state` | `worker.py:946-960` → `AlarmService.evaluate_samples` (`alarms/service.py:164-269`) → `engine.evaluate` (`alarms/engine.py:221-317`) |
| 2 | **SNMP trap** | Simulator `RuleEngine` evaluates `DeviceFact`s per tick (threshold, state_change, temporal, composite, rack_failure, recovery) and `TrapEngine` sends SNMPv2c to the collector; collector maps OID → `event_type`/severity/`is_clear` from `traps.yaml` | `snmp_trap` | sim `core/rule_engine.py`, `core/trap_engine.py:489`; collector `adapters/snmp/traps.go:331-451`; backend `worker.py:1069-1159` → `service.handle_event` (`service.py:273-429`) |
| 3 | **Redfish event** | Simulator BMC `EventService` POSTs to the collector listener (disabled by default, `enabled:false`, `:9143`); mapped by `redfish/events.yaml` | recorded as `snmp_trap` (§14 #8) | collector `adapters/redfish/events.go:126-281`; same backend path as 2 |
| 4 | **Endpoint unreachable** | Collector endpoint-state message OFFLINE; cleared on ONLINE; DEGRADED ignored; no dwell (collector debounced) | `comm` | `worker.py:1198-1283` → `service.handle_endpoint_state` (`service.py:433-509`) |
| 5 | **Telemetry stale** | Endpoint ONLINE, polled OK within 300 s, nothing arrived for 3 poll intervals (300–10 800 s; push-only 900 s; new endpoint 3 h grace) | `staleness` | `alarms/staleness.py:31-103`, `service.sweep_staleness` (`:903-994`), every 60 s |
| 6 | **Platform self-monitoring** | 17 platform alarm types with no device (ingest lag, collector stale, …) | `platform` | `alarms/platform.py:88-106`, `platform_monitor.apply` (`:359-400`), every 30 s in the worker |
| 7 | **Discovery** | Sweep finds a device not in inventory / missing / replaced | `discovery` | `services/discovery_alarms.py:38-179`, runs in the API process scheduler |
| 8 | **Analytics (derived)** | An alert-lane L2 finding raises one derived alarm, severity capped at MINOR, `detection=derived` | `analytics` | `analytics/sweep.py:625-659` |
| 9 | **Correlation (common alarm)** | Incident spanning ≥3 devices raises `cascade_incident` on the root device at the worst member severity | `correlation` | `analytics/correlator.py:240-247, 373-390` |

Simulator-side detail that matters for realism: traps are rule-driven, not
scripted. The same `DeviceFact` tick that feeds the polled points feeds the
trap rules, so a polled breach and its trap describe one condition, and the
backend folds them onto one row (§5.3). Plant equipment alarms arrive as
BACnet BI points (`Alarm_*`) and Modbus alarm registers on the boolean metric
`alarm_state`, which boolean rules evaluate. Operator-forced plant alarms now
move physics store-side (simulator `_STORE_SIDE_COUPLINGS`), so a forced
condition produces the consequences a real one would.

---

## 5. The alarm pipeline

### 5.1 Ingest tick (both workers, `worker.py:317-344`)

```mermaid
sequenceDiagram
  autonumber
  participant C as Collector
  participant R as Redis streams
  participant W as Ingest worker
  participant PG as Postgres
  participant PS as Redis pub/sub
  participant B as Browser (ws)

  C->>R: XADD telemetry.v1 / events.v1 / endpointstate.v1 (msgpack field "p")
  loop every loop pass
    W->>W: inventory cache · assigner · ownership
    W->>W: every 60 s: staleness → dead endpoints → trap reconcile → late roots (one txn)
    W->>W: every 30 s: maintenance windows · platform monitor
    W->>W: every DCIM_ANOMALY_SWEEP_S (60): anomaly sweep, if flag on
    W->>W: every 5 s: integrations.maybe_run · notifier.maybe_run
    W->>R: XAUTOCLAIM idle>60 s · XREADGROUP dcim-ingest ">" batch 200 block 1 s
    R-->>W: batches from all four streams
    W->>W: _dispatch → handler per stream
    W->>PG: BEGIN · write samples · evaluate_samples / handle_event · enqueue outboxes · COMMIT
    W->>R: XACK
    W->>PS: PUBLISH dcim:ws:alarms / alarms:critical / device:{id}
    PS-->>B: alarm_created · alarm_updated · alarm_cleared
  end
```

Telemetry: gauge and boolean samples (booleans as 1.0/0.0) become rule inputs;
counters and text do not; quality `bad` is dropped from rules
(`worker.py:136-148`). Events: deduped with `SET NX dcim:ev:{dedup_key}` for
24 h, written to the `event` hypertable, then handed to `handle_event`.

### 5.2 Evaluation: dwell and hysteresis (`alarms/engine.py`)

Rules are loaded from `alarm_rule WHERE enabled` plus per-device
`alarm_rule_override`, matched by metric and device type, refreshed every
60 s or at once when `dcim:alarm-rules:version` changes (the API bumps it on
every edit). Dwell state lives in the Redis hash `dcim:dwell`, field
`{rule_id}|{device|type|instance}`, 24 h TTL.

```
breached := compare(value, op, threshold)
if breached:            clear_count = 0; breach_count += 1
                        raise when breach_count ≥ dwell_samples (default 3)
                              and (dwell_seconds is None or elapsed ≥ dwell_seconds)
elif inside clear band: breach_count = 0; clear_count += 1
                        clear when clear_count ≥ clear_dwell_samples (default 2)
else:                   hold — between clear_threshold and threshold nothing changes
```

Boolean rules (`metric_kind=boolean`, `raise_on`) dwell on both edges and
have no deadband. A null `clear_threshold` means clear at the raise
threshold; the rule editor defaults the deadband to 5 % and refuses a clear
point on the wrong side (`alarms/rule_edit.py:36, 81-96`).

### 5.3 Raise, update, clear (`repositories/alarms.py:217-415`)

* **One open row per key.** `INSERT … ON CONFLICT (device_id, alarm_type, instance) WHERE state <> 'CLEARED'` (partial unique index `alarm_active_key`, NULLS NOT DISTINCT since migration 0013 so platform alarms with no device fit).
* **Trap and rule share the row.** `canonical_alarm_type` and `alarm_instance` (`core/alert_taxonomy.py:844-926`) map a trap's `event_type` onto the polled rule's type and blank the instance for device-scoped conditions. The trap accelerates; the poll is the record (polled RAISE and CLEAR both exist for every trap type).
* **Severity** rises freely; it falls only if the same source set the current severity. `occurrence_count += 1`, `last_seen = max`, `attributes` merged.
* **Change label:** `created` (count 1) · `escalated` (severity differs) · `touched` (no action, no websocket frame).
* **Stamped at insert:** `category` (taxonomy SQL), `response_class` (from severity), `shelved_reason` (`maintenance_window` or `not_commissioned`). Every "what is open" query filters `shelved_reason IS NULL`.
* **Clear:** `state='CLEARED', cleared_at, cleared_by` (`device`, `rule`, `system:…`, a user, or Jira). An ACKNOWLEDGED alarm that clears goes to CLEARED. A re-raise after clear is a **new row**.
* **Rollup:** `device_state.max_severity / active_alarms / health` re-derived from open, unshelved alarms (`:869-911`).

### 5.4 Trap reconciliation (`alarms/reconcile.py`, once a minute)

Only rows with source `snmp_trap` or `state` qualify. In order:
`measured_clear` (polled value back inside the clear band) →
`state_settled` (polled state point says over) →
`aged_out` (not re-asserted for 1800 s while the device still reports;
`device_restarted` after 900 s; skipped when the collector is down) →
`orphaned_key` (metric silent 7200 s). This is the polled backstop that keeps
a trap-raised alarm from living forever.

### 5.5 State machine

```mermaid
stateDiagram-v2
  [*] --> ACTIVE : raise (any source)
  ACTIVE --> ACTIVE : re-raise / escalate (same row)
  ACTIVE --> ACKNOWLEDGED : POST /alarms/{id}/acknowledge<br/>or Jira "Done" webhook
  ACKNOWLEDGED --> ACKNOWLEDGED : escalate keeps ack
  ACTIVE --> CLEARED : rule clear · clear trap · reconcile · endpoint ONLINE ·<br/>endpoint retired · operator clear · correlator
  ACKNOWLEDGED --> CLEARED : same clear paths
  CLEARED --> [*] : a later raise is a new row
```

Severities: `CLEAR < INFO < WARNING < MINOR < MAJOR < CRITICAL`
(`models/enums.py:49-55`). History actions written to `alarm_history`:
raised, escalated, suppressed, correlated, acknowledged, cleared, released,
ticket_requested, jira_reopened, jira_in_progress, jira_comment.

---

## 6. Alarm data model

```mermaid
erDiagram
  alarm_rule ||--o{ alarm : "rule_id"
  alarm_rule ||--o{ alarm_rule_override : "rule_id"
  device ||--o{ alarm_rule_override : "device_id"
  device ||--o{ alarm : "device_id (nullable: platform)"
  alarm ||--o{ alarm_history : "alarm_id"
  alarm ||--o| alarm : "root_cause_alarm_id"
  maintenance_window ||--o{ alarm : "shelved_by_window"
  alarm ||--o{ anomaly_finding : "alarm_id (derived)"
  alarm }o--o{ anomaly_incident : "member_alarm_ids[]"
  alarm ||--o{ notification_outbox : "alarm_id"
  alarm ||--o{ integration_outbox : "alarm_id"
  alarm ||--o| jira_link : "fingerprint"
```

`alarm` (migration 0005, later 0013/0019/0023/0046/0075): `id, device_id,
endpoint_id, alarm_type, instance, rule_id, severity, prev_severity, state,
message, metric_key, trigger_value, threshold, source, first_seen, last_seen,
occurrence_count, acknowledged_at/by, ack_note, cleared_at/by,
root_cause_alarm_id, is_symptom, attributes jsonb, category, detection,
response_class, shelved_by_window, shelved_reason`. No retention: the table
is permanent. `alarm_history` is a hypertable kept 2 years; `event` 30 days.

`alarm_rule`: threshold, clear_threshold, operator, dwell_samples,
dwell_seconds, clear_dwell_samples, severity, message template,
device_types, `metric_kind`, `raise_on`, `instances`, `device_total_only`,
`category`, `detection`, `response_class`, `custom`, `edited_by/at`.
Seeded by migrations 0006 onward; custom rules get `alarm_type =
custom_{slug}`. `alarm_rule_override` is `(rule_id, device_id)`: null fields
inherit, `enabled=false` mutes (a mute needs a reason).

### 6.1 Taxonomy (doc 18, `core/alert_taxonomy.py`)

One axis, the failing thing's domain = who owns the first five minutes:
`visibility · environmental · cooling · power · it_equipment · network ·
capacity · security · fire` (nine in code; doc 18 lists seven). Attributes,
not categories: `severity`, `response_class` (alarm/alert, from severity,
rule may override), `detection` (threshold · state · absence · derived ·
forecast), `source`, `is_symptom`, scope. Classification order: alarm type
→ role + metric → metric group; fallback `visibility`;
`test_alert_taxonomy` fails if any condition the plane can emit is unnamed.

---

## 7. Correlation layers on alarms

All three mark the child with `is_symptom=true, root_cause_alarm_id` and an
`alarm_history` row (`suppressed` / `correlated`). Nothing is deleted;
symptoms are hidden from lists by default (`include_symptoms`) but still
count toward device health.

| Layer | File | Roots | Symptoms | Rules of note |
|---|---|---|---|---|
| Dependency / power | `alarms/correlation.py` | `endpoint_unreachable` upstream on management or fieldbus; `endpoint_unreachable`, `breaker_tripped`, `switchgear_breaker_trip` on power | `endpoint_unreachable` only (`telemetry_stale` deliberately excluded); `link_down`, `link_flap`, `device_restarted` special cases | Walks `connection` ≤2 hops, management → fieldbus → power. **Redundancy veto:** no power root if the load still has a healthy feed. Restart matched within 600 s; a cleared power root holds symptoms 180 s. Late roots adopt orphans. Band collapse folds the lower threshold band under the higher; unqualified collapse folds "no instance" under "names the part". |
| Link ends | `alarms/link_correlation.py` | Whichever end of a cable reported `link_down` first | The other end | Root message rewritten to name both ends; `connection.oper_state` kept up/down |
| Cooling chain (L5) | `alarms/cooling_correlation.py` | power(4) > plant(3: chiller, tower, pump, valve) > unit(2: CRAH/CRAC/CDU/in-row/RDHx) roots; a cooling condition not in `NOT_A_CAPACITY_LOSS` | thermal alarms on zone(1: sensor, PDU) and server(0); cooling conditions on unit/plant | Root may start ≤600 s after or ≤3600 s before the symptom; a cleared root adopts new heat for 600 s; highest tier then earliest wins; symptom more severe than its root stays visible (one per kind per room); rooms with an open `fire` alarm excluded. Writes `alarm.attributes.l5 = {root, tier, suppressed, at}`. Runs on raise and once a minute (`service.sweep_late_roots`, advisory lock `dcim.cooling_correlation`). Graph: plant→unit per site, unit→rack per room, CDU→server and feeder→machine from drawn `connection` edges; cached 300 s. |

---

## 8. Anomaly detection layer (summary; docs 28–35 have the design)

Runs only when `DCIM_ANOMALY_ENABLED=true` (`core/config.py:149`, default
off), in the ingest worker every `DCIM_ANOMALY_SWEEP_S` (60, 30–600), under
`pg_try_advisory_xact_lock` "DCIMA", skipped when ingest lag > 60 s
(`analytics/sweep.py:812-844`).

| Layer | Detectors (`anomaly_detector` rows) | Output | Notes |
|---|---|---|---|
| L0 data quality | DQ-1 dropout · DQ-2 bad quality · DQ-3 out of physical range · DQ-4 Hampel spikes · DQ-5 flatline | sensor findings; **mask** series so L2/L3 hold | all on, advisory lane (`detectors/quality.py`) |
| L2 state-gated rules | CR-1/2/6 CRAH · CH-1/4/5 chiller · PL-1 · CD-1/6 CDU · VA-1/2 valve · PU-3 pump · RM-2/3 room · GN-1 · CT-2/3 · AT-1 | process findings; alert lane raises one derived alarm (≤MINOR) | by default only PU-3, GN-1, CD-6 are alert lane (migration 0124); dwell framework `rules.py:244-279` |
| L3 learned baselines | SV-3, UP-3, PD-2 (hour-of-day profile) · SV-4, TH-1 (OLS / gap) on; UP-1, UP-2, SV-1, SV-2, NW-1 off | advisory findings | nightly fit from `telemetry_1h`, 30-day lookback, `ok` needs 120 h over 10 days; scored as z → EWMA(α 0.3) + two-sided CUSUM(k 0.5, h 5), trips at abs(EWMA) > 4 or CUSUM > h (`detectors/residual.py`) |
| L5 switch row | `L5` (params unused by the correlator, §14) | — | incidents are built regardless of the flag |

Findings: table `anomaly_finding`, dedupe `(detector, device, metric,
instance) WHERE state <> 'resolved'`, reopen within 1800 s, feedback
`acknowledge | dismiss(reason) | confirm | reopen`; confirming a process
finding writes a baseline exclusion. Budget: ≤10 new advisory findings per
detector per day, ≤30 process findings estate-wide per day; a detector held
back two days running is switched off (`analytics/budget.py`).

---

## 9. Incidents

### 9.1 How an incident forms

```mermaid
flowchart TD
  A[Alarm raised on a cooling-chain device or a thermal symptom] --> B{cooling_correlation.correlate<br/>on raise}
  B -->|root found in window| C["mark symptom: attributes.l5 = {root, tier, suppressed}"]
  B -->|no root yet| D[alarm stands alone]
  E[every 60 s: service.sweep_late_roots] --> F[cooling_correlation.sweep<br/>adopt late roots · re-home orphans · drop marks on cleared]
  F --> G[analytics.correlator.refresh_incidents]
  C --> G
  G --> H{"open alarms with l5 mark,<br/>grouped by root device"}
  H --> I["merge by scope:<br/>plant/power roots per site · unit roots per room"]
  I --> J["upsert anomaly_incident<br/>ON CONFLICT (root_key) WHERE state='open'"]
  G --> K{"≥3 zone/server devices hot in one room<br/>within 1800 s, no cooling root, oldest ≥600 s"}
  K -->|yes| L["room incident<br/>'{room}: N devices hot, no cooling alarm'"]
  J --> M{"members span ≥3 devices?"}
  M -->|yes| N["raise/update cascade_incident on root device<br/>source=correlation, worst member severity"]
  G --> O["any open incident whose root_key was not seen this pass → resolved (no hold-down)"]
  J --> P["attach findings: open/ack/confirmed, first_seen ≥ root − 600 s,<br/>on root, a member, or downstream → finding.incident_id"]
```

* **Root** = earliest open root alarm in the group; **tier** = root's tier relative to members (`power | plant | loop | unit | zone | server | room`).
* **Roles** (`get_incident`): `root | peer | folded | member`. Peers = other open root-eligible unit alarms in the same room within 600 s of the root, plus other merged root devices.
* **Title:** `"{anchor}: {alarm type}"` + `" and N more chiller(s) failed"` (the device type when every machine is of one kind, else `plant machine(s)`) or `" and N more cooling unit(s)"`; kept if the anchor loses its own root alarm.
* **Evidence jsonb:** `v_l5, kind, root{…}, other_root_alarms, members_by_tier, folded, worst, air_side, finding_ids, peer_alarm_ids, by_room[]`.
* `member_alarm_ids` = roots + peers + members; `member_count` = members + linked findings; `last_activity_at` moves only when the member set changes.
* **Not written by code:** `root_finding_id`, `impact_kw`, `explanation*`.

### 9.2 Reading incidents

`list_incidents(session, *, states, device_id, limit, offset=0, datacenter,
tier, q, resolved_since, order="recent", with_total=False)`
(`analytics/correlator.py:501-544`): always open-first, then
`recent` (`last_activity_at DESC`) · `longest` (duration DESC) · `biggest`
(`cardinality(member_alarm_ids) DESC`), then `id`; `count(*) OVER ()` when
`with_total`. `get_incident` adds `alarms[]` with role and tier, and
`findings[]`.

Tests: `tests/test_cooling_correlation.py` (23, pure),
`tests/test_cooling_correlation_live.py` (9: stopped CRAH, late root,
symptom keeps cause, post-clear tail, room incident, fire-stopped CRAH not a
root, hall losing its CRAHs, plant failing in sequence, list paging/filters),
`tests/test_anomaly_api.py` (24, faked repo).

---

## 10. Who gets told

```mermaid
flowchart LR
  AL["raise / escalate / clear<br/>(inside the alarm txn)"] --> EO["notification_outbox<br/>kind: alarm_raised · alarm_escalated · alarm_cleared"]
  AL --> TO["integration_outbox<br/>alarm_raised · alarm_escalated · alarm_cleared"]
  AL --> FAN["pub/sub dcim:ws:alarms"]
  EO --> ED["notifications.dispatcher<br/>every 5 s · batch 50 · ≤8 attempts<br/>hold until first_seen+dwell · drop raise if cleared<br/>max_per_hour → suppressed (clears always go)<br/>threaded Message-ID / In-Reply-To"]
  ED --> SMTP[(SMTP)]
  TO --> TD["integrations.dispatcher<br/>every 5 s · batch 25 · FOR UPDATE SKIP LOCKED<br/>in order per fingerprint · storm brake · re-check open after 300 s"]
  TD --> J["Jira Cloud / DC: create → priority+comment → comment/transition<br/>JSM Ops: alias = fingerprint"]
  J -. "POST /integrations/jira/webhook/{token} (HMAC)" .-> IN["integration_inbox → drain_inbound<br/>Done → ACKNOWLEDGED · Won't fix → declined · comment/moved → history"]
  FAN --> WS["/ws hub → browser"]
```

* **Email policy** (`notifications/rules.py`): default `response_class=alarm`, min severity MAJOR, all categories, symptoms and shelved excluded, `dwell_s` 0, ≤20 recipients, `max_per_hour` 1–500 (30), delay ≤3600 s. Follow-ups (escalation, clear) only for conditions that already had a first email. Outbox pruned after 30 days.
* **Ticket policy** (`integrations/policy.py`): a listed `alarm_type` skips class/severity/category checks; symptoms, shelved and dwell still apply. Fingerprint `sha256("dcim:v1"\0site\0device\0type\0instance)[:16]`, carried as Jira label `fp-…`. Closed link reopens within `reopen_window_h`, else a new issue; `wont_reopen` always new.
* **Websocket** (`websocket/hub.py`): one `PSUBSCRIBE dcim:ws:*` per API process; topics `alarms`, `alarms:critical` (CRITICAL/MAJOR), `device:{id}`, `room:{id}`, `dashboard`, `events`, `collectors`, `anomalies`; ticket from `POST /ws/ticket` (60 s, GETDEL); 50 topics per session, 256-frame queue then close 1013; only `telemetry_update` is coalesced. Frames: `alarm_created | alarm_updated | alarm_cleared` with `{id, severity, prev_severity, state, occurrence_count, first_seen, last_seen, alarm_type, instance, message, device_id, change[, is_symptom, root_cause_alarm_id]}`; `anomaly.finding.opened|updated|resolved`, `anomaly.incident.opened|updated`.

---

## 11. API surface (`/api/v1`)

| Area | Endpoints | Role |
|---|---|---|
| Alarms (`api/v1/alarms.py`) | `GET /alarms` (state[], severity, device_id, alarm_type, category, detection, response_class, device_type, standing, room, rack, include_symptoms, since, until, before, order=severity\|triage\|recent, with_total, limit≤500, offset) · `GET /alarms/summary` · `GET /alarms/{id}` · `GET /alarms/{id}/context` (history, emails, root, symptoms) · `POST /alarms/{id}/acknowledge {note}` (409 unless ACTIVE) · `POST /alarms/{id}/clear` · `GET /events` · `GET /events/unresolved-sources` | viewer / operator |
| Rules | `GET /alarm-rules` · `PATCH /alarm-rules/{id}` · `POST /alarm-rules` (custom) · `DELETE /alarm-rules/{id}` (custom only) · `POST /alarm-rules/{id}/enable\|disable` · `GET /devices/{id}/alarm-rules` · `PUT\|DELETE /devices/{id}/alarm-rules/{rule}` (override; mute needs reason). Every write bumps `dcim:alarm-rules:version`. | admin / operator |
| Estate roll-ups (`api/v1/estate.py`) | `GET /estate/alarms` (lifecycle=open\|all, facets, window) · `GET /estate/alarm-categories` · `GET /estate/alarm-trend` (days, bucket, category, room\|site) | viewer |
| Anomalies (`api/v1/anomalies.py`, prefix `/anomalies`) | `GET /findings` (state[], lane[], kind[], detector[], device_id, datacenter, room, since, alarm_id, incident_id, rack_id, stale, with_facets, limit≤500, offset, with_total; empty when flag off) · `GET /findings/{id}` · `POST /findings/{id}/feedback {action, reason?, note?}` · `GET /incidents` (state[]=open\|resolved, device_id, datacenter, tier, q≤120, resolved_since, order, with_total, limit≤200, offset; **not gated by the flag**) · `GET /incidents/{id}` · `GET /expected` · `GET /detectors` · `PATCH /detectors/{id} {enabled?, params?, lane?}` · `GET /overrides` · `PUT\|DELETE /overrides/{det}/{device}` · `GET\|POST /exclusions` · `DELETE /exclusions/{id}` · `GET /health` | viewer / operator / admin |
| Notifications (`api/v1/notifications.py`) | `GET\|PUT /settings/smtp` · `POST /settings/smtp/test` · `GET /notifications/options` · `GET\|POST /notifications/rules` · `PATCH\|DELETE /notifications/rules/{id}` · `POST /notifications/rules/preview` · `GET /notifications/deliveries` | operator read / admin write |
| Integrations (`api/v1/integrations.py`, `webhooks.py`) | `GET\|POST /integrations/alarms/{id}/ticket` · `GET /integrations/{id}/outbox` · `POST …/outbox/{row}/retry` · `POST /integrations/jira/webhook/{token}` (no login, HMAC `X-Hub-Signature`, ≤1 MB, 204) | operator / none |
| Platform | `GET /sites/platform/state` (platform alarms, acknowledge) · `GET /collector/health` | viewer |
| Websocket (`api/v1/ws.py`) | `POST /ws/ticket` · `WS /ws?ticket=` → `hello {protocol_version:1}`, ops `subscribe\|unsubscribe\|ping` | any user |

---

## 12. UI

### 12.1 Routes

| Route | Component | Alarm / incident content |
|---|---|---|
| `/` | `features/home/Home.tsx` | Alarm strip (grouped counters, total), per-site/room ALM tiles, **AlarmPanel** sheet, **AlarmLegend**, **IncidentRail**. `?alarm=<id>` opens the alarm modal; `?room=<id>` opens a room-scoped panel |
| `/alarms`, `/alarms/:id`, `/alarms/rules` | redirects | → `/?…`, `/?alarm=:id` (permalink used by emails and tickets), `/settings/alarm-rules`. **There is no standalone alarm list page**; the AlarmPanel is the list |
| `/incidents` | `features/incidents/IncidentList.tsx` | Band: open now · resolved 7 d · resolved 30 d · on record (each a `limit=1&with_total` query). Filters in the URL: `state, site, cause, q, sort, page, rows`. Server paging. |
| `/incidents/:id` | `features/incidents/IncidentPage.tsx` | Sections above, tabs below (§12.3) |
| `/devices/:id?tab=alarms` | `DeviceDetail` + `DeviceAlarms` + `DeviceThresholds` | open conditions, folded history, per-device rule overrides; badge from `device_state.active_alarms` |
| `/racks/:id?tab=alarms\|anomalies` | `RackDetail` | "N open" chip, alarm tile, compact DeviceAlarms (5), full history, `RackFindings` |
| `/connectivity` | `connectivity/drawer/Alarms.tsx` | open / cleared-24h toggle, symptoms hidden by default, acknowledge, CSV; tab badge counts roots |
| `/floorplan` | `floorplan/panels.tsx` | `IncidentTree`, `RackFindings`; ws topic `room:{id}` |
| `/platform` | `platform/PlatformHealth.tsx` | platform alarms with acknowledge, 20 s poll |
| `/settings/alarm-rules` | `settings/AlarmRules.tsx` | rule table + RuleSheet (threshold, clear, dwell, severity, message) + NewRuleSheet; enable toggle |
| `/settings/anomaly-detectors` | `settings/AnomalyDetectors.tsx` + `settings/anomaly/*` | health lines, detector table (layer/type filter, enable, lane, ParamForm), Overrides tab, Exclusions tab |
| `/settings/notifications` | `settings/Notifications.tsx` | SMTP, email rules with "how many emails would this send?" preview, deliveries log |

### 12.2 Navigation

```mermaid
flowchart LR
  HOME["/ Home<br/>strip · tiles"] -->|counter / tile| PANEL["AlarmPanel sheet<br/>Live · History · facets · rooms"]
  PANEL -->|room row| ROOM["RoomConditions<br/>server-paged, order=triage"]
  ROOM -->|row| MODAL["AlarmDetailModal<br/>?alarm=id"]
  HOME -->|?alarm=| MODAL
  EMAIL["email / ticket link<br/>/alarms/:id"] --> MODAL
  MODAL -->|root / symptom| MODAL
  MODAL -->|IncidentTree| INC["/incidents/:id"]
  MODAL -->|device| DEV["/devices/:id"]
  MODAL -->|In 3D| FP["/floorplan?device="]
  MODAL -->|rule| RULES["/settings/alarm-rules"]
  HOME -->|IncidentRail row| INC
  HOME -->|All| LIST["/incidents"]
  LIST -->|title| INC
  INC -->|?alarm=| MODAL
  INC -->|room| HOME
  DEV -->|alarm type| MODAL
  RACK["/racks/:id"] -->|alarm| MODAL
```

### 12.3 Component map

| Component | Shows | Data | Refresh |
|---|---|---|---|
| `home/AlarmPanel.tsx` | Full-window sheet. Live / History tabs; 7D/30D/90D/1Y/custom window; facets Severity, Class, Handled, Standing, Found by, Device, Condition; sortable room table (Alarms, Alerts, Devices, Critical, Major, Trend); CSV; "Unlocated" platform note → `/platform` | `estateAlarms` (two queries, unfiltered + filtered), minus-one-row facet counts via `useQueries`, `alarmTaxonomy` | Live: 30 s poll + ws `alarms` invalidate; History: none |
| `home/AlarmPanel.tsx › RoomConditions` | Condition table: class pill, severity chip, condition, device/rack, detail (message, reading/limit), since, last seen/cleared | `GET /alarms?room&order=triage\|recent&with_total&before=` | staleTime 15 s, keepPreviousData, 2-page prefetch, hover prefetch |
| `home/AlarmModals.tsx › AlarmLegend` | What the counters mean (categories with owner, classes, detection kinds); every condition in the catalogue | `GET /estate/alarm-categories` | staleTime ∞ |
| `home/AlarmTrend.tsx` | "Conditions raised" per day/week columns; own range picker; maximise | `GET /estate/alarm-trend` | staleTime 60 s |
| `home/IncidentRail.tsx` | Open incidents (site, title, where, cause, worst, since, alarm count, reached rooms); **Resolved, last 7 days** folded to 6 with Show all; "All" link | `GET /anomalies/incidents?state=open&limit=20`; `…state=resolved&limit=200&resolved_since=now−7d` | 30 s / 120 s poll; skeleton rows gate first paint |
| `alarms/AlarmDetail.tsx › AlarmDetailModal` | Severity, state, class, category, folded/shelved tags, type+instance, device, location, times, count; message; Acknowledge (note) / Clear (confirm) / TicketChip / Device / In 3D; **Measured** chart (−1 h raise … +30 min clear, limit line); **Cause** (root, shelved window, IncidentTree, "explains N", or "stands on its own"); **Evidence** (derived only); **Timeline** (history + email deliveries); **Record** (raised by rule/trap/correlator, source, cleared, id + copy link) | `GET /alarms/{id}`, `/alarms/{id}/context`, `/devices/{id}/history`, `useDeviceIncident` | none; mutations invalidate alarms, alarm, alarm-context, alarm-summary, room-conditions, estate-alarms, dashboard, sites-overview |
| `alarms/AnomalyEvidence.tsx` | For `detection=derived && source=analytics`: detector id/version/layer, rule limit vs observed, held time, summary, evidence chart, signals, Confirm / Dismiss(reason) / Reopen | `GET /anomalies/findings?alarm_id=`, `/anomalies/findings/{id}`, `/anomalies/health`, `POST …/feedback` | ws `anomalies` via `useAnomalyLive` |
| `alarms/IncidentTree.tsx` | Root-or-member card: title link, summary, Cause / Other cooling units / Consequences (6 each), finding count | `GET /anomalies/incidents?state=open&device_id=&limit=5`, `/anomalies/incidents/{id}` | 60 s poll |
| `incidents/IncidentPage.tsx` | Crumb `Home › Incidents › <root device>`; header (title, Open/Resolved, site, room, worst, cause word, opened, last activity/resolved); tools (open root alarm, root device, room in 3D, copy link); band tiles (duration ticking, alarms + folded, devices, rooms, peers, findings); **Cause** card (root device, root alarm line, why-this-root bullets, "down with it" peers, other candidates); **Reach** card (root → rooms worst-first, by-tier counts); **Evidence** card (root reading chart with alarm marks, intake chart for first 4 hot devices servers-first, CoolingTrace fold); sticky **Timeline** rail with wave grouping (groupable kinds member/folded/clear/finding sharing kind+sub+severity within 180 s fold into one expandable row; lead time from root; day separators; 40 rows + Show all); tabs **Alarms** (role/severity/text filters, `usePaged`) · **Findings** · **Record** via `?tab=` | `GET /anomalies/incidents/{id}`, `GET /alarms/{?alarm}`, `/devices/{id}/history` (root + hot devices via `Promise.allSettled`) | 30 s poll while open, else off; no ws |
| `incidents/IncidentList.tsx` | Band + filters + table (Site, Incident + room · root, Cause, State, Worst, Alarms, Rooms, Opened, Lasted) + `Pagination` | `GET /anomalies/incidents?…with_total=true&limit&offset` + 4 count queries + `sitesOverview` | 30 s / 60 s poll |
| `devices/DeviceAlarms.tsx` | Compact (worst N) or full (Acknowledge / Clear inline, operator); open first, then severity, then last_seen; cleared dimmed; symptoms marked | `GET /alarms?device_id\|rack&include_symptoms=true&state[]&limit=100` | 30 s poll |
| `settings/AlarmRules.tsx` | Rule table: raises when, clears at, held for, severity, applies to, overrides, on; search; scope all/threshold/state/mine/overridden; RuleSheet / NewRuleSheet | `GET /alarm-rules` + mutations | staleTime 30 s |
| `settings/AnomalyDetectors.tsx` | sweep age, findings/h vs budget, baselines, errors, severity cap, L5 MAJOR flag; detectors table with enable (confirm on disable) and lane; Overrides, Exclusions tabs | `GET /anomalies/health`, `/detectors`, `/overrides`, `/exclusions` | 60 s + ws `anomalies` |
| `settings/Notifications.tsx` | MailServer (get/save/test), Rules + RuleForm (recipients, min severity, kind, domains, wait, max/hour, on clear, on escalation, roots only, skip planned work, preview), Deliveries log | `/settings/smtp`, `/notifications/*` | deliveries 15 s |

Shared: `components/Notice.tsx` (error/warn/info/ok) for every in-page
message; `components/Pagination.tsx` + `usePaged` for every table; severity
tokens `--ok --warn --major --critical --unknown` in `index.css:26-30`
(dark) and `:240-244` (light); `lib/format.ts:103-123 statusClass` maps
CRITICAL/OFFLINE → `critical`, MINOR and MAJOR → `major`, WARNING/DEGRADED →
`warn`. Websocket client `ws/client.ts` (one socket per tab, ping 30 s,
jittered reconnect ≤30 s); hooks `useTopics`, `useFrames`, `useInvalidateOn`
(`ws/useSocket.ts`): alarm frames invalidate queries after a 1.5 s settle,
never patch the cache.

---

## 13. Operations

| Concern | Value | Where |
|---|---|---|
| Processes | API `:8000`, Vite `:5173`, 2 ingest workers, 16 collectors; Postgres + Redis in Docker | `scripts/dev.sh` (`INGEST_WORKERS` default 2), `deploy/docker-compose.yml:104-113` |
| Flags | `DCIM_ANOMALY_ENABLED` (default false, read at `worker.py:616, 665` and the anomalies router) · `DCIM_ANOMALY_SWEEP_S` 60 · `anomaly_baseline_hour_utc` 3 | `core/config.py:149-157`; set in `deploy/.env`, not in the checked-in files |
| Locks | `pg_try_advisory_xact_lock` DCIMA (sweep), DCIMB session lock (nightly fit), `hashtext('dcim.cooling_correlation')` (late roots + incidents), `0x72636E6C` (trap reconcile) | `analytics/sweep.py:72, 732-735, 868-919`; `alarms/service.py:47, 757-758` |
| Redis keys | `dcim:dwell` (hash, 24 h) · `dcim:alarm-rules:version` · `dcim:ev:{dedup}` (24 h) · `dcim:ingest:heartbeat` (600 s) · `dcim:wsticket:{t}` (60 s) · `dcim:anomaly:sweep`, `dcim:anomaly:acc`, `dcim:anomaly:win`, `dcim:anomaly:sweep:log` | §5, §8 |
| Retention | `alarm` permanent · `alarm_history` 2 y · `event` 30 d · `notification_outbox` 30 d · `anomaly_finding`/`anomaly_incident` 2 y · `anomaly_state` 7 d · raw telemetry 30 d · `telemetry_1m` 7 d · `telemetry_5m` 2 y · `telemetry_1h` forever | migrations 0051–0053, `repositories/anomalies.py:1118-1129` |
| Collector trap receiver | `0.0.0.0:1162` (yaml; built-in default 162), 8 workers, 100 traps/min per source IP, queue 10 000, v3 USM from the pool's default `snmp_v3` credential, engine ID `0x80001f8804` + collector id, RFC 3414 time window 150 s; device match by source IP → community → community digest (community *is* the agent address in this plane); unresolved traps held ≤2 min / 5000 before the first inventory, then published unattributed | `collector/configs/collector.yaml:233-252`, `internal/adapters/snmp/traps.go`, `trap_hold.go`, `internal/assign/resolver.go:193-209` |
| Trap mapping | `contracts/mappings/snmp/traps.yaml` (2858 lines, generated by `contracts/tools/gen_trap_mapping.py`, byte-identical to the embedded copy); lookup prefers `match_varbinds` → sender `device_types` → generic; unknown OID → `unknown_trap` INFO, never dropped | `internal/mapping/traps.go:199-246` |
| Simulator | Web UI `http://localhost:8001/web/`; fault injection `POST /api/faults/sensor`, `/api/faults/degradation`, `POST /api/bacnet/plant/overrides {device, point, value}` (node menu "Simulate Fault"), `GET /api/faults/ledger`; trap receiver port `trap_receiver_port` (162 by default, pointed at the collector) | simulator `api/routers/faults.py`, `api/routers/bacnet.py:645-666`, `core/trap_engine.py:275` |

Verifying a change end to end (the recipe used for every plant-realism
change this month): force a condition via the simulator API with the
operator's yes, sample the BACnet wire every 2 s from `GET
/api/bacnet/plant/metrics`, then read `GET /api/v1/alarms?order=recent` and
`GET /api/v1/anomalies/incidents?state=open` on the platform.

---

## 14. Drift and gaps observed while reading (not fixed here)

Backend alarm path:

1. **Endpoint-unreachable alarms never reach email or tickets.** `_handle_endpoint_state` pushes to the browser but has no `_enqueue_outboxes` call (`worker.py:1198-1283`).
2. **Platform alarms are not pushed to the browser or queued** (`worker.py:501-508` ignores `platform_monitor.apply`'s result).
3. **Discovery alarms reach the ticket outbox only** (`services/discovery_alarms.py:182-186`).
4. **Acknowledge and clear are not pushed over the websocket** from the API or the Jira inbox, and queue no follow-up; doc 11 defines `alarm_acknowledged`, which nothing emits.
5. **A de-escalation is labelled `escalated`** (`repositories/alarms.py:389-390`), so it can send an escalation email and a Jira priority change; the `deescalated` value in `integrations/outbox.py:191` is never produced.
6. Code has **nine** taxonomy categories (adds `security`, `fire`); doc 18 lists seven.
7. `ingest_worker_stale` is raised only inside the worker; `platform.py:9-13` claims an independent API-side check that does not exist.
8. Every event-stream alarm is recorded with `source='snmp_trap'` (`worker.py:1132`), including Redfish events.
9. No retention on `alarm`, `integration_outbox`, `integration_inbox`.

Anomaly / incident path:

10. `cadence_s` on `anomaly_detector` is ignored; every enabled detector runs every sweep (`sweep.py:214-271`).
11. `anomaly_state` checkpointing exists but is not wired; dwell and EWMA/CUSUM state live only in Redis.
12. The `L5` detector row's `enabled`, `window_s`, `hold_down_s`, `use_influence`, `major_min_racks` are never read; incidents resolve the moment the root key disappears (doc 29 §8.5 specifies a 15-minute hold-down).
13. L5 marks **any** alarm as a symptom, not only `source='analytics'` (doc 29 §8.5); roots are alarms only.
14. `cascade_incident` can be raised above MINOR (`correlator.py:242-244`), outside the derived-severity cap and not gated by `major_enabled`.
15. L3 findings may never auto-resolve: `open_findings` loads `layer IN (0, 2)` only (`repositories/anomalies.py:424`), so the L3 state resets each sweep and the RESOLVE branch is unreachable (inferred from code, not run).
16. Doc 30's `POST /incidents/{id}/feedback`, `/explain`, `/explain/feedback` and the fields `root_ref, lane, sensor_count, suppressed_symptoms, has_explanation` do not exist; code has `q, resolved_since, order` instead of `room, root_device_id, since`.
17. `dcim:anomaly:catalogue:version` is bumped by the API but never read; the sweep reloads the catalogue every pass anyway.
18. `DCIM_ANOMALY_*` appears in none of `scripts/dev.sh`, `deploy/docker-compose.yml`, `deploy/.env.example`; the sweep is off unless exported.

Collector and UI:

19. v2c traps are accepted from any sender reaching the port; the community only attributes, subject to rate limiting. The Redfish event listener has no inbound auth; `Context` is the only identity.
20. SNMPv1 traps carry no `snmpTrapOID.0` varbind and appear to be dropped as `no_trap_oid`; no v1→v2 conversion was found.
21. BACnet COV is implemented in the client but nothing subscribes; `PollOutcome.Events` is published but no adapter fills it.
22. `index.css:587` paints `.sev-major` with `--critical` (rack overlay) while feature CSS uses `--major`; `statusClass` paints MINOR as `major` while `sev-minor` CSS uses `--warn`; five components keep their own local `SEV_RANK`/`sevClass`.
23. `IncidentPage` polls and ignores the `anomaly.incident.*` websocket frames; `DeviceAlarms` history is capped at 100 rows server-side then paged client-side.
24. Incident page items still owed on the backend (doc memory, 2026-11-12): redundancy-left tile, rack kW/U behind reached devices, resolution note / cause category, "similar incidents on this root in 30 d", acknowledge/assign + ticket link, `room_id` on alarm rows.

---

## 15. File index

| Area | Files |
|---|---|
| Ingest | `backend/app/ingest/worker.py`, `fanout.py` |
| Alarm engine | `backend/app/alarms/engine.py`, `service.py`, `rule_edit.py`, `staleness.py`, `reconcile.py`, `platform.py`, `platform_monitor.py`, `collector_visibility.py` |
| Correlation | `backend/app/alarms/correlation.py`, `link_correlation.py`, `cooling_correlation.py`; `backend/app/analytics/correlator.py` |
| Taxonomy / repo | `backend/app/core/alert_taxonomy.py`, `backend/app/repositories/alarms.py`, `backend/app/services/discovery_alarms.py` |
| Anomaly | `backend/app/analytics/sweep.py`, `catalogue.py`, `budget.py`, `baselines.py`, `expected.py`, `finding_meta.py`, `l3_specs.py`, `window.py`, `detectors/{quality,rules,residual}.py`; `backend/app/repositories/anomalies.py`; `backend/app/schemas/anomalies.py` |
| API | `backend/app/api/v1/alarms.py`, `anomalies.py`, `estate.py`, `notifications.py`, `integrations.py`, `webhooks.py`, `ws.py`; `backend/app/websocket/hub.py` |
| Notifications / tickets | `backend/app/notifications/{outbox,dispatcher,rules,message}.py`; `backend/app/integrations/{outbox,dispatcher,policy,fingerprint,inbox}.py`, `integrations/jira/{target,webhook,mapping}.py`, `integrations/ops/target.py` |
| Migrations | `0005_alarms_and_events`, `0006_default_alarm_rules`, `0013`, `0019`, `0023`, `0046`, `0051–0053`, `0067–0070`, `0075`, `0108`, `0111–0114`, `0120`, `0122–0130` |
| Collector | `collector/internal/adapters/snmp/{traps,trap_socket,trap_hold,engine_times}.go`, `adapters/redfish/events.go`, `internal/mapping/{traps,redfish_events,embedded}.go`, `internal/assign/resolver.go`, `internal/publish/{publish,gateway}.go`; `contracts/schema/messages_v1.yaml`, `contracts/mappings/snmp/traps.yaml` |
| Frontend | `frontend/src/features/home/{Home,AlarmPanel,AlarmModals,AlarmTrend,IncidentRail}.tsx`, `features/alarms/{AlarmDetail,AnomalyEvidence,IncidentTree,TicketChip}.tsx`, `features/incidents/{IncidentPage,IncidentList}.tsx` + `incidents.css`, `features/devices/{DeviceAlarms,DeviceThresholds}.tsx`, `features/connectivity/drawer/Alarms.tsx`, `features/settings/{AlarmRules,AnomalyDetectors,Notifications}.tsx`, `features/settings/anomaly/*`, `features/analytics/anomaly/*`, `api/client.ts`, `ws/{client,useSocket}.ts`, `components/{Notice,Pagination,StatusChip}.tsx`, `lib/format.ts` |
| Simulator | `core/rule_engine.py`, `core/trap_engine.py`, `core/trap_definitions.py`, `core/device_state_store.py` (`_FORCED_COUPLINGS`, `_STORE_SIDE_COUPLINGS`), `api/routers/{faults,bacnet}.py`, `simulator/redfish_device.py` (EventService), `webui/src/components/TopologyCanvas/NodeContextMenu.tsx` |
| Design docs | 09 §3 (engine design), 11 (websocket), 18 (taxonomy), 25 (Jira), 28–33, 35 (anomaly), 17 (runbook) |
