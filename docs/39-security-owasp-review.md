# 39. Security review against the OWASP Top 10, and the fix list

**Status:** findings, 2026-11-16. Nothing in this document has been fixed yet.
**Scope:** `backend/`, `frontend/`, `collector/`, `deploy/`, `.github/workflows/`, at commit `d944702`.
**Companion:** the simulator has its own review in the simulator repo, `docs/SECURITY_OWASP_REVIEW.md`.

## How to read this

The review was a code read against the OWASP Top 10 (2021). Nothing was run,
nothing was sent to a live service and no exploit was attempted.

Each finding carries a confidence:

| Mark | Meaning |
|---|---|
| **C** | Confirmed by reading the lines cited. |
| **D** | Reported by a delegated read of the collector or frontend; lines not re-read. Check before fixing. |
| **S** | Suspected. The pattern is there; whether it is exploitable was not established. |

Line numbers are as of `d944702` and will drift. Search for the function name if a line has moved.

Not covered: dependency CVE lookup (no audit tool was run), a live penetration
test, alembic migrations, the BACnet and Modbus codecs, most of
`collector/internal/app`, and any production reverse proxy or TLS setup, since
none exists in the repo.

## Verdict by category

| # | Category | Verdict | The gap in one line |
|---|---|---|---|
| A01 | Broken access control | Partial | Roles are enforced on every write, but only `admin` is ever issued. |
| A02 | Cryptographic failures | Partial | The admin password is compared in plaintext. |
| A03 | Injection | OK | No SQL injection found in 202 dynamic SQL calls. |
| A04 | Insecure design | Weak | Login has no rate limit or lockout. |
| A05 | Security misconfiguration | Weak | No security headers; `/docs` always on; `/ready` leaks error text. |
| A06 | Vulnerable components | Partial | Backend has no lockfile; collector targets Go 1.22. |
| A07 | Authentication failures | Weak | One shared admin account; no logout or revocation. |
| A08 | Integrity failures | Partial | Release upload is accepted when no trusted keys are configured. |
| A09 | Logging and monitoring | Partial | The audit log is written but cannot be read from the application. |
| A10 | SSRF | Partial | Jira base URL and SMTP host accept internal addresses. |

## Fix list, in order of risk

Work top to bottom. Each item names the findings it closes; the detail for
each finding is in the sections below.

### P1. Do first

- [ ] **F1. A real user store.** Replace the single environment-password login with a user table: argon2id or bcrypt hashes, one account per person, a role per account. Closes A02-1, A07-1, A01-1.
- [ ] **F2. Login throttling and lockout.** Per-account and per-source-IP counters in Redis, exponential backoff, an audit row on lockout. Fix the non-ASCII password 500 in the same change. Closes A04-1, A07-2, A07-5.
- [ ] **F3. Stop shipping the dev collector config.** The image and the .deb/.rpm must install a minimal `collector.yaml`: no credentials, discovery off, an `https://` base URL, plaintext refused. Closes A05-4.

### P2. Next

- [ ] **F4. Token revocation and logout.** Add a `jti` claim, a Redis denylist checked in `current_principal`, and `POST /logout`. Closes A07-3.
- [ ] **F5. Security headers and a CSP.** HSTS, `Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`. Set them in the backend middleware and in whatever serves the built UI. Closes A05-3, and reduces A07-4.
- [ ] **F6. Collector transport.** Refuse a non-https platform URL outside development, pin the platform CA at enrollment, check the returned certificate against the CSR, set a TLS minimum version. Closes A02-2, A08-3.
- [ ] **F7. Retire the fleet-wide collector token.** Per-collector tokens already exist; stop accepting the unscoped one. Closes A01-3.
- [ ] **F8. Redfish discovery.** Verify TLS by default, and never offer stored credentials to a host that has not been matched to a known device or approved range. Closes A02-3.

### P3. Then

- [ ] **F9. Release integrity.** Sign a manifest of version and digest rather than the digest alone; make the collector refuse a version lower than the one installed; make the platform refuse an upload when `release_trusted_keys` is empty. Closes A04-3, A08-1, A08-2.
- [ ] **F10. Outbound request limits.** Block private, link-local and metadata ranges for the Jira base URL and the SMTP host unless an explicit allow-list says otherwise; restrict absolute URLs in the Jira client to the configured site host and `api.atlassian.com`; replace the `http://localhost` prefix test with a parsed-host comparison. Closes A10-1, A10-2, A10-3, A02-5.
- [ ] **F11. Edge hardening.** Gate `/docs` and `/openapi.json` by environment; return a fixed string from `/ready` and log the detail; cap upload sizes; drop production source maps. Closes A05-1, A05-2, A04-2, A05-5.
- [ ] **F12. Dependencies.** Add a hashed lockfile for the backend, remove `passlib` if F1 does not use it, move the collector to a supported Go release, pin base images by digest and GitHub Actions by SHA. Then run `pip-audit`, `npm audit` and `govulncheck` and triage the output. Closes A06-1 to A06-5, A08-5.
- [ ] **F13. Audit log.** Add a read endpoint and a page for the audit log; add audit rows to the write routes that lack them; record the client address from the forwarded header when behind a trusted proxy; count rejected tokens. Closes A09-1 to A09-4.
- [ ] **F14. Site scoping.** Decide whether accounts are scoped to sites. If yes, add the scope to `Principal` and to every estate query. Closes A01-2, A01-4.

### P4. Small and latent

- [ ] **F15.** CSV formula-injection guard on the server-side export and the one frontend builder that lacks it. Closes A03-3.
- [ ] **F16.** Validate the GDACS link scheme before rendering it as `href`. Closes A03-4.
- [ ] **F17.** Escape or validate `project_key` and the label prefix in JQL. Closes A03-5.
- [ ] **F18.** Reject a Redfish `@odata.id` that is not a relative path on the same host. Closes A03-6.
- [ ] **F19.** Delete the unused `phase_imbalance(scope_sql)` parameter and add a column whitelist inside the four dynamic `SET` updaters. Closes A03-1, A03-2.
- [ ] **F20.** Prune the trap rate-limit map; authenticate the Redfish event receiver; require sealed credentials; read the enrollment token from a file or the environment. Closes A04-4, A04-5, A08-4, A07-7.
- [ ] **F21.** Remove `collector/snmpprobe.exe` and `_patch3.py` from git. Closes A08-6.

## Findings

### A01 Broken access control

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A01-1 | High | C | `/login` only ever issues `role="admin"` for one environment-defined user, so the viewer and operator roles cannot be reached and role checks never refuse anyone. | `backend/app/api/v1/misc.py:34-63` |
| A01-2 | Medium | C | No per-site or tenant scoping. `Principal` carries a username and a role only, so any token reads and edits the whole estate. | `backend/app/core/security.py:141-163` |
| A01-3 | Medium | C | The fleet-wide collector token is still accepted and can fetch any collector's decrypted device credentials. It is logged as unscoped, but allowed. | `security.py:242-244,463-464`; `api/v1/collector.py:266,300-305` |
| A01-4 | Low | C | WebSocket topics have no authorisation: any ticket holder subscribes to any topic. | `api/v1/ws.py:97-99`; `websocket/hub.py:95-103` |
| A01-5 | Low | C | nginx uses `ssl_verify_client optional`, so mTLS enforcement lives entirely in the backend. | `deploy/collector-nginx.conf.template:52,58-75` |

Unauthenticated routes, complete list: `POST /login`, `GET /instance`,
`GET /health`, `GET /ready`, `GET /collector/trust-chain`,
`POST /collector/enroll` (one-time token),
`POST /integrations/jira/webhook/{token}` (HMAC), `WS /ws` (ticket),
`GET /metrics`, `/docs`, `/openapi.json`.

Already right: all 122 mutating user routes carry `require_role` (45 admin, 75
operator). Credentials, collectors, releases, integrations, SMTP and alarm
rules are admin-only. Collector tokens are derived per collector with
generation revocation. CORS is an explicit origin list.

### A02 Cryptographic failures

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A02-1 | High | C | No password hashing. Login compares the submitted password to plaintext `DCIM_ADMIN_PASSWORD`. `passlib[bcrypt]` is declared but never imported. | `misc.py:41-46`; `backend/pyproject.toml` |
| A02-2 | Medium | C | The collector's platform client has no CA pinning, no minimum TLS version and no https enforcement; the default base URL is `http://127.0.0.1:8000`. Tokens and unsealed assignments travel in clear if left so. | `collector/internal/mtls/mtls.go:84-94`; `internal/config/config.go:390` |
| A02-3 | Medium | C | The Redfish discovery sweep sets `InsecureSkipVerify: true` unconditionally, then offers every configured Basic credential to any host that answers a service root. Opt-in feature. | `collector/internal/discovery/redfish.go:94` |
| A02-4 | Medium | C | The intermediate CA private key is serialised with `NoEncryption()`. Whether it is wrapped before insert into `certificate_authority.key_enc` was not traced. Trace it. | `backend/app/services/ca.py:16,73-77` |
| A02-5 | Low | C | `check_base_url` allows plain HTTP for any host starting with `http://localhost`, which includes `http://localhost.evil.tld`. | `backend/app/services/integrations.py:114` |
| A02-6 | Low | D | SNMPv3 accepts MD5/DES and noAuthNoPriv; discovery falls back to community `public`. Partly a device-compatibility requirement: make it a per-pool policy rather than removing it. | `collector/.../usm.go:39-102`; `config.go:279-282` |

Already right: device, Jira, webhook and SMTP secrets are AES-256-GCM encrypted
at rest with a key from the environment and a key ring for rotation. No secret
has a default in `config.py`. `deploy/.env` is gitignored and was never
committed. No `verify=False` in the backend. SMTP refuses a login over a plain
connection. The Jira client does not follow redirects.

### A03 Injection

No SQL injection was found. An AST pass over 235 files found 202 non-literal
SQL calls; each interpolation traced to a constant, a whitelist lookup or a
pydantic model with `extra=forbid`.

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A03-1 | Low | C | `phase_imbalance(scope_sql: str)` interpolates a raw SQL fragment. No callers today. | `repositories/power.py:101-121` |
| A03-2 | Low | D | Four dynamic `SET {k} = :{k}` updaters rely only on the caller's validation. | `repositories/tags.py:56`, `contracts.py:125`, `alarms.py:72`, `notifications/rules.py:216` |
| A03-3 | Low | C | The server-side CSV export has no formula-injection guard on name, serial, vendor or model. The frontend helper does guard, except one builder. | `api/v1/bulk.py:281-298`; `frontend/src/features/home/AlarmPanel.tsx:538-554` |
| A03-4 | Low | C | The GDACS feed URL is rendered as `href` unvalidated; a `javascript:` URL would run on click. | `backend/app/services/hazards.py:172`; `frontend/src/features/world/WorldMap.tsx:733` |
| A03-5 | Low | S | Jira JQL is built by string interpolation of `project_key` and the label prefix. | `integrations/jira/target.py:532-534` |
| A03-6 | Low | S | A device-supplied Redfish `@odata.id` is appended to the URL unchecked, which could send credentials to another host. | `collector/internal/adapters/redfish/redfish.go:290-299` |

Already right: no `subprocess`, `os.system`, `pickle`, `yaml.load`, `eval` or
template engine in the backend. No `dangerouslySetInnerHTML` or `innerHTML` in
the frontend. Collector device writes are allow-listed.

### A04 Insecure design

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A04-1 | High | C | Login has no rate limit, lockout or backoff. | `misc.py:37-63` |
| A04-2 | Medium | C | Uploads are read fully into memory with no size cap: CSV import (operator) and release artefact (admin). | `bulk.py:340`; `releases.py:72` |
| A04-3 | Medium | C | Self-update signs only the artefact SHA-256. The version is unsigned, so a compromised platform can replay any older signed build. | `collector/internal/update/update.go:130` |
| A04-4 | Medium | D | The trap rate-limit map keyed by UDP source IP is never pruned; a spoofed-source flood grows memory. | `collector/.../snmp/traps.go:454-473` |
| A04-5 | Medium | D | The Redfish event receiver is unauthenticated and attributes events by a body field. Off by default. | `collector/.../redfish/events.go:135-233` |
| A04-6 | Low | C | The Jira webhook has no timestamp or nonce; replay is stopped only by body-hash dedup. | `api/v1/webhooks.py:88-92` |

Already right: device actions take a typed confirmation and a reason and are
audited. CSV import is two-phase with a digest. Every `limit` parameter is
bounded. The webhook body is capped at 1 MB.

### A05 Security misconfiguration

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A05-1 | Medium | C | Unauthenticated `/ready` returns raw exception text from the database and Redis. | `misc.py:181,189,225,249` |
| A05-2 | Medium | C | `/docs` and `/openapi.json` are always on. | `main.py:85-86` |
| A05-3 | Medium | C | No security headers anywhere: no HSTS, CSP, `X-Frame-Options` or `nosniff` in the backend, the frontend or the nginx template. | — |
| A05-4 | Medium | C | The Docker image and the .deb/.rpm install the dev `collector.yaml` as `/etc/dcim/collector.yaml`. It carries a hard-coded simulator BMC credential (tracked in git), Redfish discovery on, plaintext allowed and an http base URL. | `collector/Dockerfile:34`; `collector/packaging/nfpm.yaml:30-31` |
| A05-5 | Low | C | Production builds ship source maps. | `frontend/vite.config.ts:48` |
| A05-6 | Low | D | Collector metrics and health listeners bind `0.0.0.0:9100/9101` with no auth. | `config.go:485-486` |

Development-only, not a finding against a shipped build: compose publishes
5432, 6379 and 8000 on all interfaces; `dev.sh` binds `0.0.0.0`; the compose
`ui` service runs the Vite dev server. **There is no production compose or
reverse-proxy configuration for the UI and API in the repo. One has to be
written before any deployment outside a lab**, and that is where TLS and the
security headers belong.

Already right: the 500 handler returns a generic body. The backend image and
the collector unit run non-root. No default admin password: login returns 503
if it is unset.

### A06 Vulnerable and outdated components

CVE status is unverified for everything below.

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A06-1 | Medium | C | The backend has no lockfile and every dependency is a `>=` floor. Builds are not reproducible. | `backend/pyproject.toml` |
| A06-2 | Medium | D | The collector targets Go 1.22, which is out of upstream support. | `collector/go.mod:3`; `Dockerfile:5` |
| A06-3 | Low | D | The frontend is a major version behind on Vite, React, react-router and three. The lockfile pins them. | `frontend/package.json` |
| A06-4 | Low | C | `passlib` is an unused, long-unmaintained dependency. | `backend/pyproject.toml` |
| A06-5 | Low | C | Base images are pinned by tag, not by digest. | Dockerfiles |

### A07 Identification and authentication failures

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A07-1 | High | C | A single shared admin account. No user table, no MFA, no password policy. | `misc.py:31-34` |
| A07-2 | High | C | No brute-force protection. Same as A04-1. | `misc.py:37-63` |
| A07-3 | Medium | C | No logout, revocation or refresh on the server. A stolen token is valid for 60 minutes; rotating the JWT secret is the only kill switch. | `security.py:122-136`; `frontend/src/App.tsx` |
| A07-4 | Medium | C | The JWT sits in `localStorage` under `dcim.token`, with no CSP. Any script injection reads it. | `frontend/src/api/client.ts:6-10` |
| A07-5 | Low | C | `hmac.compare_digest(str, str)` raises on a non-ASCII password: a 500 with no audit row. | `misc.py:46` |
| A07-6 | Low | C | Enrollment errors distinguish used, expired and unknown tokens to an unauthenticated caller. The token is 256-bit, so the impact is negligible. | `api/v1/collector.py:105-111` |
| A07-7 | Low | D | The enrollment token is passed as `--token` on the command line, visible in `ps`. | `collector/cmd/collector/main.go:131` |

Already right: HS256 is pinned in the decode call and the secret is required
from the environment. Login returns the same message for a bad user and a bad
password. The WebSocket ticket is 256-bit, lives 60 s and is single-use.
Enrollment tokens are hashed at rest, single-use, 24 h. mTLS failure never
falls back to the bearer token.

### A08 Software and data integrity failures

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A08-1 | Medium | C | Platform-side release verification is fail-open: with `release_trusted_keys` empty (the default), any admin upload is accepted and offered. Collectors still verify. | `config.py:144`; `releases.py:76-82` |
| A08-2 | Medium | C | No downgrade protection in self-update. Same as A04-3. | `collector/internal/update/update.go:130` |
| A08-3 | Medium | D | The collector never pins the platform CA at enrollment and does not check the returned certificate against its CSR. | `collector/internal/mtls/mtls.go:185,246` |
| A08-4 | Low | D | A sealed credential is not required: plaintext assignment data is accepted when `Sealed` is empty. | `collector/internal/assign/assign.go:284-286` |
| A08-5 | Low | C | GitHub Actions are pinned to major tags, not SHAs, in a release job that holds write permissions. | `.github/workflows/release.yml:16-19` |
| A08-6 | Low | C | A binary (`collector/snmpprobe.exe`) and a one-off patch script (`_patch3.py`) are tracked in git. | repo root, `collector/` |

Already right: the collector verifies SHA-256 and Ed25519 before staging and
fails closed on an empty or unknown key. The signing key stays off the
platform. Release images are cosign-signed. The Jira webhook uses HMAC-SHA256
with a constant-time compare.

### A09 Logging and monitoring failures

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A09-1 | Medium | C | No API route reads the audit log. It is written but only reachable by SQL. | `backend/app/api/v1/` |
| A09-2 | Low | C | Some mutating routes write no audit row: about ten writes in contracts (suppliers, tags, contract patch and delete), and by the same pattern inventory parts and stores, and twin placement. | `api/v1/contracts.py`; `api/v1/infrastructure.py:191,214` |
| A09-3 | Low | C | `audit.client_of` records `request.client.host`, which behind a proxy is the proxy's address. | `core/audit.py:121-135` |
| A09-4 | Low | C | Use of an invalid or expired JWT is not audited or counted. | `core/security.py` |

Already right: login success and failure are both audited with address and
user agent. Every credential handout is audited. One redaction predicate
covers both logs and audit rows. The access log records the path only. Audit
writes share the transaction with the change.

### A10 Server-side request forgery

| ID | Sev | Conf | Finding | Where |
|---|---|---|---|---|
| A10-1 | Medium | C | The Jira base URL (admin) has no private-range or metadata-address blocking; the integration test then calls it from the backend with stored credentials. | `services/integrations.py:110-125`; `api/v1/integrations.py:254` |
| A10-2 | Medium | C | The Jira client uses any absolute URL it is handed and attaches the auth header, so a hostile or spoofed Jira response can receive the credential. | `integrations/jira/client.py:116-117` |
| A10-3 | Low | C | The SMTP host and port (admin) accept any host; the test send is a port probe of internal addresses. | `notifications/smtp.py:140`; `api/v1/notifications.py:91` |
| A10-4 | Low | D | Vault `ref` paths from the platform are concatenated unsanitised. | `collector/internal/vault/hashicorp.go:75` |

By design: discovery ranges direct collectors to sweep arbitrary CIDRs. That
is the feature; it is operator-gated.

## Before fixing

1. Re-read the cited lines. The code has moved since.
2. For anything marked **D** or **S**, establish it first.
3. Run `pip-audit`, `npm audit` and `govulncheck` once and add what they find to this list.
4. Tick the box here when a fix lands, with the commit hash beside it.
