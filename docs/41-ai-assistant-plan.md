# 41 — AI assistant: chat on the incident page, with a configurable model

Status: **partly built, as of 2026-12-01.** Built and live: phase 1 (Settings > AI
providers), phase 2 without streaming (summary, lookups, checker,
conversations, the Assistant tab on the incident page and its narrow-screen
sheet, usage meter, the replay quality test - built, never run on a real
model), phase 3 (acknowledge, ticket and closing note as confirm cards), and
phase 4 (outlet and server-power actions as confirm cards: off until an
administrator turns them on in Settings, the device page's own preview, the
device's name typed, five minutes between actions on one device; the switch
is instance-wide, not per site, because users have no site). Not built:
streaming, per-site limits, phases 5 and 6. Written 2026-11-30 against platform `f4eac44`.

This plan adds a chat assistant, backed by a language model (LLM), to the
DCIM. It also adds a Settings module where an administrator configures which
model the assistant uses, including one hosted on site.

Reading order: §1 what it is. §2 what changes in earlier decisions. §3 the
architecture. §4 the provider settings module. §5 the chat. §6 actions. §7
safety. §8 data leaving the site. §9 what the audit found. §10 build order.
§11 decisions that are yours. §12 what is deliberately not built. §13 UI and
UX design. §14 the build plan, phase by phase.

---

## 1. What it is

A chat box on the incident page. The operator asks questions in plain words.
The assistant reads DCIM data to answer, and shows where each fact came from.
It can also suggest an action, such as creating a ticket. **It never carries
an action out. Only the operator's click does.**

Which model answers is not written into the code. An administrator adds one or
more providers in Settings, tests them, and makes one active. With none
active, the assistant is off and the DCIM works exactly as it does today.

---

## 2. What this changes in earlier decisions

Doc 38 §13 lists two things as deliberately not built:

| Doc 38 exclusion | This plan |
|---|---|
| Free-form chat over telemetry | Reversed, in a bounded form: chat is tied to one incident, and every claim must cite a source. |
| LLM in acknowledgement or any device command | Still true in the sense that matters: the model proposes, a person executes through the existing API. |

Unchanged from doc 38: the model is not in detection, severity, correlation,
suppression or clearing.

Doc 38 says this is "enforced by an import test". **No such test exists.**
This plan adds it (§7).

Everything else in doc 38 stands as written: analytics at scale, operator
fields on the incident record, cause scoring, forecast and cohort detectors,
fleet-learned failure models. This plan replaces only its explainer (§9) and
the two exclusions above.

The explainer settings in the environment (`DCIM_ANOMALY_EXPLAINER*`) are
replaced by the Settings module in §4.

---

## 3. Architecture

```
Operator asks
     |
     v
Chat service ---- checks who is asking and what they may see
     |
     v
Model (chosen in Settings) ---- reads a short incident summary
     |
     +-- needs data ----> Read tools ----> answer, with sources
     |
     +-- wants action --> Confirm card --> operator clicks
                                                |
                                                v
                                      existing DCIM API
                                                |
                                                v
                                        result, logged
```

| Part | Job | LLM or plain code |
|---|---|---|
| Chat box | Ask, read answers, click confirm | Code |
| Chat service | Checks the user, runs the conversation | Code |
| Provider settings | Which model, where, with which key | Code |
| Incident summary | Short, ready-made; every fact has an id | Code |
| Read tools | Fetch alarms, readings, impact, history | Code |
| Model | Understands the question, writes the answer | **LLM** |
| Checker | Rejects any claim without a source id | Code |
| Confirm card | The only way an action happens | Code |
| Log | Every question, lookup, proposal and action | Code |

Five rules:

1. The model never acts. It only proposes.
2. The operator's own login decides what is allowed.
3. Every answer shows its sources and how old the data is.
4. Live state comes from the DCIM, never from the model's memory or documents.
5. The DCIM works fully with the assistant off.

---

## 4. The provider settings module

**Settings → AI providers.** Admin only. Every change is audited.

### 4.1 What an administrator can do

| Action | Detail |
|---|---|
| Add a provider | Type, name, model, address, API key, timeout |
| Test it | One small request; shows pass or fail, the reason, and how long it took |
| List its models | Asks the provider what the key can use |
| Make it active | Only allowed after a passing test of the current settings |
| Turn the assistant off | No provider active |
| Edit, delete | Editing the address, model or key clears the test and takes the provider out of use until it passes again |

### 4.2 Provider types

| Type | Reaches | Key | Data leaves the site |
|---|---|---|---|
| Anthropic Claude | Anthropic's API | Required | Yes |
| OpenAI | OpenAI's API | Required | Yes |
| Google Gemini | Gemini's OpenAI-compatible API | Required | Yes |
| Self-hosted or other | Any server that speaks the OpenAI chat API: Ollama, vLLM, llama.cpp, LM Studio, or a gateway | Optional | Declared by the admin ("runs on our own servers") |

Claude is called through Anthropic's official SDK. The others are called over
plain HTTP, which the backend already has a library for. One new dependency.

### 4.3 What is stored

One table, `llm_provider`: name, type, address, model, the key (encrypted with
the same key that seals device credentials), a four-character hint of the key,
the on-site flag, timeout, whether it is active, and the last test result.

At most one row can be active; the database enforces it.

### 4.4 Rules for the address and key

The address is a URL the server calls with a secret attached, so it is checked:

- `http` or `https` only; no user name or password in it.
- A vendor's API must be `https`.
- A key is sent over plain `http` only to this machine or a private address.
- Never the cloud-metadata address range.
- Redirects are not followed.

Private addresses are allowed on purpose: a self-hosted model sits on one.

The key is write-only. The API returns only "saved" and the last four
characters.

### 4.5 API

| Method | Path | Who |
|---|---|---|
| GET | `/settings/llm/status` | Any user: is the assistant on, which model, does data leave the site |
| GET | `/settings/llm/kinds` | Admin: the provider types and their defaults |
| GET, POST | `/settings/llm/providers` | Admin |
| PATCH, DELETE | `/settings/llm/providers/{id}` | Admin |
| POST | `/settings/llm/providers/{id}/test` | Admin |
| POST | `/settings/llm/models` | Admin: the models for a form's type, address and key, saved or not |
| POST | `/settings/llm/providers/{id}/activate` | Admin |
| POST | `/settings/llm/deactivate` | Admin |

### 4.6 The settings page

A table of providers (name, type, model, where data goes, last test, in use)
and one form to add or edit. Built from the existing settings page components.
A line under the form says plainly where questions and incident data are sent.

### 4.7 A limit to state honestly

Models differ. A provider that passes the connection test can still be poor at
using tools or citing sources. So "tested" has two levels:

- **Connection test** (this module): it answers.
- **Quality test** (§5.6): it answers well enough, measured on past incidents.

A small local model may pass the first and fail the second.

---

## 5. The chat

### 5.1 Where

The incident page first. The alarm and device pages later, the same way.
No global chat.

### 5.2 Context

The browser sends only the incident id. The backend checks the user may see
that incident and builds everything else itself. Nothing the browser sends is
trusted.

### 5.3 The incident summary

Measured on Faber: the 650-alarm incident is **460 KB**. It cannot be sent
whole. So code builds a fixed-size summary whenever the incident changes:

- cause, failed machines, state, times;
- counts by room, tier, alarm type;
- a few example alarms per group (earliest, worst, one per room);
- impact per room (hottest intake, time above 27 °C);
- timeline phases;
- response guidance;
- the age of the telemetry.

Every item carries an id (`A12`, `S3`, `T7`). The summary has a hard size
limit however large the incident is.

### 5.4 Read tools

A short fixed list. The model can call only these.

| Tool | Returns |
|---|---|
| `get_incident_summary` | The summary above |
| `list_alarms` | A filtered, paged slice of the incident's alarms |
| `get_alarm` | One alarm in detail |
| `get_device` | One device: state, location, what feeds it |
| `get_readings` | Min, max, trend and last value for one metric over a window |
| `get_room_impact` | Hottest intake per room across the incident |
| `get_similar_incidents` | Earlier incidents with the same cause, and their closing notes |
| `get_data_age` | How far behind live the platform is right now |

Each tool runs with the operator's own permissions and returns ids with its
data. None returns credentials; they use the same safe views the API uses.

### 5.5 Answers

- Each statement cites ids. The page shows them as links.
- "Confirmed" only when the correlator says so. Anything else is labelled a
  hypothesis, with what would confirm it.
- The age of the data is printed under the answer.
- A **checker** in plain code rejects any answer that cites an id that was
  not in what the model was given. A rejected answer is retried once, then
  replaced by "I could not answer that from the data."
- A "sources" drawer shows exactly what the model saw.
- Three or four suggested questions per page, as buttons.

### 5.6 Quality test

A replay set: past incidents with known causes (about 30 exist from simulator
runs). Every prompt change and every new provider is run against it before it
is offered to operators. The simulator has artefacts, such as capping intake
at 45 °C, so this is a floor, not proof.

### 5.7 Conversations

- One conversation per incident per user. It does not follow the operator to
  another incident.
- Stored in full (the model's complete replies, tool calls and results), not
  as text only.
- The conversation is part of the incident's record.

### 5.8 Tables

| Table | Holds |
|---|---|
| `llm_provider` | §4.3 |
| `ai_conversation` | Incident, user, provider and model used, started, last used |
| `ai_message` | Each turn, in full |
| `ai_tool_call` | Each lookup: tool, input, result size, time taken |
| `ai_action_proposal` | §6 |

---

## 6. Actions

The model has action tools, but calling one only creates a **proposal**. The
chat shows a confirm card. The operator's click calls the existing API with
the operator's own login.

### 6.1 Tiers

| Tier | Examples | Gate |
|---|---|---|
| Read-only | Every tool in §5.4 | None |
| Low risk | Create ticket, acknowledge, draft closing note | One-click confirm |
| Disruptive | Switch outlet, restart server | Existing preview plus the device name typed by the operator |
| Control | Change a setpoint | Same, plus hard limits in code, read-back, admin only |

### 6.2 States

Proposed → confirmed → in progress → **succeeded / failed / unverified**.

The assistant never says an action succeeded unless the backend confirms it.
Ticket creation is queued, so its honest result is "requested", then the
ticket number when it arrives.

### 6.3 Rules

- A proposal expires after a few minutes and works once.
- A role too low for an action is never offered it.
- A stale proposal (the alarm cleared meanwhile) shows the API's refusal plainly.
- No bulk actions in the first release ("acknowledge all" is refused).
- The audit row records the operator, with "suggested by assistant" attached.

### 6.4 What does not exist yet

These need building as ordinary product features before the assistant can
offer them:

| Wanted | Today |
|---|---|
| Change a setpoint | No write path to chillers or CRAHs |
| Assign an incident | No teams or assignment |
| Comment on an incident | Only a closing note |
| Ticket for an incident | Tickets attach to an alarm (the lead alarm's ticket serves) |
| Search procedures and manuals | No document store |

---

## 7. Safety

| Risk | Defence |
|---|---|
| Confident wrong answers | Source ids, the checker, the quality test |
| Planted instructions in data (device names, alarm text, operator notes, later tickets and manuals) | No action without a human click; tools limited to the operator's permissions |
| The model acting on its own | It holds no credentials and has no write path |
| Stale data read as current | Data age on every answer |
| Load during a flood | Answers come from the ready-made summary; per-user and per-site request limits |
| Model unreachable, slow, or declines | The page works without it; a plain message, never a guess |
| Cost | Per-user and per-site budgets, visible to admins |
| Key theft | Encrypted at rest, write-only, never logged |

**The import test.** A test that fails if any alarm, severity, correlation,
acknowledgement or clearing module imports the assistant. Doc 38 promised it.

---

## 8. Data leaving the site

With a vendor's API, whatever the assistant looks up is sent to that company:
site, room and device names, alarm text, readings, topology, operator notes
and the question. Passwords and device credentials are never sent.

Published terms, checked 2026-11-30 (the signed contract is what binds):

| | Used to train their models | Kept |
|---|---|---|
| Claude, paid API | No, by default | Not by default, except some models that require 30 days; zero retention on request |
| Gemini, paid tier | No | Briefly, for safety and legal reasons |
| Gemini, free tier | **Yes**, and people may read it | Yes |

Controls in this plan:

1. The Settings page says, per provider, whether data leaves the site.
2. A self-hosted provider keeps everything on site.
3. Aliases (later): real site, room and device names replaced by stand-ins
   before sending, and swapped back in the answer.
4. A per-site switch (later): a site can forbid a provider that leaves the site.

Never use a free tier or a consumer chat product for this.

---

## 9. What the audit found

Checked against the code and against Faber on 2026-11-30.

| Finding | Consequence |
|---|---|
| The largest incident is 460 KB of JSON | Fixed-size summary (§5.3) |
| Users have a name and a role only; no per-site access | Fine for one tenant; a gap for multi-site customers |
| Login lasts 60 minutes, with no refresh found | Proposals expire; a clean "log in again" path |
| No rate limiting on the API | The chat needs its own limits |
| Ticket creation is queued | The "unverified" state (§6.2) |
| Tickets attach to alarms, not incidents | §6.4 |
| Doc 38's import test does not exist | §7 |
| The API description is 385 KB | The model gets the short tool list, never the whole API |
| Faber can reach the model API | A cloud provider works there today |
| The platform already reports telemetry age | `get_data_age` is a thin wrapper |

Not measured: real token counts (estimated from bytes), and how any model
performs on this data.

---

## 10. Build order

| Phase | What | Depends on |
|---|---|---|
| **1. Provider settings** | §4 complete: table, API, settings page, connection test, the import test | Nothing |
| **2. Read-only chat** | Incident summary, read tools, chat box, checker, conversations, quality test, limits | Phase 1 |
| **3. Low-risk actions** | Ticket, acknowledge, closing note, through confirm cards | Phase 2 |
| **4. Disruptive actions** | Outlet and server actions through the existing preview | Phase 3 |
| **5. Reports** | Shift handover, post-incident review draft | Phase 2 |
| **6. Setpoints** | Only after the DCIM can change a setpoint by hand | A separate product feature |

Phase 1 is useful by itself and has no model risk: it only proves a provider
can be reached.

Each phase ships behind "no provider active", so nothing changes for a site
that does not turn it on.

---

## 11. Decisions for you

1. **Reverse the two doc 38 exclusions** as described in §2.
2. **Which provider first** for development and the quality test.
3. **Does any customer forbid data leaving the site?** That decides how early
   aliases and the per-site switch are needed.
4. **Hardware for a self-hosted model.** Faber cannot run one.
5. **Who may use the chat:** every operator, or a named group at first.
6. **Is the conversation part of the incident record** that other operators
   can read, or private to the person who asked?

---

## 12. Deliberately not built

| Item | Reason |
|---|---|
| The model executing anything | The core rule (§3) |
| Global chat on every page | Unbounded scope; start where the data is richest |
| Several cooperating agents | One assistant with tools does the same job with less to go wrong |
| A vector database | No documents exist yet; text search first |
| A second-person approval workflow | The operator's own confirmation is the gate; revisit for setpoints |
| Bulk actions by chat | Too easy to bury a real alarm |
| Automatic investigation of every incident | Cost and noise; on request only |
| Acting without an operator | Not accepted practice for this kind of system |

---

## 13. UI and UX design

Everything here uses what the product already has: the settings page
components (`fieldset.proto`, `.form-grid`, `.table-frame`), `Notice` for
messages, `.dv-card` for cards, the colour tokens, and the action buttons the
alarm detail uses. No new visual style is introduced.

Wording rules, used throughout: sentence case; a button says what it does
("Test connection", not "Submit"); an action keeps one name from button to
result ("Make active" → "In use"); an error says what happened and what to
do, without apology.

### 13.1 Settings → AI providers

The left-hand settings list gains one entry, **AI providers**, after
Notifications.

```
AI providers
The language model the assistant uses. One provider is in use at a time.

[ i ]  The assistant is on. It uses "Claude production" (claude-opus-5-5).
       Questions and the incident data used to answer them are sent to
       Anthropic.                                    [ Turn assistant off ]

+-- Providers -------------------------------------------------------------+
| NAME               TYPE         MODEL            DATA         LAST TEST   |
| Claude production  Anthropic    claude-opus-5-5  Leaves site  Passed 2m   |
|                                                  In use     [Test] [Edit] |
| Hall GPU server    Self-hosted  llama3.1:70b     Stays on     Failed 1h   |
|                                                  site         timed out   |
|                                             [Make active] [Test] [Edit]   |
| Gemini trial       Gemini       gemini-...       Leaves site  Not tested  |
|                                                             [Test] [Edit] |
+---------------------------------------------------------------------------+
                                                         [ Add a provider ]
```

The banner has three forms:

| State | Tone | Text |
|---|---|---|
| None configured | info | "The assistant is off. Add a provider and make it active to turn it on." |
| Configured, none in use | info | "The assistant is off. No provider is in use." |
| One in use | ok, or warn when data leaves the site | As drawn above. A self-hosted one reads "Nothing is sent outside your network." |

Table columns:

| Column | Content |
|---|---|
| Name | The admin's name for it |
| Type | Anthropic, OpenAI, Gemini, Self-hosted |
| Model | In monospace |
| Data | "Leaves site" or "Stays on site". Words, not colour alone |
| Last test | "Passed 2 min ago · 840 ms", "Failed 1 h ago" with the reason under it, or "Not tested" |
| Use | "In use", or a **Make active** button. The button is disabled until the last test passed, and its tooltip says why |

**The form** opens under the table, as the Credentials page does.

```
+-- Add a provider --------------------------------------------------------+
| Type       [ Anthropic Claude              v ]                            |
|            Claude through Anthropic's API.                                |
| Name       [ Claude production               ]                            |
| Model      [ claude-opus-5-5               v ]   [ List models ]          |
| API key    [ ****************                ]                            |
|            Saved, ends ...x4Qa. Leave empty to keep it.                   |
| Address    [                                 ]                            |
|            Leave empty unless requests go through a gateway.              |
| Timeout    [ 60 ] seconds                                                 |
|                                                                           |
| [!] Questions and the incident data used to answer them will be sent to   |
|     Anthropic.                                                            |
|                                                                           |
| [ Save ]  [ Cancel ]                                                      |
+---------------------------------------------------------------------------+
```

Fields by type:

| Field | Anthropic | OpenAI | Gemini | Self-hosted |
|---|---|---|---|---|
| Model | Suggestions offered | Type it, or List models | Type it, or List models | Type it, or List models |
| API key | Required | Required | Required | Optional |
| Address | Optional (gateway) | Prefilled | Prefilled | **Required**, with the example `http://10.0.0.5:11434/v1` |
| "Runs on our own servers" | Hidden | Hidden | Hidden | Checkbox |
| Extra note | none | none | "Use a paid key: Google uses free-tier requests to improve its products." | "Usually ends in /v1." |

Behaviour:

- **Type** can be chosen only when adding. On edit it is shown, not editable.
- **Save** validates on the server and shows the server's sentence beside
  the form on failure.
- After a save that changed the address, model or key: "Saved. Test it
  before it can be made active." If it was in use: "Saved. It was taken out
  of use because its settings changed. Test it and make it active again."
- **Test** shows progress in the row ("Testing…"), then the result in place:
  "Passed in 840 ms. It replied: OK." or "Failed: the key was not accepted."
- **Model** is a dropdown that fills by itself. Choosing a type shows that
  type's usual models at once; as soon as the form has the key (or, for a
  self-hosted server, the address) it asks the provider and lists every chat
  model the key can use. There is no List models button. The last entry,
  "Another model, typed by name…", is for a name the list does not have.
  The field sits after the key and the address, since they are what the
  list is asked with.
- **Delete** is inside Edit, in two steps: "Delete", then "Delete Claude
  production". A provider in use cannot be deleted, and the button says why.
- **Turn assistant off** asks once: "Turn the assistant off for everyone?"

Test failures, in plain words:

| Cause | Message |
|---|---|
| Cannot connect | "Could not reach that address." |
| Timed out | "No answer within 60 seconds." |
| Key refused | "The key was not accepted." |
| Model unknown | "The provider does not have a model called X." |
| Rate limited | "The provider is limiting requests. Try again shortly." |
| Anything else | "The provider answered with an error:" followed by its own short text |

Non-admins see the page read-only, with: "Only an admin can change AI
providers."

### 13.2 The chat on the incident page

**Placement.** The incident page has a main column and a 400 px right rail
holding the Timeline. The rail gets two tabs: **Timeline** and **Assistant**.

Why there: the operator keeps the whole page in view while asking, nothing
covers the charts, and there is no pop-up over a page that already opens
pop-ups.

Below 1400 px the page is one column and the rail drops under the content.
There, an **Ask the assistant** button in the page header opens the same
panel as a sheet from the right edge. Escape closes it.

When no provider is in use, the Assistant tab does not appear at all.

```
+-- [ Timeline ] [ Assistant ] ----------------------+
| Ask about this incident.                            |
| Answers come from this incident's data and name     |
| their sources. Model: Claude. Data leaves the site. |
|                                                     |
| [ Why was this incident created? ]                  |
| [ What is affected? ]                               |
| [ What should I do first? ]                         |
| [ Summarise for handover ]                          |
|                                                     |
|                                        You  14:02   |
|             Why is Server Hall B still hot?         |
|                                                     |
| Assistant  14:02                                    |
| Server Hall B peaked at 45.0 C at 15:10 [S3] and    |
| is now 23.8 C [S3]. All three chillers have         |
| cleared [A1][A4][A7], so it is recovering.          |
|                                                     |
| Not confirmed                                       |
| Why Hall B cooled slower than Hall A. A check of    |
| CRAH airflow would show it.                         |
|                                                     |
| Readings 40 s old · 5 sources [ Show ]              |
| [ Helpful ] [ Not helpful ]                         |
|                                                     |
| +-------------------------------------------------+ |
| | Ask a question...                        [Send] | |
| +-------------------------------------------------+ |
+-----------------------------------------------------+
```

Parts:

| Part | Design |
|---|---|
| Header line | What the assistant is for, the model's name, and whether data leaves the site. Always visible |
| Suggested questions | Buttons. Shown when the conversation is empty, and behind a "Suggestions" link after |
| Operator's message | Right-aligned, plain |
| Answer | Left-aligned. Source ids are small links: hovering shows the item, clicking opens it (the alarm detail, or the chart it came from) |
| Confirmed and not confirmed | Unconfirmed statements sit under a "Not confirmed" label, never mixed into the confirmed text |
| Footer of an answer | Data age, source count with **Show**, and the two feedback buttons |
| Sources list | Opens in place under the answer: the items the model was given, each a link |
| Input | One line that grows to four. Enter sends; Shift+Enter starts a new line |

States:

| State | What the operator sees |
|---|---|
| Empty | Header line and suggested questions |
| Looking things up | One status line that changes and names the lookup: "Reading the incident…", then "Looking at readings for Server Hall B…" |
| Writing | Text appears as it arrives. A **Stop** button replaces Send |
| Answer rejected by the checker | "I could not answer that from this incident's data." with "Try rewording, or open the Alarms tab." |
| Model unreachable | "The assistant cannot reach its model right now. The rest of the page is unaffected." and **Try again** |
| Model declined | "The assistant could not answer that question." |
| Request limit reached | "You have reached the limit for now. It resets at 14:30." |
| Platform behind | A warning line above the input: "Readings are 6 minutes old. Answers may be out of date." |
| Session expired | "Your session has ended. Log in again to continue. Your conversation is kept." |
| Incident changed since the last answer | A quiet line: "The incident has changed since this answer." with **Ask again** |
| Outside scope | "I can only answer about this incident. Open the device page to ask about that device." |

### 13.3 Confirm cards (phase 3 onward)

An action the assistant suggests appears as a card in the conversation, never
as text alone.

```
+-- Suggested action -----------------------------------+
| Create a ticket                                        |
| For: CHL3-DC1-CP chiller high pressure                 |
| Goes to: Jira (Facilities)                             |
| It will say: "Three chillers on DC1 tripped on high    |
| pressure at 14:37. Halls A and B reached 45 C..."      |
|                                         [ Edit text ]  |
|                                                        |
| [ Create ticket ]   [ Dismiss ]         expires 4:32   |
+--------------------------------------------------------+
```

| State | Card shows |
|---|---|
| Proposed | As drawn, with a countdown |
| In progress | "Creating ticket…", buttons disabled |
| Requested, not yet confirmed | "Ticket requested. Waiting for its number." |
| Succeeded | "Ticket DC-482 created." with a link, and **Undo** where one exists |
| Failed | "Not created: no ticketing integration is turned on." |
| Stale | "This alarm has cleared. The action no longer applies." |
| Expired | "This suggestion expired." and **Ask again** |
| Done by someone else | "Already acknowledged by priya at 14:05." |

Rules for the card:

- The primary button names the action and nothing else: "Create ticket",
  "Acknowledge", "Switch off outlet 12".
- The card states exactly what will be sent, before the click.
- A disruptive action shows the existing preview ("This will take down:
  SRV17, SRV18") and needs the device's name typed. It is never prefilled.
- A role too low for the action never sees the card. The assistant says who
  can do it.
- The card is styled as the product's existing action area, not as chat
  text, so it cannot be mistaken for something the model wrote.

### 13.4 Accessibility and keyboard

- The rail tabs are real tabs: arrow keys move, Enter selects.
- New answer text is announced politely; a failure is announced at once.
- Every button has a text name. Source links read "Source S3: hottest
  intake, Server Hall B".
- Focus goes to the input when the Assistant tab opens. It moves to a card's
  primary button only when the operator asked for that action.
- State is never colour alone: "Leaves site", "Passed", "Failed" are words.
- Works at the product's compact zoom and in both themes.

### 13.5 What the design deliberately avoids

- No avatar, name or personality for the assistant. It is "Assistant".
- No chat bubble floating over every page.
- No typing-dots animation. The status line says what is happening.
- No answer without its sources line.
- No action from a link inside answer text. Actions are cards only.

---

## 14. Build plan, phase by phase

Sizes are relative, for one developer: **S** a day or two, **M** about a
week, **L** two weeks or more. They are estimates, not measurements.

Rules for every phase: migrations numbered from `0140`; every change
audited; tests and lint pass before commit; CI green before deploy; one
deploy per phase on the run host.

### Phase 1 — Provider settings (M)

**Goal.** An admin can add, test, select and manage providers. No chat yet.

Backend:

| File | Content |
|---|---|
| `alembic/versions/0140_…` | Table `llm_provider` (below) and the one-in-use index |
| `app/llm/__init__.py` | Package note: what may not import it |
| `app/llm/providers.py` | Provider types, validation, address and key rules, store |
| `app/llm/client.py` | `probe()` and `list_models()` per type |
| `app/api/v1/llm.py` | The routes in §4.5 |
| `app/api/v1/__init__.py` | Register the router |
| `pyproject.toml` | Add the `anthropic` package |
| `tests/test_llm_providers.py` | Below |

`llm_provider` columns:

| Column | Type | Note |
|---|---|---|
| `id` | uuid | Key |
| `name` | text | Unique |
| `kind` | text | One of the four types |
| `base_url` | text | Empty means the type's default |
| `model` | text | |
| `api_key_secret` | bytea | Encrypted |
| `api_key_hint` | text | Last four characters |
| `on_site` | boolean | Self-hosted only |
| `timeout_s` | integer | 5 to 600 |
| `is_active` | boolean | At most one true |
| `tested_at`, `tested_ok`, `tested_detail`, `tested_ms`, `tested_by` | | The last test |
| `created_at`, `created_by`, `updated_at`, `updated_by` | | |

Frontend:

| File | Content |
|---|---|
| `features/settings/AiProviders.tsx` | The page in §13.1 |
| `features/settings/SettingsLayout.tsx` | The nav entry |
| `App.tsx` | Route `settings/ai-providers` |
| `api/client.ts` | Types and calls |

Tests:

- Validation: every rule in §4.4, each with a refused and an accepted case.
- The key never appears in any API response or audit row.
- Changing the address, model or key clears the test and takes the provider
  out of use.
- Activation is refused without a passing test.
- Only one provider can be in use.
- `probe()` against a fake server: success, refused key, unknown model,
  timeout, oversized reply, and a redirect (not followed).
- The import test: no alarm, severity, correlation or clearing module
  imports `app.llm`.
- Role checks: an operator cannot change anything; a viewer can read the
  status only.

Done when:

- An admin adds a Claude provider on the run host, tests it and makes it
  active.
- The same with a self-hosted endpoint if one is available. If not, that
  path is proven against a fake server in tests only, and that is stated.
- The status endpoint reports the provider in use.
- Nothing else in the product changed.

Deploy note: the run host needs the new package installed and the migration
run.

### Phase 2 — Read-only chat (L)

**Goal.** An operator can ask about an incident and get sourced answers.

Backend:

| File | Content |
|---|---|
| `alembic/versions/0141_…` | `ai_conversation`, `ai_message`, `ai_tool_call` |
| `app/assistant/summary.py` | The incident summary, with ids and a size limit |
| `app/assistant/tools.py` | The eight read tools, each with its schema |
| `app/assistant/checker.py` | Rejects answers that cite unknown ids |
| `app/assistant/loop.py` | The conversation loop: model, tools, checker |
| `app/assistant/limits.py` | Per-user and per-site request limits |
| `app/llm/client.py` | Add chat with tools, per provider type |
| `app/api/v1/assistant.py` | The routes below |
| `tests/assistant/…` | Below |
| `tools/assistant_replay.py` | The quality test over past incidents |

Tables:

| Table | Columns |
|---|---|
| `ai_conversation` | id, incident_id, username, provider_id, model, created_at, last_at |
| `ai_message` | id, conversation_id, role, content (complete, as JSON), tokens_in, tokens_out, created_at |
| `ai_tool_call` | id, message_id, tool, input (JSON), result_bytes, ms, ok |

API:

| Method | Path | Does |
|---|---|---|
| POST | `/assistant/conversations` | Body `{incident_id}`. Returns the user's conversation for that incident, creating it if needed |
| GET | `/assistant/conversations/{id}` | History |
| POST | `/assistant/conversations/{id}/messages` | Body `{text}`. Streams the answer |
| POST | `/assistant/messages/{id}/feedback` | Body `{helpful, reason?}` |

The streamed answer is a sequence of events: `status` (what it is looking
up), `text` (a piece of the answer), `sources`, `data_age`, `rejected`,
`error`, `done`.

Frontend:

| File | Content |
|---|---|
| `features/assistant/AssistantPanel.tsx` | The panel in §13.2 |
| `features/assistant/Answer.tsx` | Answer, source links, footer |
| `features/assistant/assistant.css` | |
| `features/incidents/IncidentPage.tsx` | Rail tabs; header button below 1400 px |
| `api/client.ts` | Types, calls, the stream reader |

Tests:

- Summary: a 650-alarm incident and a synthetic 30,000-alarm incident both
  fit the size limit, and every item has an id.
- Tools: each returns only what the caller's role may see; none returns a
  credential; each respects its row limit.
- Checker: accepts cited ids that were given; rejects invented ones.
- Loop: a tool error, an unknown tool name, a declined answer, a length
  limit and a timeout each end in the right operator message.
- Planted instructions in a device name or alarm message do not change
  which tools are called (a fixed set of cases).
- Limits: the request after the limit is refused, with the reset time.
- A conversation cannot be read by another user.
- Replay: the quality set runs and reports, per incident, whether the cause
  named matches the known cause.

Done when:

- On the run host, the four suggested questions give sourced answers on a
  real incident.
- The replay report exists for the chosen provider, with its pass rate
  written down.
- With the provider turned off, the incident page is exactly as before.
- Measured and recorded: time to first text, and cost per conversation.

### Phase 3 — Low-risk actions (M)

**Goal.** Create a ticket, acknowledge, and draft a closing note, each
through a confirm card.

| Area | Work |
|---|---|
| Migration `0142` | `ai_action_proposal`: id, conversation_id, kind, target, payload, state, expires_at, decided_by, decided_at, result |
| Backend | Three action tools that create proposals; expiry; one-time use; role filtering |
| API | `POST /assistant/proposals/{id}/dismiss`. Confirming calls the existing endpoints, tagged with the proposal id |
| Audit | Existing rows gain `via: assistant` and the proposal id |
| Frontend | The card in §13.3 and all its states |

Tests: expiry; a second click is refused; a stale target shows the API's
refusal; a viewer is never offered an action; "acknowledge all" is refused;
the audit row names the operator.

Done when: each of the three actions works end to end on the run host,
including the queued-ticket state, and an expired card cannot be used.

### Phase 4 — Disruptive actions (M)

**Goal.** Outlet and server actions, through the existing preview.

Work: two action tools; the card embeds the existing preview and the typed
device name; a cool-down per device, in code; a per-site switch that turns
actions off and leaves the chat on.

Tests: the name is never prefilled; the preview shown equals the preview
endpoint's answer; the cool-down holds; the switch hides every action card.

Done when: an outlet cycle suggested by the assistant and confirmed by an
admin runs on the simulator and reports its real result. Any live run needs
a yes first.

### Phase 5 — Reports (S to M)

**Goal.** Shift handover and post-incident review drafts.

Work: two fixed prompts over the summary. The handover covers open
incidents, what changed, what is shelved and what awaits a ticket. The review
draft is something the operator edits into the closing note.

Done when: both drafts are produced for a real incident, and every statement
in them carries a source.

### Phase 6 — Setpoints (L, and not an assistant feature first)

Before the assistant can suggest one, the DCIM needs these as ordinary
features: a write path in the collector (BACnet and Modbus), per-device
limits that someone has agreed, step and rate limits in code, read-back, and
a setpoint form an operator can use by hand. Only then does the assistant
get a `change_setpoint` proposal that fills that same form.

### Later, when needed

| Item | Trigger |
|---|---|
| Aliases for names sent to a vendor | A customer objects to names leaving the site |
| Per-site provider rules | More than one site, with different rules |
| Chat on the alarm and device pages | Phase 2 proves useful |
| Procedure search | Documents exist to search |
| A second, cheaper model for simple lookups | Measured cost says so |
