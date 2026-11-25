# SpectraDCIM

A datacenter infrastructure management (DCIM) platform. It collects telemetry
from datacenter equipment over SNMP, gNMI, BACnet, Redfish and Modbus,
normalises it into one canonical model, and serves inventory, topology,
power, thermal, capacity, alarms, incidents and analytics for every site in
one place.

Its device plane today is the
[Datacenter Network Simulator](../DCIM/Datacenter_Network_Simulator), which
emulates two datacentres of about 700 devices. The architecture is built so
the same platform monitors real hardware without a rewrite: the simulator
speaks the protocols real equipment speaks, and nothing above the collector
knows the difference.

> **Not hardened for production.** A security review against the OWASP Top 10
> found open high-severity items, starting with a single shared admin login
> and no login throttling. Read
> [`docs/39-security-owasp-review.md`](docs/39-security-owasp-review.md)
> before exposing an instance to any network you do not control.

## What it does

| Area | In the product |
|---|---|
| Estate | Home (sites and rooms, alarm status), Thermal, Power, Capacity |
| Visualisation | Network map (devices and links), Floor map (2-D plan and 3-D room, rack and device views, thermal replay), World map (sites with weather and hazard overlays) |
| Assets | Inventory, estate tree, discovery queue, commissioning, maintenance windows, contracts, spare parts, reservations |
| Devices and racks | Device page (live readings, alarms, interfaces, history, edit, PDU outlet and server actions), rack page (elevation, power, findings) |
| Alarms | Rule engine with editable rules and overrides, seven-category taxonomy, SNMP traps with a polled backstop, acknowledgement, maintenance suppression |
| Incidents | Correlation of related alarms into incidents with a cause tier and an evidence trail |
| Analytics | Anomaly detection (data-quality, threshold, statistical and baseline detectors) with findings and feedback |
| Notifications | Email rules, Jira / Jira Service Management ticketing with inbound webhooks |
| Collection | A fleet of collectors with enrollment, mTLS, signed self-update, pools, poll profiles, an encrypted credential store, discovery ranges |
| Platform | System status page: pipeline health, conditions, episodes |

Protocols and what they cover:

| Protocol | Typical sources |
|---|---|
| SNMP v2c / v3, traps | Network devices, PDUs, UPS, environmental sensors |
| gNMI | Network devices (streaming telemetry) |
| Redfish | Server BMCs |
| BACnet/IP | Building management: chillers, CRAHs, pumps, valves, fire panels |
| Modbus/TCP | Electrical: meters, switchgear, generators, transformers |

## Architecture

```
Devices ──SNMP/gNMI/BACnet/Redfish/Modbus──▶ Go collectors (a fleet, one per network plane)
                                                  │ publish (msgpack)
                                                  ▼
                                          Redis Streams  telemetry.v1 / events.v1 / ...
                                                  │
                                                  ▼
                                          Python ingest workers ── the only DB writers
                                                  │              rules, alarms, incidents, anomalies
                          PostgreSQL + TimescaleDB │ Redis pub/sub
                                                  ▼
                                          FastAPI  ── REST + WebSocket
                                                  ▼
                                          React + TypeScript UI
```

Hard boundaries:

| Plane | Owns | Never does |
|---|---|---|
| Go collector | wire protocols, normalisation, endpoint health | touch the database, know what a rack is |
| Ingest worker | the only writes to Postgres/Timescale, rules, alarms | serve HTTP |
| FastAPI | REST, WebSocket, business logic | poll devices |
| React | presentation | compute KPIs |

Full design: [`docs/`](docs/). Start with [`docs/README.md`](docs/README.md),
which indexes every document; [`docs/37-alarm-and-incident-architecture.md`](docs/37-alarm-and-incident-architecture.md)
is the as-built description of the alarm and incident path, and
[`docs/17-operations-runbook.md`](docs/17-operations-runbook.md) is the
runbook.

## Repository layout

| Path | Contents |
|---|---|
| `contracts/` | the versioned contract: message schema, metric registry, protocol mappings, codegen |
| `collector/` | Go collector, its packaging (Docker, .deb, .rpm) and fleet configs |
| `backend/` | FastAPI app, ingest worker, alembic migrations, tests |
| `frontend/` | React + TypeScript + Vite UI |
| `deploy/` | docker compose for the datastores, environment templates, collector unit and proxy templates |
| `scripts/` | `dev.sh` (the stack runner), `setup.sh`, release publishing, mapping sync |
| `tools/` | load generator, chaos tools |
| `docs/` | design documentation, numbered |

## Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| Python | 3.11+ | backend |
| Go | 1.22+ | collector |
| Node | 20+ | frontend |
| Docker + Compose | recent | PostgreSQL/TimescaleDB and Redis |

The repository is private. Cloning and pulling need a GitHub login with
access to it; on a machine that only deploys, a fine-grained token with
read-only `Contents` on this one repository is enough.

## Quick start

The collectors must run where they can see the devices. In this deployment
the simulated device addresses are bound on an interface inside WSL, so a
collector started from Windows cannot reach them however it is configured.
Run the whole stack inside WSL and let it reach Docker on Windows: under
mirrored networking WSL reaches the published ports over 127.0.0.1.

```bash
# in WSL, on the WSL filesystem (NOT /mnt/c - DrvFs makes pip and npm crawl)
git clone https://github.com/hindora/spectraDCIM-platform.git ~/spectraDCIM-platform
cd ~/spectraDCIM-platform

cp deploy/.env.example deploy/.env    # then fill in every secret
make setup                            # venv, python deps, npm deps, collector build
make up                               # postgres + redis in Docker
make dev                              # api + ingest workers + collectors + ui
```

`deploy/.env` holds the database and Redis passwords, the JWT secret, the
collector token, the credential key and the admin login. None has a default,
and the stack refuses to start without them.

If the machine already holds data, `deploy/.env` must carry the **same**
`DCIM_CREDENTIAL_KEY` that encrypted the stored device credentials. A new key
cannot decrypt them.

Seed the inventory once the API is up and the simulator is running:

```bash
make seed     # or: python -m app.importer.cli --file <topology-export.json>
```

Then:

| What | Where |
|---|---|
| UI | <http://localhost:5173> |
| API docs | <http://localhost:8000/docs> |
| Health | <http://localhost:8000/api/v1/health> |
| Metrics | <http://localhost:8000/metrics> |

Sign in with `DCIM_ADMIN_USER` / `DCIM_ADMIN_PASSWORD` from `deploy/.env`.

### What `make dev` starts

`scripts/dev.sh` runs the API, the ingest workers, the collector fleet and
the Vite dev server as one process tree, and applies database migrations
first. Run it as an ordinary user, not root.

- **Two ingest workers** by default (`INGEST_WORKERS`). One worker has no
  headroom: after any restart it is behind and can never catch up.
- **Eight collectors**, one per config in `collector/configs/fleet/`: for
  each of two datacentres, the production, out-of-band and two building
  management planes.
- Run a subset with `./scripts/dev.sh api ingest`, or use `make dev-api`,
  `make dev-ingest`, `make dev-collector`, `make dev-ui`.

The simulator is a separate process with its own repository and its own
start procedure. The platform reads nothing until the simulator's protocol
servers are up.

## Make targets

| Target | Does |
|---|---|
| `make setup` | one-time: venv, Python deps, npm deps, collector build |
| `make up` / `make down` | PostgreSQL and Redis in Docker |
| `make dev` | the whole stack (inside WSL) |
| `make seed` | import inventory from the simulator |
| `make generate` | regenerate Go/Python/TS code from `contracts/` |
| `make check-generated` | fail if generated code is stale (CI gate) |
| `make test` | every gate: contracts, backend, collector, frontend |
| `make backend-test` | pytest |
| `make collector-test` | go test |
| `make frontend-build` | vite build |
| `make lint` | ruff + go vet + gofmt + tsc |

CI (`.github/workflows/ci.yml`) runs on every push to `main` and on pull
requests. Collector releases are built, signed and published by
`release.yml`, which runs on a version tag only.

## Status

Built and running against the simulator: all five protocols, the collector
fleet, the alarm engine with traps, incident correlation, anomaly detection,
the asset module, the estate pages, the three maps including the 3-D floor
view, Jira ticketing and email notifications.

Not done:

- **Security hardening.** See [`docs/39-security-owasp-review.md`](docs/39-security-owasp-review.md)
  for the findings and the ordered fix list.
- **A production deployment.** There is no production compose file, reverse
  proxy or TLS setup for the UI and API in this repository; `make dev` is a
  development stack.
- **User accounts.** There is one admin login, set in the environment. The
  viewer and operator roles are enforced on every route but cannot yet be
  assigned to anyone.
- **Real hardware.** Everything has been exercised against the simulator
  only. Jira ticketing has not been run against a live tenant.
- Later phases of anomaly detection and the ML/AI plan in
  [`docs/38-ml-and-ai-integration-plan.md`](docs/38-ml-and-ai-integration-plan.md).
