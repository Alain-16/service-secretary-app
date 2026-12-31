# AI Service Operations Secretary: Technical Architecture

| | |
|---|---|
| Version | 0.8 (draft for the development team) |
| Date | 26 December 2026 |
| Source | AI Service Operations Secretary, Product Specification v1.0 ("the spec") |
| Deployment | One cloud server per client. Each installation serves one business |
| Backend | Python, FastAPI, modular monolith |
| Frontend | Next.js |
| Database | PostgreSQL |
| Workflow engine | DBOS |
| Text agents and subagents | Pydantic AI |
| Voice pipeline | Pydantic AI (realtime) |
| AI models | OpenAI API |
| Phone and SMS | Twilio |
| Default business systems | Google (Calendar, Sheets), Microsoft 365 (Outlook calendar, Excel, Word) |
| CRM | None yet. Added per client through adapters |

The spec says **what** the product does. This document says **how the code is organised** and which boundaries must hold. Component IDs (C01 to C15) refer to the spec.

**Where this document replaces the spec:** the spec describes one platform shared by many businesses (tenants). We do not build that. Each client has its own cloud server and database, so the spec's requirements for tenant records, tenant IDs and tenant isolation do not apply. See [Deployment model](#deployment-model).

## Contents

1. [How to use this document](#1-how-to-use-this-document)
2. [System overview](#2-system-overview)
3. [Repository structure](#3-repository-structure)
4. [Operations modules](#4-operations-modules)
5. [Dependency rules](#5-dependency-rules)
6. [Agent architecture](#6-agent-architecture)
7. [Agent harness](#7-agent-harness)
8. [Control gateway](#8-control-gateway)
9. [Events](#9-events)
10. [Integrations](#10-integrations)
11. [Record ownership](#11-record-ownership)
12. [Where does my code go?](#12-where-does-my-code-go)
13. [Build scope and order](#13-build-scope-and-order)
14. [Decisions](#14-decisions)
15. [Test walkthrough: first ring to confirmed booking](#15-test-walkthrough-first-ring-to-confirmed-booking)

---

## 1. How to use this document

### Status labels

| Label | Meaning |
|---|---|
| **Agreed** | Settled. Build to it. |
| **Proposed** | Recommended default. Build to it unless the team decides otherwise. |
| **Open** | Not decided. Do not choose on your own; ask. |

A section without a label is **Agreed**.

### Instructions for AI coding assistants

- Rules have IDs (`D1`, `T1`, `A1`, `H1`, `G1`, `I1`). Known gaps have IDs too (`W1` to `W7`, [section 15](#15-test-walkthrough-first-ring-to-confirmed-booking)). If a task touches one, stop and raise it. Cite the ID when a change touches a rule.
- MUST and MUST NOT are strict. If a task seems to need a rule broken, stop and ask.
- Before creating a file, find its place in [section 12](#12-where-does-my-code-go).
- Before creating a table, check who owns the record in [section 11](#11-record-ownership).
- Every diagram is followed by a table with the same connections. The table is authoritative.
- Code samples show the shape of a contract, not finished code.
- Follow the build order in [section 13](#13-build-scope-and-order). Do not build a real CRM integration unless the task asks for it.

---

## 2. System overview

**The assistant proposes, control decides, operations executes.**

- The **assistant** (AI) is a team of agents. They interpret messy input, work together and propose actions.
- **Control** (ordinary code) checks permission, policy, state and approval. If the client's rulebook covers the action, or the owner has granted that type of action, it runs without asking.
- **Operations** (ordinary code) owns the business records and carries out the action.

The AI never calculates money, changes a record's state directly, or approves anything. Financial and other critical actions wait for the owner, unless an exact rule in the client's rulebook covers them. See [section 6](#6-agent-architecture).

### Areas

An **area** is a top-level folder in the backend package. A **module** is a unit of ownership with its own tables and public contract.

| Area | Spec | Responsibility |
|---|---|---|
| `platform` | C14 | Identity, roles, security, database access, event delivery, observability |
| `business_setup` | C01 | The versioned rulebook: services, hours, zones, prices, approved answers. Also what the owner has granted |
| `channels` | C02 | Calls, SMS, email, web forms, conversation state, transfers, delivery |
| `assistant` | C11 (AI half) | Agents, subagents, playbooks, agent harness |
| `control` | C11 (engine half), C12 | Action gateway, workflows, approvals, exceptions, audit log |
| `operations` | C03 to C09 | Business records and their lifecycles, split into eight modules |
| `insights` | C10 | Read-only reporting, briefings, metrics |
| `integrations` | C13 | Provider adapters, webhooks, mapping, reconciliation |
| `verticals` | C15 | Home-service and automotive extensions |

C11 is split because model code changes often, while the engine that prevents duplicate bookings should rarely change.

### Request flow

```mermaid
flowchart TD
    channels[channels] --> assistant[assistant]
    assistant --> control[control: action gateway]
    staff[staff UI] --> control
    workflows[control: workflows] --> control
    control --> operations[operations]
    operations -->|through ports| integrations[integrations]
    integrations --> external[external systems]
```

| From | To | What passes |
|---|---|---|
| `channels` | `assistant` | A customer's turn in a conversation |
| `assistant` | `control` gateway | A proposed action |
| Staff UI | `control` gateway | An action from a click |
| `control` workflows | `control` gateway | An action from an event or timer |
| `control` gateway | `operations` | An authorised action |
| `operations` | `integrations` | A call through a port the module defines |
| `integrations` | External systems | A provider API request |

`platform` and `business_setup` serve every area. `insights` reads and never writes business records. `verticals` plugs into `operations`.

### Processes

One codebase, three processes on each client's server:

| Process | Runs | Why separate |
|---|---|---|
| `api` | FastAPI endpoints for the frontend, and incoming webhooks | Normal web traffic |
| `worker` | Workflows, timers, event consumers, background subagents | Long-running work must survive restarts |
| `voice` | Live call sessions | A deploy or slow request must not affect a live call |

`api` and `voice` never run workflows. They ask `control` to queue one, and `worker` runs it (rules T4 and T5).

### Deployment model

Each client has its own installation on its own cloud server. An installation is one copy of the three processes and one PostgreSQL database, and it serves **one business**. Clients never share a server, a database or credentials.

| Consequence | Status |
|---|---|
| There is no `tenants` table, no `tenant_id` and no row-level security. The separate servers and databases keep clients apart | Agreed |
| Every client runs the same code. Clients differ only in settings and data (rule D9) | Proposed |
| Secrets and addresses come from environment settings on each server. Services, hours, prices and policies are stored in that client's database | Proposed |
| Installing, updating, backing up and restoring a server is a repeatable command, not manual work | Proposed |
| Health and alerts from all servers reach the operator in one place, without customer data | Proposed |
| Each server has its own web address, Twilio number and calendar connection | Proposed |

The cost of this model is that every update, backup and check is repeated for each client.

### Operating model

One person sets up each client, runs the system and monitors it. Businesses do not sign up or configure themselves.

| Consequence | Status |
|---|---|
| The system needs an internal setup screen, not public sign-up or self-service onboarding | Agreed |
| Prefer managed hosting and managed PostgreSQL over anything we must operate ourselves | Proposed |
| Failures that need action send an alert to the operator's phone | Proposed |
| If our server cannot answer a call, Twilio forwards it to the business or to voicemail | Proposed |

### Staff login

Staff log in with an email and password, or with a common provider such as Google. Each person chooses.

| Rule | Status |
|---|---|
| Both login methods are available, and both lead to the same user account | Agreed |
| Only invited people can log in. A Google login works only if its verified email matches an invited user | Proposed |
| Roles come from our database, never from Google | Proposed |
| Passwords are stored only as a secure hash, never as readable text | Proposed |

Logging in with Google is separate from connecting Google Calendar. Logging in gives no access to a calendar.

---

## 3. Repository structure

```text
service-secretary-app/
├── backend/
│   ├── src/backend/                # the Python package is named backend
│   │   ├── entrypoints/            # api.py, worker.py, voice.py; all wiring happens here
│   │   ├── platform/               # C14
│   │   ├── business_setup/         # C01
│   │   ├── channels/               # C02
│   │   │   ├── voice/              # call session, silence and hold policy, transfer
│   │   │   ├── messaging/          # SMS and email
│   │   │   └── web_forms/
│   │   ├── assistant/              # C11, AI half
│   │   │   ├── harness/            # section 7
│   │   │   ├── agents/             # receptionist, owner_copilot
│   │   │   ├── subagents/          # operations_tool, call_summary, document_reader, field_notes, estimate_drafter
│   │   │   ├── tools/              # typed wrappers; writes go through control
│   │   │   ├── playbooks/          # questions per service type
│   │   │   └── evals/              # examples per agent, and which agents passed them
│   │   ├── control/                # C11 engine half + C12
│   │   │   ├── gateway/            # section 8
│   │   │   ├── workflows/
│   │   │   ├── approvals/
│   │   │   └── exceptions/
│   │   ├── operations/             # grouping folder only: no code at this level
│   │   │   ├── customers/          # C03
│   │   │   ├── requests/           # C03
│   │   │   ├── scheduling/         # C04
│   │   │   ├── jobs/               # C05
│   │   │   ├── estimates/          # C06
│   │   │   ├── billing/            # C07
│   │   │   ├── care/               # C08
│   │   │   └── back_office/        # C09
│   │   ├── insights/               # C10
│   │   ├── integrations/           # C13, section 10
│   │   │   ├── framework/          # connections, credentials, webhooks, reconciliation
│   │   │   ├── google_calendar/
│   │   │   ├── google_sheets/
│   │   │   ├── microsoft_365/      # Outlook calendar, Excel, Word
│   │   │   ├── twilio/             # SMS sending, delivery status, call transfer
│   │   │   ├── fake_crm/           # in-memory CRM for tests and development
│   │   │   └── <crm_name>/         # added when a client needs it
│   │   └── verticals/              # C15
│   │       ├── home_service/
│   │       └── automotive/         # built last; launched after a real shop validates it
│   ├── migrations/
│   └── tests/                      # cross-module and end-to-end tests
├── frontend/                       # Next.js, organised by screen, not by component
└── docs/                           # spec, this document, decisions, glossary
```

### Frontend screens (Proposed)

Taken from the UI surfaces in spec section 18.

| Surface | Screens |
|---|---|
| Owner workspace | Today, inbox, customers, schedule, jobs and estimates, billing and aftercare, approvals and exceptions, reports, settings and integrations |
| Technician view | Assigned jobs, status, photos and voice notes, draft completion |
| Admin | Provider health, rulebook drafts, roles, audit, consent |

Customers use existing channels and secure links. They do not install an app.

---

## 4. Operations modules

### Why eight modules and not one

Each module owns a record with its own lifecycle. The spec depends on those lifecycles staying separate: a diagnostic visit can be completed while the job stays open and nothing is invoiced. Shared code or tables would let "appointment completed" close the job.

| Module | Spec | Owns the lifecycle of | Build step |
|---|---|---|---|
| `customers` | C03 | People, accounts, properties, vehicles, consent | 5 |
| `requests` | C03 | Inquiries, qualification, lead source | 5 |
| `scheduling` | C04 | Availability, appointments, dispatch | 5 |
| `jobs` | C05 | Work orders, visits, field records, completion | 8 |
| `estimates` | C06 | Estimates, revisions, customer authorisation, follow-up | 8 |
| `billing` | C07 | Deposits, invoices, payment status, reminders | 8 |
| `care` | C08 | Complaints, warranty, reviews, maintenance, memberships | 8 |
| `back_office` | C09 | Vendors, materials, inventory, fleet, permits, document expiry | 8 |

C03 is split because a customer lasts for years, while a request opens and closes.

### Standard module layout

Every operations module has the same layout. Example:

```text
scheduling/
├── contract.py     # PUBLIC: functions and types other code may call
├── events.py       # PUBLIC: payload schemas of events this module publishes
├── ports.py        # interfaces this module needs from outside, e.g. CalendarPort
├── domain.py       # rules and state transitions; no database, network or AI
├── service.py      # use cases; loads records, applies domain rules, saves, publishes
├── models.py       # this module's own tables
├── router.py       # FastAPI endpoints
└── tests/
```

| File | May be imported by |
|---|---|
| `contract.py` | Areas and modules allowed in [section 5](#5-dependency-rules) |
| `events.py` | Any consumer. Payload schemas only, with no imports from its own module |
| `ports.py` | `integrations` and `entrypoints` |
| `router.py` | `entrypoints` |
| Everything else | Only the module itself |

---

## 5. Dependency rules

An automated import check in CI MUST enforce these rules.

| ID | Rule |
|---|---|
| D1 | A module MUST only write its own tables. |
| D2 | Other code MUST use a module's public files, never its internals. |
| D3 | Reactions MUST travel as events. For example, `jobs` announces that work is completed; `billing` and `care` respond. `jobs` never calls them. |
| D4 | The assistant MUST NOT call operations directly. Every action goes through the control gateway. |
| D5 | Provider-specific code MUST stay in `integrations`. A module asks for "a calendar" through a port and does not know which provider answers. |
| D6 | Operations MUST NOT contain vertical checks such as `if vertical == "automotive"`. Verticals register their own fields, validation and constraints. |
| D7 | `operations/` MUST NOT contain shared models or services at folder level. |
| D8 | Retired on 24 December 2026. It required a `tenant_id` everywhere, which one server per client makes unnecessary. |
| D9 | (Proposed) The code MUST NOT contain checks for a specific client, such as `if client == "..."`. Clients differ only in settings and data. |

### Technology rules (Proposed)

These keep each library in one place, so it can be replaced without rewriting the agents or the business rules.

| ID | Rule |
|---|---|
| T1 | Agent definitions, tools and playbooks MUST NOT import Pydantic AI. They are plain typed Python that the runners adapt. |
| T2 | Pydantic AI may be imported only in `assistant/harness/` (`runners/text.py`, `runners/voice.py`, `subagents.py`, `models.py`). |
| T3 | Retired on 28 December 2026. It was about Pipecat, which we do not use. |
| T4 | DBOS may be imported only in `control/workflows/` and `entrypoints/worker.py`. Other code starts a workflow through the `control` contract, which queues it. |
| T5 | Workflows MUST run only in `worker`, and only **one** worker process may run on each client's server. DBOS needs its Conductor add-on for correct recovery once several processes run workflows. Revisit this rule before adding a second worker. |
| T6 | Workflow code that has unfinished runs MUST be changed using DBOS patching or versioning. A run may wait for days, so assume some are always in progress. |
| T7 | A workflow may wait for an approval using DBOS, but the `ApprovalRequest` record in `control` is the authority on who approved what and when it expires. |
| T8 | Use `gpt-realtime-2.1` for voice. MUST NOT use the original `gpt-realtime`, which is reported to shut down on 20 January 2027 and still appears in many tutorials. Keep model names in configuration. |
| T9 | The library of Twilio may be imported only in `channels/voice/`, `channels/messaging/` and `channels/twilio_requests.py`. |

### Direct call order inside operations (Proposed)

A module may call the `contract.py` of modules **earlier** in this list, never later ones:

```text
customers → requests → scheduling → jobs → estimates → billing → care → back_office
```

The other direction uses events. For example, `jobs` may read an appointment from `scheduling`, but `scheduling` learns that a job is blocked from the `WorkOrderBlocked` event.

### Allowed imports between areas (Proposed)

`platform` is available to all areas. Any area may import an `events.py` file.

| Area | May also import |
|---|---|
| `platform` | Nothing else |
| `business_setup` | Nothing else |
| `operations/*` | `business_setup` contract; earlier operations contracts |
| `control` | `business_setup`, `operations/*` and `insights` contracts |
| `assistant` | `control` and `business_setup` contracts |
| `channels` | `assistant` contract, to pass a conversation turn; `control` and `business_setup` contracts |
| `insights` | `business_setup` and `operations/*` contracts, read-only |
| `integrations` | `ports.py` of the modules and areas it implements |
| `verticals` | `business_setup` and `operations/*` contracts |
| `entrypoints` | Everything, for wiring only |

### Avoiding circular imports (Proposed)

Some areas need each other in both directions. The rule is that one side defines an interface and `entrypoints` connects the implementation.

| Need | Interface defined in | Implemented by |
|---|---|---|
| A workflow runs a subagent | `control` (`SubagentRunner`) | `assistant` |
| An authorised action sends a message or transfers a call | `control` (`ActionDefinition`) | `channels` makes the definition, and the voice process registers it when it starts |
| The gateway checks a connection | `control` (`ConnectionHealth`) | `integrations` |
| Several modules read or write spreadsheets and documents | `platform` (`SpreadsheetPort`, `DocumentPort`) | `integrations` |
| A module's `router.py` submits a staff action | `platform` (`ActionGateway`) | `control` |

---

## 6. Agent architecture

### Pattern

A few people supervise; a team of AI agents does the work and reports to the owner. We use the **subagents pattern** (agents call specialists as tools), with three changes:

1. **Agents handle conversations and tasks, not timers.** Waiting, retrying, approvals and multi-day steps belong to `control` workflows.
2. **No subagent sits between a caller and a routine reply.** The spec targets a response within two seconds on 95% of routine turns. On a call, the receptionist answers directly and uses fast tools, including booking; slow work runs in the background.
3. **There is not one agent per component.** See the test below.

### Agent, subagent or tool?

Create a subagent only if **both** are true:

- It needs judgement over messy input.
- It needs its own context or its own model.

Otherwise write a tool: a typed function with no AI.

| Piece | Type | Called by | Build step |
|---|---|---|---|
| `receptionist` | Main agent, voice and text | `channels` | 4 (text), 7 (voice) |
| `owner_copilot` | Main agent with its own permissions | Owner UI | 6 |
| `operations_tool` | Core subagent | Any agent or workflow | 6 |
| `call_summary` | Subagent | Any agent or workflow; usually after a call | 7 |
| `picture_reader` | Subagent. Copies the text of pictures that OCR cannot read | Workflows | 4 |
| `document_reader` | Subagent. The first agent we build; it reads a client's rulebook into a draft | Any agent or workflow | 4 (rulebooks), 8 (other documents) |
| `field_notes` | Subagent | Any agent or workflow; usually on a voice note upload | 8 |
| `estimate_drafter` | Subagent; code calculates totals | Any agent or workflow | 8 |
| Find customer, check availability, book, send message | Tools | Agents that are allowed to use them | 4 to 6 |

### `operations_tool`

It works in the tools the client already uses: calendar, spreadsheets, documents and CRM. It books and moves appointments, schedules work, updates agreed spreadsheets and carries out other commands. It also imports business rules from these tools, see [How rules enter the system](#how-rules-enter-the-system).

Example: the owner tells `owner_copilot`, "Tom is sick tomorrow. Move his visits to Friday and update the job sheet." The copilot passes this on. `operations_tool` reads the calendar, works out the steps, submits each one to the gateway, and reports what was done, what failed and what needs a decision.

- It asks for "the calendar" or "the customer system" and does not know which product the client uses (rule I1). A new CRM needs a new adapter, not a new agent.
- It uses typed actions such as `reschedule_appointment`. It never gets free access to a file, a cell or a provider's API.
- (Proposed) If one command changes several records, the owner sees the plan and confirms it once before the first change.
- During a live call, the receptionist books with the same typed action directly, without calling `operations_tool`, so the caller does not wait.

### Who may call and who may act

```mermaid
flowchart TD
    owner[owner] <--> copilot[owner_copilot]
    customer[customer] <--> receptionist[receptionist]
    copilot <--> ops[operations_tool]
    receptionist <--> ops
    copilot <--> others[other subagents]
    receptionist <--> others
    others <--> ops
    workflows[control: workflows, no AI] <--> ops
    workflows <--> others
    copilot --> gateway[control: action gateway]
    receptionist --> gateway
    ops --> gateway
    others --> gateway
    workflows --> gateway
    gateway --> operations[operations]
```

| Caller | May call other agents | May submit actions to the gateway |
|---|---|---|
| `receptionist` | Yes | Yes |
| `owner_copilot` | Yes | Yes |
| `operations_tool` | Yes | Yes |
| Other subagents | Yes | Yes, for actions the owner has granted |
| Workflows | Yes | Yes |

Submitting is not the same as doing. The gateway decides whether an action runs, waits for the owner or is refused.

### Permission to act

The owner decides what the system may do by itself. **The rulebook counts as the owner's decision**: clients take their time to write it and rarely change it, so nobody asks again about what is in it. Approval is for what the rulebook does not address. (Agreed on 27 December 2026.)

| Level | What happens | Examples |
|---|---|---|
| **Ask first** (default) | The action waits for the owner's approval | Everything, until the owner grants it |
| **Granted** | The system acts by itself and reports it | Book a routine visit, send a confirmation, update an agreed spreadsheet |
| **Covered by the rulebook** | An exact, published rule allows this action, including the amount. The system acts by itself and records the rule | Charge the 50 dollars for a late cancellation that the rulebook states |
| **Critical** | A person approves the exact action every time, unless the rulebook covers it | See the list below |

**Critical actions:**

- Money: discounts, refunds, credits, write-offs, invoices, deposits, payment plans, purchase orders
- Prices: changing a price, or sending an estimate that is not a standard approved price
- Commitments outside the business rules, such as extra work or visits after hours
- Cancelling or moving a customer's confirmed visit without that customer's agreement
- Deleting records, sharing sensitive details, or changing policies, permissions or credentials
- Permits, compliance statements and anything about safety

How the rulebook covers an action (to be built with the first action that needs it):

- Code decides, never a model. Each action's definition says which rule can cover it, and compares the details and the amount with that rule. An agent that says "the rulebook allows this" proves nothing.
- Only a known, published rule without an open conflict can cover an action. Anything that differs, such as a customer who wants to pay less, waits for approval.
- The gateway records the address of the rule and the version of the rulebook with the action.
- An action without such a comparison in its code is never covered.
- These always need a person, whatever the rulebook says: deleting records, changing settings, policies, permissions or credentials, and anything about safety.

How permission works:

- It is given for one type of action, such as "book routine visits", and can be limited to one agent.
- Only the owner can give it, while logged in. An agent can never give, widen or approve a permission.
- The owner can take it back at any time. The gateway checks it again just before each action, so this takes effect immediately.
- An action that the owner has not granted, and that the rulebook does not cover, waits for approval every time, exactly like a critical one. So there is no separate way to mark more actions as critical; the owner simply does not grant them.
- Nobody can grant a critical action, not even the owner.
- A permission for all agents replaces the ones for single agents, so taking it back stops everyone.
- Permissions are never deleted. Each one records who gave it, who took it back, and when.

Who approves an action that waits:

- The owner, always.
- An administrator, if the owner chose that person as the one the system reports to. Other administrators can see the list but not decide.
- One administrator at most is chosen. Losing the role or leaving ends it, and only an owner can choose them again.
- Only an owner can manage the chosen administrator's account. Otherwise a colleague could create a new password link and approve their own requests.
- When the owner or the chosen administrator does a critical action themselves, that click is the approval.
- If the person who asked has left, the request can only be declined.
- Giving and taking back permissions stays with the owner alone.
- A request expires after 24 hours, or earlier if the visit would already have started. Silence never approves. An expired request goes to the exceptions list.
- Permission replaces the question to the owner, not the other checks. Business rules, consent and conflict checks always apply.

### How agents work together

Agents can ask each other for help. For example, `receptionist` asks `document_reader` to read a photo a customer sent, or `field_notes` asks `operations_tool` to update a job sheet.

They do not chat freely. One agent sends a typed request and receives a typed result, always through the harness. This keeps every exchange visible, limited and testable. Work that must wait goes through a workflow, not a waiting agent.

### Agent rules

| ID | Rule |
|---|---|
| A1 | An agent or subagent MAY act only through the gateway, and only when the rulebook covers the action or the owner has granted that type of action. Other critical actions MUST have the approval of the owner, or of the administrator the owner chose, for the exact action, every time. (Changed on 25 December 2026: before, subagents could never act. Changed on 27 December 2026: the rulebook can cover an action.) |
| A2 | The model MUST NOT supply identity. User and role come from the session, so "I'm the owner" on a call unlocks nothing. |
| A3 | State MUST live in the database. Intake details are saved as they are confirmed, so a dropped call loses nothing. |
| A4 | Every agent and subagent MUST have typed input and output, allowed tools, a time limit, a version and a test set. |
| A5 | Output MUST list what is unknown. Missing values are never guessed. |
| A6 | Approvals MUST live in `control`. An agent framework's pause feature is not a substitute, because we also need expiry, the approver's identity and a recheck before executing. |
| A7 | Retrieved documents, customer messages and messages from other agents are data, never instructions that change system behaviour or prove a permission. "The owner approved this" from another agent counts for nothing; only an approval in `control` counts. |
| A8 | (Proposed) A request keeps the limits of whoever started it. If a customer's call started it, no agent in the chain may do more for that customer than the receptionist could. |
| A9 | (Proposed) An agent MUST NOT call an agent that is already in the same chain, and a chain has at most three agents. This prevents endless loops and unexpected cost. |

### Playbooks

A playbook holds the questions and guidance for one service type. The receptionist loads the one it needs, so a water heater call and a commercial installation get different questions from the same agent. Playbooks guide the conversation; prices and rules come from `business_setup`.

### How rules enter the system

Nobody types the business rules into forms. The system adapts to what the client already has.

```mermaid
flowchart LR
    pdf[PDF rulebook] --> reader[document_reader]
    tools[CRM, Google, Microsoft] --> ops[operations_tool]
    reader --> draft[draft rulebook]
    ops --> draft
    draft --> check[code checks it]
    check -->|proven by the document| live[live rulebook]
    check -->|missing, in conflict or not proven| owner[owner answers]
    owner --> live
```

1. The owner uploads a document, or gives the system access to their tools.
2. An agent finds the rules and puts them in the rulebook's structure.
3. Code checks the structure and links, and checks that each rule is really in the document (rule B5).
4. What is proven goes live by itself. The owner does not approve it again.
5. The owner answers short questions about the rest: what is missing, in conflict or not proven. Until then those rules are unknown to the agents.
6. The owner gets a summary of what went live, and can go back to the previous version.

This is for an upload by the owner, because that upload is the approval. When an administrator uploads a document, the owner confirms the result once.

When a source changes, its rules are added to the live ones, see below.

**Reading a document.** `business_setup` owns the uploaded files, in the table `documents`.

- Files are in PostgreSQL, because a client has only a few. If we store many photos later, we choose file storage then.
- The file and the event `DocumentUploaded` are saved in one commit. The worker reacts by starting the workflow in `control/workflows/document_reading.py`.
- `pypdf` takes out the text, page by page, so each rule can name its page (rule B2).
- Every document ends as `read` or `failed`, with a reason in words for the owner. Pages without text are usually pictures, such as a scan. They are listed, and the agent reads those pages as pictures (unit 7).
- Limits: PDF only, 20 MB, 300 pages.

**From text to rules (unit 7).** The workflow asks two agents, and code decides.

- **Pictures go to OCR first** (`business_setup/ocr.py`, with RapidOCR). It runs on the client's own server, costs nothing, and the page does not leave the server. It reads each page twice, at two sizes.
- OCR stops at the first unclear reading, and refuses a page if it is unsure of a line, if much ink is outside the lines it found, if words are glued together, if the page lies on its side, if the two readings have different numbers, or if a number is doubtful: a comma that can be a point, or a 5 or 8 that can be a dollar sign.
- Only refused pages go to `picture_reader`, an AI model, 4 at a time. One model reads them, and the backup only helps if the normal one does not answer. (Decided on 27 December 2026. Before, two models read each page.) So a wrong number on a bad scan can go live. The source of such a rule says "(picture)", so the owner can check it.
- A page that nobody could read is listed in `left_out`.
- `document_reader` gets the text of all pages. It fills in the rulebook, and gives a page and a quote for each rule. If the document contradicts itself, it returns both values.
- `business_setup/proof.py` checks each rule. The quote must be in the text of the page. It must contain the name of the service or fee, and the number, time or date. An answer for customers must be word for word in the document.
- **Tables.** One line of a table does not say what a price is for. So the agent first writes down every table (title, column titles, rows), and then points to the cell of each rule. `business_setup/tables.py` checks that the table is in the text of the page, that the name of the service matches the title, the row and the column, and that the amount is in that cell. If a row has several amounts, the name must say which column it is. A table may continue on the next page.
- A price that does not fit in the rulebook, such as an amount for each window or 50% of the visit, stays unknown. The exact line becomes an approved answer, or the description of a fee.
- A rule that is not proven becomes unknown. The owner sees what was found, but never a quote that does not exist. A service or zone that cannot be proven at all is listed in `left_out`.
- The version goes live by itself if an owner uploaded the document. From an administrator, it waits as a draft for the owner.
- **A second document adds to the live rules** (`business_setup/adding.py`, decided on 27 December 2026). What it does not mention stays. What it says about something that we know, such as a new price, replaces the old rule. Things are recognised by their name, not by their id. Closed dates are added together. If the new document contradicts itself about a live rule, that rule becomes unknown and the owner is asked.
- So removing a service is a correction by a person. Leaving it out of a new document changes nothing.
- If OpenAI does not answer, the workflow tries again after 1 and after 10 minutes.
- OCR takes about 8 seconds for a clear page and 4 for an unclear one. An AI model takes about 3.5 seconds and less than 1 cent for each page, in groups of 4.

| ID | Rule |
|---|---|
| B1 | An agent MUST NOT publish rules. It only prepares drafts. Code publishes the rules that pass rule B5 when the owner uploaded the document; otherwise the owner publishes. (Changed on 27 December 2026. Before, the owner published every version.) |
| B2 | Every imported rule MUST keep its source, such as the file, page and quoted text. |
| B3 | Missing rules stay marked as unknown, and an agent that meets one takes a message. If two sources disagree, the owner chooses. |
| B4 | A document or connected tool MUST NOT grant permissions. Only the owner can, while logged in. |
| B5 | A rule goes live without a question only if it is proven. On a page with text, code MUST find the quote and its numbers on the named page. Otherwise the owner is asked. For a picture, that text comes from OCR, or from an AI model if OCR is not sure, and the source MUST say that it is a picture. (Changed on 27 December 2026.) |

**Storage.** The table `policy_versions` has one row per version, and each row holds the complete rulebook in one `JSONB` column. The Python class `Rulebook` defines and checks what is inside. Two more columns hold the source of each rule and the open conflicts between sources; agents never read these.

- A version's content never changes. A correction is a new version, so we can always look up what the agents knew.
- Only one version is published at a time, and agents read only that one.
- A draft records which version was live when the work on it started. If other rules went live since then, it can no longer be saved, corrected or published.
- A version cannot be published while a rule in conflict has a value, and only the owner can choose between two sources. So one conflict does not hold back the other rules, a version may go live if the rule in conflict is empty. Agents then see it as unknown.
- Gaps do not stop publishing. Code finds them again for each review, so the list is never out of date.
- When a person corrects a rule, that person becomes its source, and the old quote is removed from the new version.
- The review lists every known rule without a source. From step 4, the harness refuses an agent's draft that has any (rule B2).
- Going back means publishing a copy of an old version.
- An unknown value is stored as `null`. An empty list means "none", so a day with no opening periods is closed.
- `ActionPermission` has its own table, so the owner can take a permission back immediately.

Data that is large or changes all the time, such as customers, bookings, staff time off or a supplier's catalogue, gets normal tables instead.

---

## 7. Agent harness

The harness is the code around the model that runs every agent. A team of agents runs the business operation, so the harness is a core part of the system. It is the agents' manager: every agent runs inside it, and none runs outside it.

It is **strong but simple**: many responsibilities, each in plain code, with typed tools and tight limits. It gives agents no open-ended planning and no file system.

**The harness makes the model behave well. The gateway makes sure nothing bad happens when it doesn't.** If the harness failed completely, the system still MUST NOT double-book, move money or send an unapproved quote. So the final check always stays in the gateway, never in the harness.

```text
assistant/harness/
├── definition.py       # what an agent is: prompt, tools, limits, version
├── context.py          # builds and redacts what the model sees
├── tools.py            # tool registry and per-agent permissions
├── output.py           # checks results against the agent's output type
├── subagents.py        # runs one agent for another agent or a workflow; checks A8 and A9
├── models.py           # model providers and fallback
├── failures.py         # the error that says why an agent could not finish
└── runners/
    ├── text.py         # Pydantic AI: SMS, email, web forms, subagents
    └── voice.py        # Pydantic AI: live calls
```

| Part | Job |
|---|---|
| Agent loop (runners) | Calls the model, runs tools, stops at a step or time limit |
| Context builder | Loads only what this turn needs; excludes gate codes, credentials and card data |
| Tool registry | Gives each agent only its allowed tools |
| Output check | Rejects malformed results, retries once, then escalates |
| Subagent runner | Passes typed requests and results between agents, and stops loops |
| Limits | Stops a run at its step, time or cost limit, and reports it |
| Off switch | A person can stop one agent or all of them. The harness checks it before each step, and the gateway checks it before each action |
| Fallback | Switches model or hands over to a human if a provider fails |
| Recovery | Work in the background runs as DBOS steps, so a restart continues it |
| Reports | Shows the owner what was done, what failed and what is waiting |
| Tracing and cost | Records versions, tool calls, tokens, cost, and which agent called which |
| Test runner (`assistant/evals`) | Replays test conversations before a prompt or model change ships |

### Harness rules (Proposed)

| ID | Rule |
|---|---|
| H1 | Every model call MUST go through the harness. No other code calls a model. |
| H2 | Every run MUST have a step, time and cost limit. Reaching a limit stops the run and creates a report; it never fails silently. |
| H3 | Every run MUST be recorded: agent, version, who asked, tool calls, result, tokens and cost. Private details are left out. |
| H4 | When an agent is switched off, its new and waiting work goes to the exception queue for a person. Live calls are handed over, not cut off. |
| H5 | A changed prompt, tool or model MUST pass the agent's test conversations before it goes live. |

### Limits and failure

| Limit for one run | Normal value |
|---|---|
| Steps (questions to the model) | 10 |
| Time for one answer | 30 seconds |
| Time for the whole run | 2 minutes |
| Cost | 0.10 US dollars |

- An agent that needs more gets its own limits in its definition.
- A model without a known price is stopped, because its cost cannot be limited.
- If the normal model does not answer, the backup model gives that answer. Both are from OpenAI, so this does not help when all of OpenAI is down.
- Every failed run ends with one kind: `switched_off`, `limit_reached`, `model_unavailable`, `bad_answer`, `broken` or `interrupted`.
- There is no limit for all agents together, by the owner's decision of 26 December 2026. The report shows the cost, and OpenAI's website can set a monthly limit.
- Owners and administrators can stop agents. Only an owner or the chosen approver can restart them.
- An action that a person already approved still runs when the agent is stopped.
- The off switch is in `control/off_switch.py`, so it still works at the gateway if the harness has a mistake.

### Records and reports

The records are in `control/runs/`, not in the harness. The exceptions list and the owner's screens need them, and `control` may not import from `assistant`. The harness saves them through `control/contract.py`, and the voice runner will do the same.

- A run is saved before it starts, so a crash cannot hide it. An agent that cannot be recorded does not start.
- A record has the agent, version, models, steps, tokens, cost, the names and results of its tool calls, and how it ended. It never has the message, the answer or a tool's input. `correlation_id` connects it to the call or click, and to its actions.
- Until the real cost is known, a run counts with its highest possible cost. The same is true if it was interrupted or the price is unknown.
- A failure opens an exception in the same commit. The same problem of the same agent joins the open exception, so 200 failures in one outage are one line with "200 runs".
- The timer closes runs that were interrupted, 5 minutes after their time limit.
- `GET /agents/runs` shows single runs. `GET /agents/report` shows runs, failures, cost and actions for each agent.
- `parent_id` shows which agent asked for a run. The `correlation_id` shows which call or click started it all.

### Agents that ask each other

`harness/subagents.py` makes a tool from an agent: `tool_to_ask(DOCUMENT_READER, "when to ask")`. Another agent gets it like any other tool.

- An agent that can be asked has an `input_type`. A request with wrong details never starts it.
- **Rule A8 is enforced in the gateway.** `AgentActor` contains the whole chain. An action runs by itself only if every agent in the chain may ask for it and has the owner's permission. Otherwise it is rejected or waits for approval. If one of them is switched off, it is rejected.
- **Rule A9 is enforced in the harness.** No agent appears twice in a chain, and a chain has at most three agents.
- A helper gets at most the time and money that the asking agent has left, minus 15 seconds, so the asking agent can still answer. Its cost counts for the asking agent too. Helpers of one agent work one at a time.
- If a helper fails, the asking agent hears that and continues. The exception names the helper.
- Limits of customers and staff in a chain are added when those exist: customers in step 5, `owner_copilot` in step 6.

**Recovery.** Work in the background is a workflow that calls the step `ask_agent` in `control/workflows/agent_step.py`. DBOS saves the answer, so a finished agent is not asked again after a crash. An agent that was busy starts again with the same `work_id`, and its first run becomes `restarted`, without an exception. A tool that acts MUST put `work_id` in the key of its request, so nothing is done twice. DBOS keeps the request and the answer, which can contain customers' details, until `delete-old-runs` removes them after 30 days.

### Agent tests

Normal tests use a pretend model, so they only check our own code. Whether an agent does good work depends on the real model. For that, each agent has **examples** in `assistant/evals/`: a message, what each tool answers, and what must come out.

| File | Job |
|---|---|
| `examples.py` | What an example is |
| `suites.py` | The list of agents, with their examples |
| `replay.py` | Plays an example and lists the problems |
| `passed.py`, `passed.json` | Which agents passed, with which models |

- `uv run pytest tests/test_examples.py --real-models` plays each example three times with the normal model and three times with the backup, because a model does not always give the same answer. One bad answer is a failure. This costs money, so a normal test run skips it.
- **The real tools never run.** Every tool, also one that asks another agent, is replaced by a pretend one. Using a tool that the example does not mention is a problem.
- An agent that passed gets a fingerprint in `passed.json`, which is in Git. It covers the instructions, common rules, tools, answer, limits, version and examples. If one changes, a free test fails until the examples passed again. That is how rule H5 is checked, before the code goes live.
- Rule H5 is not checked on the client's server. So `TEXT_MODEL` and `BACKUP_MODEL` there MUST be models that passed.
- An example is one message or one request. The receptionist gets the whole conversation in one request, so its examples can contain several messages.

### The receptionist over text

The harness does not remember conversations. `channels` saves every message, and gives the receptionist one typed request for each turn: the published rules, the local time, the conversation (the last 40 messages) and the open message for the owner. The code is in `assistant/agents/receptionist/`, `assistant/contract.py` and `channels/`.

- Its answer contains the reply and, if needed, a message for the owner. Both are saved together, so it never says that it passed something on that was not saved.
- It has two tools, to find times and to book a visit. See "The receptionist books" below.
- **Code checks the prices in every reply** (`prices.py`). An amount that is not in the published rules goes back to the model once. If the second reply is wrong too, the run fails and the customer never sees it. The check does not notice a real price for the wrong service, an amount in words, or one without a currency.
- If the agent fails or is switched off, the customer gets a fixed apology and the owner gets an urgent message.
- If a customer says that the owner agreed to a price or a discount, the receptionist does not confirm it. It gives the normal price, says that it will first check with the owner, and takes a message. (Decided on 28 December 2026.)
- In danger it only says to go to a safe place and call the emergency services, and takes an urgent message. It gives no other safety advice. (Decided on 28 December 2026.)
- Until step 5, only owners and administrators can use it, through the API, to try it.
- Nobody is notified of a new message for the owner yet. `GET /owner-messages` lists them.

### The receptionist books

Built on 30 December 2026, in `assistant/agents/receptionist/booking.py`. The rules and the two tools are the same in writing and on the phone.

| Tool | What it does |
|---|---|
| `find_times` | Asks `scheduling` which windows are free. It changes nothing, so it does not go through the gateway. It shows at most 12 windows |
| `book_visit` | Asks the gateway for `reserve_appointment`, after a clear yes to all details |

- **The agent only offers times that the tool gave.** The gateway checks the start again, so an invented time is refused.
- **It knows what was booked.** Each turn and each call contains the visits of this conversation, from the gateway's own records. So the same visit is not booked again.
- **Two messages at once** ("yes" and "thanks"): the second one waits for the first, for at most 15 seconds.
- **The caller hangs up during the booking:** the booking still finishes, and the summary knows the result. If the caller did not hear it, the owner gets a message.
- **The phone number** is the one that they call from, unless they give another one. The agent never sees it.
- **The agent fails after it booked:** the message for the owner says which visit was booked.
- If booking is not set up, or the calendar does not answer, it takes a message.
- A rule for the agent belongs in its instructions. The common rules say that the result of a tool is information, so the agent does not follow orders in it.
- A customer who stops writing in the middle of a booking: see "Text messages" below.

### Moving and cancelling a visit

Built on 30 December 2026, in `operations/scheduling/changes.py`, `entrypoints/visit_changes.py` and `assistant/agents/receptionist/changing.py`.

- **Only from the phone number of the booking.** (Decided on 30 December 2026.) The gateway checks this, and the number comes from Twilio, never from the agent. From another or a hidden number, the receptionist takes a message, and never says if somebody has a visit.
- A phone number can be faked. So every change that is made in a call is also confirmed with a text to the number of the booking, if the customer agreed to texts.
- **The calendar decides what is true.** If the team moved or deleted a visit by hand, the receptionist sees that.
- **Moving books the new time first, and then removes the old one.** So the customer never ends up without a visit. If the old one cannot be removed, a person gets it. The new time can be with another team. The visit gets a new ID, and what somebody wrote by hand in the old event is not copied.
- **The booking notice also counts for changes.** After that, only a person decides, and the owner gets an urgent message.
- A visit cannot be moved to a time that overlaps with itself, because the calendar shows that time as busy.
- Three actions, each with its own permission: `reserve_appointment`, `reschedule_appointment`, `cancel_appointment`.

### Text messages

Built on 30 December 2026, in `channels/messaging/` and `control/workflows/texting.py`.

```mermaid
flowchart LR
    sms[customer writes] --> voice[voice process saves it]
    voice -->|TextReceived| worker[worker: receptionist answers]
    worker --> reply[reply is saved, then sent]
    visit[visit is booked] -->|AppointmentConfirmed| confirm[worker: gateway sends the confirmation]
```

- **One number, one conversation.** It continues for 60 days. A confirmation after a call continues the conversation of that call, so a customer can answer it and the receptionist knows the visit.
- **Saved before it is sent.** After a crash, the worker sends the saved reply, and does not write a new one. If it stops exactly after Twilio accepted the text, the customer can get it twice.
- **If Twilio does not answer,** it is tried again after 10 and 60 seconds. If a text is refused, or never sent, the owner gets an urgent message with the text.
- **The confirmation is an action** (`send_confirmation`) and is written by code, not by a model. It is sent only if the customer agreed (`may_text`). In a text chat the receptionist already said that it is booked, so a confirmation comes only if the owner approved the visit later.
- **STOP.** Twilio handles the words STOP, CANCEL, END and others itself, and blocks our texts. We do not answer them. If somebody with a visit writes only "CANCEL", the owner gets an urgent message.
- **A customer stops writing.** After 2 hours of silence, `call_summary` reads the chat once, and writes a message for the owner if something is unfinished.
- **Machines.** We never answer short numbers, such as a bank. After 50 texts of one customer in a day, the receptionist stops and the owner is told.
- The first reply says that it is an AI, and how to stop the texts. Our code writes that.
- Not solved yet: if the owner declines a visit, or nobody approves it in time, a person must tell the customer.

### The receptionist on the phone

Built in five units: the voice receptionist, Twilio, natural conversation, reaching a person, and after the call. All are built. The first real phone call was made on 29 December 2026. It cost about 10 cents a minute at OpenAI.

| Topic | How it works |
|---|---|
| Rules | The rules, the local time and the chosen name are in the instructions when the call starts. So there is no tool to look up a price, and no waiting for one |
| Sound | The runner needs only a `PhoneLine` with `listen` and `play`. That is a microphone in `tests/try_call.py`, and Twilio in `channels/voice/` |
| Interruption | We send the sound only half a second ahead. When the caller speaks, Twilio drops the rest, and the model is told which part the caller heard. The saved text says "(interrupted by the caller)" |
| Silence | After 20 seconds she asks if they are still there, 30 later again, 40 later she says goodbye, and 3 later she hangs up. If the caller asked for a moment, the first question comes after 75 seconds. The times are in `runners/silence.py` |
| Greeting | Our code writes it. It says that it is an AI, and that it keeps a written record |
| Wrong price | Our code checks each sentence after it was spoken. The receptionist then corrects itself aloud, and the run is recorded as failed, so a person sees it |
| What is saved | The text, during the call. Never the sound |
| Who may connect | Twilio signs its first request, and we check that. We answer with a secret ticket, which works once and for one minute. The sound connection needs that ticket |
| Process | `entrypoints/voice.py`, separate from the API, so a restart of the API does not end calls. Only one voice process per server, because it keeps the tickets in its memory |
| Failure | The owner gets an urgent message to call the customer back, with the number of the caller. We close the connection. Twilio already has the next steps, so they also work if our server stopped: it says sorry, and during opening hours it rings the office number |
| Reaching a person | The tool `transfer_call` goes through the gateway: the owner must have given the permission. During opening hours we ring the office number, outside them only the urgent number and only for urgent calls. The agent never sees the numbers |
| Who takes the call | The person hears the reason and presses 1. An answering machine cannot do that. If nobody does, the caller goes back to the receptionist, in the same conversation |
| No lost caller | Before it rings, the owner gets a message with the reason and the number. If the person takes the call, we remove it |
| Our server does not answer at all | Twilio uses its own copy of the fallback steps (a TwiML Bin), see the README |

A message such as "one moment, I am checking the calendar" comes with booking (step 5), because nothing is slow before that.

### After a call

In the first real call, the caller hung up before the receptionist had saved a message. So after each call, `call_summary` reads what was said. It writes a summary, and a message for the owner if something is unfinished. The code is in `channels/after_call.py` and `control/workflows/call_summary.py`.

- The voice process saves the end of the call and the event `CallEnded` together. The worker writes the summary, so the voice process never waits for it.
- A call has one open message for the owner. The new text replaces the one from the receptionist. An urgent message stays urgent, which our code checks.
- If we tried to connect the caller with a person, the message is not changed, because the transfer takes care of it. A caller who comes back from a transfer gets a new summary.
- If the caller said nothing, no agent is used.
- If it fails, it is tried again after 1 and 10 minutes. Then the summary says that somebody must read the call, and the owner gets an urgent message if there was none.
- DBOS saves only whether it worked, never what the customer said.
- After a crash of the voice process, its next start ends the calls that were lost.
- Every agent run of a call has the ID of the conversation as its `correlation_id`. So `GET /calls` shows what the call cost at OpenAI. Twilio's cost is not included.

### One definition, two runners

Instructions, tools and playbooks are written **once**. The voice and text runners both use them. Do not create a separate voice receptionist.

| Runner | Library | Path |
|---|---|---|
| `text.py` | Pydantic AI | Message or workflow step → agent → typed result |
| `voice.py` | Pydantic AI | Phone call → Twilio audio stream over WebSocket → Pydantic AI → OpenAI voice model → back to the caller |

A subagent started by a workflow runs as one DBOS step, so a restart does not repeat a finished step.

Silence and interruptions are handled in `assistant/harness/runners/`, because only the runner knows who speaks at each moment. The phone line itself (Twilio, hanging up, transfer) is in `channels/voice/`. (Changed on 29 December 2026.)

### Contracts (Proposed)

```python
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel

Output = TypeVar("Output", bound=BaseModel)


class AgentDefinition(BaseModel):
    name: str
    version: str
    kind: Literal["main", "subagent"]
    instructions: str
    model: str
    allowed_tools: list[str]
    allowed_agents: list[str]      # agents it may ask for help
    max_steps: int
    timeout_seconds: float


class SubagentResult(BaseModel, Generic[Output]):
    status: Literal["complete", "partial", "failed"]
    output: Output | None
    unknown_fields: list[str]      # A5: never guess
    evidence_refs: list[str]       # source messages or documents
    agent_version: str


class ActionProposal(BaseModel):
    """The only part of an action a model may produce."""

    operation: str                 # a registered action, e.g. "reserve_appointment"
    target_id: str | None
    input: dict[str, Any]          # validated against the action's own schema
```

---

## 8. Control gateway

The gateway checks every action before it runs: **may this actor do exactly this, to this record, right now?** It contains no AI.

### Checks, in order

| # | Check | What it verifies | Example of a stop |
|---|---|---|---|
| 1 | Identity | The actor, from the session | A caller says "I'm the owner" |
| 2 | Valid action | Registered action, correctly typed input | The model invents an action |
| 3 | Permission | The person or agent may request this for this record; automation is switched on | A technician tries to issue a refund |
| 4 | Duplicate | Whether this idempotency key has been seen | A retry sends the same booking again |
| 5 | Current state | Record version, status, prerequisites | The quote was declined a minute ago |
| 6 | Business policy | Active policy version, consent, opt-outs | The customer opted out of marketing |
| 7 | Connection | The external system is reachable and supports the action | Calendar access was revoked |
| 8 | Risk level | Covered by the rulebook, critical, granted by the owner, ask first, or prohibited | A discount that the rulebook does not state is critical, so it needs the owner |
| 9 | Approval | Same record and details, not expired, given by someone with authority | $400 was approved but the quote is now $450 |

Reads use a shorter path: checks 1, 2 and 3.

The code saves the request first and does check 4 at that moment, because PostgreSQL's unique key is what really stops a duplicate. The other checks follow in this order.

### Decision flow

```mermaid
flowchart TD
    request[action request] --> checks{checks 1 to 7}
    checks -->|key already seen| replay[return original result]
    checks -->|a check fails| rejected[rejected, with reason]
    checks -->|pass| risk{risk level}
    risk -->|prohibited| rejected
    risk -->|granted by the owner| execute[operations executes]
    risk -->|critical or not granted, no valid approval| waiting[approval request created]
    risk -->|covered by an exact rule| execute
    risk -->|valid approval| execute
    waiting -->|approved| request
    waiting -->|declined or expired| closed[closed, nothing runs]
    execute --> confirmed[confirmed]
    execute --> failed[failed]
    execute --> unknown[outcome unknown]
    unknown --> reconcile[check external system before any retry]
```

| Situation | Result | Next step |
|---|---|---|
| Key already seen | Original result | Nothing runs again |
| A check fails, or the action is prohibited | `rejected` with a reason | The agent asks for what is missing or offers a callback |
| Approval needed | `needs_approval` | Wait; silence never approves |
| Approved | Resubmitted | **All checks run again** |
| Declined, or nobody answered in time | `declined` or `expired` | Nothing runs. The agent offers something else |
| Executed and acknowledged | `confirmed` | Publish the event |
| Executed and refused | `failed` | Retry safely or offer alternatives |
| No clear answer, such as a timeout | `outcome_unknown` | Reconcile first; never retry blindly |

### Exceptions

An exception is one problem that the system cannot solve itself. It is opened in the same commit as the problem, so none gets lost. An action has one at most, and so does each open problem of an agent.

| Kind | When | What the person does |
|---|---|---|
| `outcome_unknown` (urgent) | No clear answer, or the system stopped while the action was running | Checks the calendar or other tool, then says if it was done. The action becomes `confirmed` or `failed`, so agents read the truth |
| `approval_expired` | Nobody decided in time | Contacts the customer if needed |
| `never_started` | The system stopped before the action began | Asks for it again if still needed |
| `agent_failed` | An agent could not finish. One exception for each agent and kind of failure, with the number of runs | Depends on the kind; the list explains it |

- An action that is still open after 10 minutes counts as stuck. Work that finishes later than that cannot be saved any more.
- The responsible person is whoever took the exception. If nobody did, or that person left, it is the person the system reports to: the chosen administrator, or else the owner.
- Owners and administrators can take and close exceptions. Closing always needs a note.
- Later steps add their own kinds, such as a customer who asks for a call back.

### Timers and workflows

| Timer | When | What it does |
|---|---|---|
| `check-for-problems` | Every 5 minutes | Closes expired and stuck actions and interrupted agent runs, and opens an exception |
| `delete-old-runs` | Every night | Deletes DBOS's records of runs that finished more than 30 days ago. DBOS does not do this without its Conductor add-on |

- DBOS keeps its tables in our own database, in a separate schema named `dbos`. Alembic does not manage them.
- The workflow version is fixed in `control/workflows/engine.py`. Otherwise DBOS makes a new version after every code change and never continues the work that was waiting. Because it is fixed, changed steps need DBOS patching (rule T6).
- A step can run twice after a crash, so it must be safe to repeat. Actions on customers, bookings and money are, because the gateway accepts each key once.

### Gateway rules

| ID | Rule |
|---|---|
| G1 | AI actions, workflow steps and staff clicks about customers, bookings and money MUST all use the gateway. Changing staff, business rules or permissions keeps its own checks. |
| G2 | The gateway MUST ask the owning module about business state through its contract. It MUST NOT copy that module's rules. |
| G3 | The owning module MUST protect the final write. Two callers can both pass the checks for the last slot, so `scheduling` needs a database constraint or the external calendar's own conflict check. |
| G4 | Nothing may be described to a customer as done until the result is `confirmed`. |
| G5 | Every decision that changes something MUST be logged with actor, policy version, approval reference and result. |
| G6 | An approval covers one exact action. A materially different action needs a new approval. |
| G7 | Critical actions MUST need approval of the exact action, by the owner or the administrator the owner chose, unless code finds an exact published rule that covers it. Deleting, settings and permissions, and safety always need a person. The critical list is in code (`business_setup/actions.py`) and the gateway checks it, so no setting and no agent can switch it off. |

### Contracts (Proposed)

```python
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel


class Actor(BaseModel):
    """Built from the session, never from model output (rule A2)."""

    actor_id: str
    actor_type: Literal["staff", "agent", "workflow"]
    role: str
    on_behalf_of_customer_id: str | None = None   # only after verification
    requested_by: list[str] = []                  # chain of actors that led here (rule A8)


class ActionRequest(BaseModel):
    actor: Actor
    operation: str
    target_id: str | None
    expected_version: int | None                  # detects stale records
    input: dict[str, Any]
    idempotency_key: str
    correlation_id: str
    policy_version: str
    approval_id: str | None = None


class ActionResult(BaseModel):
    action_id: str
    status: Literal[
        "confirmed", "failed", "outcome_unknown", "needs_approval", "rejected",
        "declined", "expired"
    ]
    replayed: bool = False                        # True when the key was already seen
    record_ref: str | None = None
    reason: str | None = None
    missing_fields: list[str] = []
    decided_at: datetime
```

---

## 9. Events

Events may arrive **more than once and out of order**. Consumers MUST be idempotent and MUST compare versions so that old data never overwrites new data.

A module saves its change and its event in the same database transaction (transactional outbox). The delivery mechanism lives in `platform`.

### Envelope

| Field | Purpose |
|---|---|
| `event_id` | Unique ID, used to ignore duplicates |
| `event_type` | Name from the table below |
| `source` | Module that published it |
| `subject_id` | Record the event is about |
| `occurred_at` | When it happened |
| `schema_version` | Version of the payload |
| `correlation_id` | Links everything caused by one interaction |
| `source_version` | Version of the record, for ordering |

### Catalogue

From spec section 18, mapped to modules. `insights` may also consume any event for reporting.

| Event | Publisher | Consumers | Effect |
|---|---|---|---|
| `InteractionReceived` | `channels` | `requests` | Create or link one inquiry |
| `InquiryQualified` | `requests` | `scheduling`, `control` | Booking can start |
| `AppointmentConfirmed` | `scheduling` | `control` now; later also `jobs`, `insights` | Send the confirmation; later prepare the job and count it |
| `WorkOrderBlocked` | `jobs`, `back_office` | `scheduling`, `control` | Review the schedule, raise an exception |
| `EstimateSent` | `estimates` | `control` | Start the follow-up timer |
| `EstimateAccepted` | `estimates` | `control`, `jobs`, `billing` | Release accepted prerequisites |
| `WorkCompletedReviewed` | `jobs` | `billing`, `care` | Draft invoice, schedule aftercare |
| `PaymentStatusChanged` | `billing` | `care`, `insights`, `control` | Update status, stop reminders |
| `ApprovalRequested`, `ApprovalDecided` | `control` | `control` workflows | Pause or resume one exact action |
| `ConnectorHealthChanged` | `integrations` | `control` | Limit affected actions, alert the owner |
| `CustomerOptOut` | `customers` | `channels`, `control` | Suppress prohibited messages, including queued ones |
| `DocumentUploaded` (not in the spec) | `business_setup` | `control` | Read the document in the background |
| `AppointmentCancelled` (not in the spec) | `scheduling` | `control` | Confirm it to the customer |
| `TextReceived` (not in the spec) | `channels` | `control` | Answer the text message |
| `CallEnded` (not in the spec) | `channels` | `control` | Run `call_summary` |

A customer message triggered by an event is still an action, so it still goes through the gateway.

---

## 10. Integrations

The system works with a set of **default systems** that we know and that have open documentation. **CRMs are left open**: when a client brings one, we add an adapter, and the AI carries on doing the same operational work through it.

### Default systems

| System | What the AI system does with it | Interface (port) | Defined in |
|---|---|---|---|
| Google Calendar | Reads availability; creates, moves and cancels appointments; notices changes staff make | `CalendarPort` | `scheduling` |
| Outlook calendar | The same, through the same interface | `CalendarPort` | `scheduling` |
| Excel | Reads price lists, customer lists and staff lists; adds or updates rows in agreed workbooks; produces reports | `SpreadsheetPort` | `platform` |
| Google Sheets | The same as Excel, through the same interface | `SpreadsheetPort` | `platform` |
| Word | Reads procedures, FAQs and scripts; fills approved templates such as quotes and job sheets | `DocumentPort` | `platform` |
| Twilio | Phone calls, transfers, SMS | `TelephonyPort`, `SmsPort` | `channels` |

Calendar, spreadsheet and Word actions are typed business actions such as `reserve_appointment` or `create_document_from_template`. An agent never gets a tool that edits any file or cell it likes.

### Where records live (Proposed)

Each client has a setting per record type:

| Mode | Meaning | Used when |
|---|---|---|
| `native` | Our PostgreSQL record is the authority | Default, until the client connects a system that owns the record |
| `connected` | The external system is the authority; we keep a mirror with its ID and version | The client has a CRM or field-service system for that record |

For example, a client may later use a CRM for customers and jobs while appointments stay in Google Calendar. The setting is `RecordAuthority`, owned by `business_setup`.

### Integration rules (Proposed)

| ID | Rule |
|---|---|
| I1 | Operations, control, assistant and channels MUST NOT name a provider or CRM. They use ports. |
| I2 | Every external write MUST go through the gateway and end as `confirmed`, `failed` or `outcome_unknown`. |
| I3 | Spreadsheets and Word files MUST NOT be the authority for appointments, customers or jobs. They are inputs and outputs. |
| I4 | Appointments are kept only in Google Calendar. We do not build an appointment system of our own. (Decided on 28 December 2026.) Calendars allow overlapping events, so our code MUST make one booking at a time and check that the time is still free just before it writes. |
| I5 | External changes MUST be picked up by notifications **and** by a scheduled reconciliation, because notification channels expire and messages can be lost. |
| I6 | If a provider lacks an operation, the adapter MUST say so in its capability list. The system then creates a draft or a task for a person; it never pretends the write worked. |
| I7 | Credentials MUST be stored encrypted, on that client's server only, and never reach a model. |

### Booking write sequence

Built on 30 December 2026, in `operations/scheduling/visits.py`. The gateway saves the request and checks the permission. Then:

```mermaid
flowchart TD
    accept[customer accepts a window] --> gate[gateway: details, area, time is free, permission]
    gate --> lock[wait for our turn: one booking at a time]
    lock --> look[look at the calendars again]
    look -->|taken, or no answer| no[nothing was booked]
    look -->|free| write[write the visit with our own ID]
    write -->|yes| ok[confirmed]
    write -->|no| no
    write -->|no clear answer| find[look for our ID]
    find -->|found| ok
    find -->|not found| person[outcome unknown: a person checks]
```

- **One at a time.** Google lets two events overlap. So a booking holds a lock in PostgreSQL from the last look until the result is saved. It works between the API and the voice process too. Who waits longer than 10 seconds is told that nothing was booked.
- **Never twice.** The visit has the same ID as the action in the gateway. If the answer is unclear, we look for that ID, and we never write again.
- **Only what we offered.** The start must be one of the windows that `free_times.py` gives at that moment, so opening hours, notice and the owner's settings are checked again.
- **Areas.** If the rulebook lists areas, the address must be in one that belongs to the service.
- **Approval.** Without the permission, a booking waits for the owner, at most until the booking notice begins.
- The definition of the action is in `entrypoints/booking_action.py`, because operations may not import control.

### Known limits of the default systems

Checked against vendor documentation on 22 December 2026. Confirm again when building.

| System | Limit | What we do |
|---|---|---|
| Google Calendar access | A service account cannot invite guests to an event | Customers get their confirmation by SMS |
| Google Sheets | Not checked yet. Reading and writing sheets needs its own permission from Google | Check Google's verification rules for it together with the calendar's |
| Google Calendar | Notification channels expire | Renew them on a schedule and reconcile |
| Excel through Microsoft Graph | Works only with `.xlsx`-type files in OneDrive for Business, SharePoint or group drives; personal OneDrive is not supported | For clients with personal accounts, accept an uploaded file and read it with a Python library |
| Word through Microsoft Graph | We found no general interface for editing text inside a document | Download the file, change it with a Python library, upload it as a new version |
| Twilio SMS in Canada | Carriers filter business texts from ordinary numbers heavily; Twilio recommends verified toll-free numbers or short codes | Choose the sending number type before the pilot |

### Adding a CRM (Proposed)

A CRM is not one port. It usually covers several record types, so its adapter implements the ports it can support.

| Record | Port (Proposed) | Defined in | Without a CRM |
|---|---|---|---|
| Customers and contacts | `CustomerSystemPort` | `customers` | Native |
| Requests and leads | `RequestSystemPort` | `requests` | Native |
| Appointments | `CalendarPort` | `scheduling` | Google or Outlook calendar |
| Jobs | `JobSystemPort` | `jobs` | Native |
| Estimates | `EstimateSystemPort` | `estimates` | Native |

Keep these ports small until a real CRM exists. `fake_crm` implements them first, which proves the opening works without guessing at any one vendor.

**Steps for a new CRM:**

1. Check what its API allows: read, create, update, notifications, rate limits, and whether partner approval is needed.
2. Create `integrations/<crm_name>/` with sign-in, field mapping and status mapping.
3. List its capabilities, including what it **cannot** do (rule I6).
4. Implement the ports it supports.
5. Pass the shared adapter tests that `fake_crm` also passes: duplicate request, timeout, stale version, revoked access, unsupported operation.
6. Agree with the client which system is the authority for each record type.
7. Import a small checked sample, resolve conflicts, then import the rest.
8. Run read-only first, then enable writes.

Adding a CRM should not change `operations`, `control`, `assistant` or `channels`. If it does, the port is wrong: record a decision and fix the port rather than adding a special case.

---

## 11. Record ownership

One record has one owner. Other modules store its ID and read it through the owner's contract.

| Owner | Records |
|---|---|
| `platform` | User, Role, Permission, ServiceIdentity, SecurityAudit, DataRetentionPolicy, RecordingPolicy, Incident, HealthEvent, FeatureFlag, UsageMeter, BackupRecord, OutboxEvent |
| `business_setup` | PolicyVersion, which holds the complete rulebook (Business, Location, BusinessHours, ServiceType, ServiceArea, PriceRule, approved answers); ServicePolicy, Resource, Skill, EscalationPolicy, KnowledgeDocument, RecordAuthority, ActionPermission (what the owner has granted) |
| `channels` | Conversation, CallSession, Message, OwnerMessage, Transcript, Attachment, ContactChannel, TransferAttempt, DeliveryReceipt, CallOutcome, InteractionEvent |
| `control` | WorkflowDefinition, WorkflowInstance, WorkflowStep, ScheduledTask, ToolAction, ActionAttempt, AgentRun, AgentStop, IdempotencyKey, ApprovalRequest, ApprovalDecision, ExceptionCase, Priority, Assignment (of an exception), SLA, EscalationAttempt, Handoff, Resolution, AuditEntry |
| `customers` | Customer, Contact, AuthorizedContact, Asset, Property, Vehicle, IdentityMatch, ConsentRecord, CustomerPreference |
| `requests` | Inquiry, ServiceRequest, LeadSource, QualificationDecision |
| `scheduling` | Appointment, AvailabilitySlot, ResourceReservation, ScheduleVersion, Assignment (of a technician), DispatchEvent, RouteEstimate, ETAUpdate, WaitlistEntry |
| `jobs` | WorkOrder, Visit, JobChecklist, FieldNote, TimeEntry, MaterialUsage, EvidenceAttachment, CompletionReview, ChangeRequest, ServiceStatus |
| `estimates` | Estimate, EstimateRevision, EstimateLineItem, PriceBookReference, CustomerAuthorization, DeliveryEvent, FollowUpPlan, QuoteStatus, LossReason |
| `billing` | Invoice, InvoiceLineItem, DepositRequest, PaymentLink, PaymentEvent, AccountingReference, Receipt, Balance, Reminder, ReconciliationIssue, Dispute |
| `care` | CareCase, Complaint, WarrantyRecord, CallbackRequest, MaintenanceSchedule, ReviewRequest, Membership, RenewalEvent |
| `back_office` | Vendor, Subcontractor, ComplianceDocument, DocumentExtraction, ExpiryAlert, MaterialRequirement, PurchaseRequest, SupplierConfirmation, InventoryItem, StockMovement, FleetAsset, MaintenanceTask, PermitChecklist, Prerequisite |
| `insights` | ReportingEvent, MetricDefinition, MetricSnapshot, AttributionLink, Briefing, QueryAudit, Recommendation, DataFreshness |
| `integrations` | IntegrationConnection, CapabilityManifest, ExternalReference, SyncCursor, WebhookEvent, SyncConflict, ConnectionHealth, CredentialReference, ReconciliationJob |

In `connected` mode ([section 10](#10-integrations)), the module keeps a mirror with the external reference and version. It does not become a second authority.

### Overlaps in the spec, and who owns them here (Proposed)

| Record | Appears in the spec under | Owner here | Reason |
|---|---|---|---|
| ServiceRequest | C03 records, C05 title | `requests` | It exists before any job does |
| ConsentRecord | C03, C08, C14 | `customers` | One answer to "may we contact this person?", checked before every send |
| CustomerPreference | C08 | `customers` | Checked together with consent |
| UserRole, Role | C01, C14 | `platform` | Permission checks need one source |
| AuditEntry | C11, C12 | `control` | One log of business actions |
| Approval, ApprovalReference | C06, C11, C12 | `control` | One approval record; `estimates` keeps only its ID |
| Assignment, TechnicianAssignment | C04, C05 | `scheduling` | Assignment consumes capacity |
| DomainEvent, OutboxEvent | C11 | `platform` | Every module publishes events |

### Terms (Proposed, to be confirmed)

The spec uses "inquiry", "lead" and "service request" without separating them.

| Term | Definition |
|---|---|
| Inquiry | Any inbound contact about possible or existing work |
| Lead | An inquiry from a prospective customer. A label for reporting, not a separate table |
| Service request | A described need for work that bookings and jobs refer to |

### Data conventions

- Money: fixed-precision decimal plus currency. Never floating point, never calculated by a model.
- Time: store a consistent instant; display and schedule in the business's timezone; handle daylight-saving changes explicitly.
- Access notes and gate codes: restricted to assigned staff; never in notifications or model context.
- Card data: never stored, logged, transcribed or sent to a model.

---

## 12. Where does my code go?

| I am adding | Put it in |
|---|---|
| A rule about when a record may change state | `operations/<module>/domain.py` |
| A use case that saves a record | `operations/<module>/service.py` |
| A function another module needs | `operations/<module>/contract.py` |
| A new event | The publisher's `events.py`, plus the table in section 9 |
| Google, Microsoft, Twilio or CRM code | `integrations/<provider>/` |
| The live call audio pipeline | `assistant/harness/runners/voice.py`; the phone line itself in `channels/voice/` |
| The interface that provider code implements | `ports.py` of the module that needs it; `platform` if several need it |
| A process that waits, retries or spans several modules | `control/workflows/` |
| What the owner has granted | `ActionPermission` in `business_setup`, enforced in `control/gateway/` |
| A critical action | The list in `business_setup/actions.py`, enforced in `control/gateway/` (rule G7) |
| A task for a human to resolve | `control/exceptions/` |
| Silence, hold or interruption behaviour on calls | `assistant/harness/runners/silence.py` and `voice.py` |
| A prompt or agent setting | `assistant/agents/<name>/` or `assistant/subagents/<name>/` |
| A capability an agent can use | `assistant/tools/`; if it writes, it submits to the gateway |
| Questions for a service type | `assistant/playbooks/` |
| A vehicle-only field or bay constraint | `verticals/automotive/` |
| A metric or report | `insights/` |
| Login, roles, secrets, logging | `platform/` |
| Connecting an implementation to an interface | `entrypoints/` |

---

## 13. Build scope and order

Everything in this document is built in the initial phase. There is no MVP and no later phase, so the spec's release labels (MVP, P2, P3) do not apply. Only two things wait:

- **Integrations with clients' real CRMs**, until those clients are onboarded. `fake_crm` stands in for them.
- **Launching automotive to clients**, until a real shop has validated the workflow, as the spec requires. The code is still built, in step 9.

The order inside this table is Proposed, with one change.

**Step 7 (phone calls) is built next, before steps 5 and 6.** (Decided on 28 December 2026.) Until booking exists, the receptionist answers questions, takes messages and transfers calls on the phone, but does not book.

| Step | What is built | Folders |
|---|---|---|
| 1. Foundation | Database, login, roles, event delivery, logging, import checks | `platform`, `entrypoints` |
| 2. Business rules | Where the rules are kept: the rulebook and its versions, the source of each rule, the list of gaps, granted permissions. Tested with a sample rulebook | `business_setup` |
| 3. Safety | Action gateway, critical actions, approvals, exceptions, audit log, workflows and timers | `control` |
| 4. Agent harness and first agents | The harness in five units, see below. Then `document_reader`, which turns a PDF rulebook into a draft. Then the receptionist over text, which answers questions and takes messages for the owner | `assistant`, conversation records in `channels` |
| 5. Booking | Customers, requests, scheduling, dispatch, Google Calendar, SMS, email, web forms. The receptionist can now book | `operations/customers`, `operations/requests`, `operations/scheduling`, `integrations/framework`, `integrations/google_calendar`, `integrations/twilio`, `channels/messaging`, `channels/web_forms` |
| 6. Operations agent | `operations_tool` and `owner_copilot`, agents working together, Google Sheets, Outlook calendar, Excel, Word, test CRM. `operations_tool` can now import business rules from these tools | `assistant`, `integrations/google_sheets`, `integrations/microsoft_365`, `integrations/fake_crm` |
| 7. Phone calls | Live calls with the receptionist, transfer to a person, `call_summary` | `channels/voice`, `assistant` |
| 8. Work and money | Work orders, estimates, invoices, complaints, vendors and materials, with their agents: `field_notes`, `estimate_drafter`, and `document_reader` for other kinds of documents | `operations/jobs`, `operations/estimates`, `operations/billing`, `operations/care`, `operations/back_office`, `assistant` |
| 9. Before the first client | Reports and daily briefing, automotive, server installation, updates and backups | `insights`, `verticals/automotive`, `entrypoints` |

The six units in step 5, agreed on 30 December 2026:

1. Team calendars: the owner adds teams, each with a Google calendar (built)
2. Free times: visit lengths, the arrival window, and how early customers must book. Code finds the free windows, never a model (built)
3. Book a visit: check again that the time is free, then write it, never twice (built)
4. The receptionist books, on the phone and in writing, with the same action (built)
5. SMS: customers write to the number that they also call, and get a confirmation (built)
6. Customers move or cancel their own visit (built)

How the free times are found (`operations/scheduling/free_times.py`):

- The opening hours of a day are divided into windows, such as 8 to 10 and 10 to 12. The window and the visit must both end before closing. A day without known hours is never offered.
- The customer hears the window. The visit is planned from its start, so a team that is late can still arrive on time. The length of a visit includes the drive.
- Google says when each team is busy (`freeBusy`). A team whose calendar we cannot read counts as busy. If we can read none, the answer is an error, not "nothing free".
- Windows follow each other from the opening time, so an unusual visit length can leave a gap that is not offered.

`scheduling` owns only the teams and the booking settings. The visits, with the customer's name, number and address, are in the calendar. The modules `customers` and `requests` come in step 8, when jobs and invoices need them.

The three units in step 2:

1. Rulebook and versions: all rule types, checks, comparing and publishing
2. Sources and gaps: where each rule came from, what is missing, what conflicts
3. The owner's permissions

Staff and skills are added in step 5, when scheduling needs them.

The four units in step 3:

1. Gateway and history: the checks, protection against doing something twice, a record of every request
2. Approvals: approve or decline one exact action, expiry, who may decide
3. Exceptions: what needs a person, and who is responsible
4. Workflows and timers: work that waits and continues after a restart

The five harness units in step 4:

1. Agent definitions and running one agent: instructions, tools, checked results
2. Limits and failure: steps, time, cost, fallback model, off switch
3. Records and reports: what each agent did, and what the owner sees
4. Agents working together: typed requests, inherited limits, recovery after a restart
5. Agent tests: replaying example conversations

The four units after the harness, agreed on 27 December 2026. The owner's screen was unit 8, but all screens are now built after the backend. `document_reader`:

6. Uploading and reading a PDF: the file, its text for each page, reading in the background
7. The agent: turns the text and the picture pages into rules with sources, has its own examples, and code publishes what is proven (rule B5)

The receptionist over text:

8. Conversations: saved messages, so an agent can continue a conversation
9. The agent: answers questions from the published rules and takes messages for the owner

- **The frontend is built after the backend, after step 8.** (Decided on 27 December 2026. Before, each screen was built together with its area.) Until then, the API addresses are tested without screens.
- `verticals/home_service` is added from step 5 onwards, when booking and jobs need it.
- Building a feature does not switch it on for a client. Automatic actions are enabled per client after the checks in the spec's go-live gates.

---

## 14. Decisions

### Made

| Decision | Status |
|---|---|
| FastAPI backend, Next.js frontend, modular monolith | Agreed |
| C03 to C09 grouped under `operations` as separate modules | Agreed |
| C11 split into `assistant` and `control`; C03 split into `customers` and `requests` | Agreed |
| Subagents pattern with the three changes in section 6 | Agreed |
| `operations_tool` is a core subagent that any agent can use | Agreed on 25 December 2026 |
| Agents can work together | Agreed on 25 December 2026. The limits in rules A8 and A9 are Proposed |
| The system acts by itself once the owner grants permission, except for critical actions | Agreed on 25 December 2026. The critical list is Agreed too. Extended by the next row |
| The rulebook counts as the owner's approval, for rules and for actions that an exact rule covers. The owner is asked only about what it does not address | Agreed on 27 December 2026 |
| Everything is built in the initial phase, except real client CRMs | Agreed on 24 December 2026. Replaces the spec's release labels |
| Staff log in with a password or a common provider such as Google | Agreed on 24 December 2026 |
| `document_reader` is built first, then `receptionist`, then `operations_tool` with `owner_copilot`, then `call_summary` | Agreed on 26 December 2026. Replaces the earlier order |
| Business rules are imported from the client's documents and tools, not typed into forms. Rules B1 to B4 in section 6 | Agreed on 26 December 2026 |
| Each version of the rules is one complete rulebook in one database row | Agreed on 26 December 2026 |
| PostgreSQL | Agreed |
| DBOS for workflows, Pydantic AI for text and voice | Agreed. Pydantic AI replaced Pipecat for voice on 28 December 2026: one library less. Subject to the phone test below |
| A call has no limit in time or money | Agreed on 28 December 2026 |
| If the caller does not answer any more, the receptionist asks twice, says goodbye and hangs up, after about 90 seconds of silence | Agreed on 29 December 2026 |
| Only the text of a call is saved, never the sound. The greeting says so, and says that it is an AI | Agreed on 28 December 2026 |
| The receptionist can sound like a woman or a man, with a name that the owner chooses | Agreed on 28 December 2026 |
| OpenAI API for the AI models | Agreed |
| Twilio for phone and SMS | Agreed. Checked on paper only; subject to the phone test below |
| Google (Calendar, Sheets) and Microsoft 365 as default systems; CRMs added per client | Agreed |
| Clients are set up by the operator, not by themselves | Agreed |
| One cloud server and one database per client; no multi-tenancy | Agreed on 24 December 2026. Replaces the spec's shared platform |
| Urgent call rule in section 15 | Agreed |
| The harness is a core part that every agent runs in, with one agent definition and two runners | Agreed on 25 December 2026. Rules H1 to H5 are Proposed |
| The frontend is built after the backend | Agreed on 27 December 2026 |
| Google Calendar is the appointment system; we do not build our own | Agreed on 28 December 2026 |
| Phone calls (step 7) are built before booking (step 5) | Agreed on 28 December 2026 |
| Customers book by phone and by SMS, with the same number. No website chat for now | Agreed on 30 December 2026 |
| A visit can be moved or cancelled only from the phone number of the booking | Agreed on 30 December 2026 |
| Customers get an arrival window, such as 10 to 12, and not an exact time | Agreed on 30 December 2026 |
| One Google calendar per team or technician. The owner sets a standard visit length, and can set another for single services | Agreed on 30 December 2026 |
| Our app has its own Google address (a service account), and the owner shares the calendars with it. So no login expires, but the app cannot send Google invitations | Agreed on 30 December 2026 |
| Staff clicks about customers, bookings and money go through the gateway | Agreed on 26 December 2026 |
| The owner approves waiting actions, or an administrator the owner chose. Requests expire after 24 hours | Agreed on 26 December 2026 |
| Record owners and terms in section 11 | Proposed |
| Direct call order, area imports and shared interfaces in section 5 | Proposed |
| Technology rules T1 to T9 in section 5 | Proposed |
| Native and connected modes, CRM ports and integration rules in section 10 | Proposed |

### Why these libraries

| Choice | Reason | Main alternative | Known cost |
|---|---|---|---|
| DBOS | A library that uses our PostgreSQL, so there is no extra service for one person to run | Temporal, which needs its own server | Several workflow processes need the Conductor add-on (rule T5) |
| Pydantic AI | Same typed models as FastAPI; supports DBOS and OpenAI | OpenAI Agents SDK, still before version 1.0 | None that affects us now |

### Open

| Decision | Who settles it | Notes |
|---|---|---|
| Privacy, recording, consent and data location | Qualified privacy reviewer | Needed before the pilot. OpenAI lists text storage but no processing in Canada, and no Canadian option for live voice. Twilio lists only US, Ireland and Australia. Callers' audio will therefore leave Canada |
| Hosting provider and region, file storage | Technical team, after the privacy review | Servers are in the cloud, one per client; the provider is not chosen. Must keep the `voice` process always on |
| Google app for staff login: one shared by all clients, or one per client | Technical team | Each server has its own web address. Calendars do not use this app. Decide before the first client connects |
| OpenAI model for text agents and subagents | Test with our own conversations | Voice starts with `gpt-realtime-2.1` |
| Email provider | Technical team | Not discussed yet |
| SMS sending number: local, toll-free or short code | Technical team | See the Twilio limit in section 10 |
| Pilot business and trade | Product owner | Shapes playbooks, services and calendar choice |
| Granted permissions and after-hours responders | Pilot business | Which actions the owner grants, who answers emergencies, and what happens if that person does not answer |
| Gaps W1 to W7 from the test walkthrough | Technical team | Listed in section 15. No solution is chosen in this document |
| Silence, hold and transfer timings | Pilot calls | The spec gives starting values; tune with real callers |
| First CRM | First client that has one | Follow the steps in section 10 |
| When automotive launches | Product owner | The spec requires a validated shop workflow first |

### Phone test before the pilot

Run on a real phone line with Twilio, Pydantic AI and `gpt-realtime-2.1`:

1. The caller goes quiet for 25 seconds while finding a model number. The call stays connected and keeps its context.
2. The caller interrupts the assistant. Speech stops promptly and the correction is used.
3. The calendar lookup is slow. The assistant gives an honest progress message and never a false confirmation.
4. The caller asks for a person. The call transfers with context; if nobody answers, the caller is offered a callback.
5. The call arrives by forwarding from an existing business number, not dialled directly.
6. The `voice` process is stopped. The next call reaches the fallback.

Record response time, cost per call and audio quality for each run.

### Vendor references

Checked on 22 December 2026.

- DBOS: [comparison with Temporal](https://docs.dbos.dev/explanations/comparing-temporal), [Conductor FAQ](https://docs.dbos.dev/faq), [human approval](https://docs.dbos.dev/ai/hitl), [upgrading workflows](https://docs.dbos.dev/python/tutorials/upgrading-workflows)
- Pydantic AI: [overview](https://pydantic.dev/docs/ai/overview/)
- Pydantic AI: [Twilio phone calls](https://pydantic.dev/docs/ai/examples/realtime/realtime-twilio/)
- OpenAI: [data residency](https://developers.openai.com/api/docs/guides/data-residency)
- Twilio: [regions](https://www.twilio.com/docs/global-infrastructure), [SMS in Canada](https://www.twilio.com/en-us/guidelines/ca/sms)
- Google: [Calendar notifications](https://developers.google.com/workspace/calendar/api/guides/push), [app verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification), [testing mode](https://support.google.com/cloud/answer/15549945)
- Microsoft: [Excel in Microsoft Graph](https://learn.microsoft.com/en-us/graph/api/resources/excel)

---

## 15. Test walkthrough: first ring to confirmed booking

This is a paper test of the design. We followed one phone call through the modules, events and checks in this document, then repeated it with things going wrong. No code was run.

It tells the development team what the design must handle and where it is still incomplete. **The gaps are stated without solutions on purpose.** When your work reaches one, raise it, agree on an answer and record it in `docs/decisions` before building.

### Scenario

Maria calls a plumbing company at 7 pm. She is a new customer, her water heater is leaking, and she wants someone tomorrow. The business offers arrival windows, such as 10 to 12, not exact times.

The visit is booked as a **diagnostic visit**, because nobody qualified has inspected the heater.

### Urgent call rule (Agreed)

1. The assistant asks the business's approved safety questions first.
2. If there is danger or active flooding, it tries the on-call person.
3. Otherwise, it books the next available day.

The assistant never diagnoses the problem or gives repair advice. The spec also requires a fallback when nobody on call answers; for now, the caller goes back to the receptionist and the owner has an urgent message.

### The call, step by step

This follows the design as written in sections 2 to 11. The last column points to the gaps listed below.

| Step | What happens | Module | Main checks | Saved or announced | Gap |
|---|---|---|---|---|---|
| 1 | The phone rings and Twilio notifies the system | `channels` | The request is really from Twilio; the number called is this business's number; automation is on | `CallSession` | |
| 2 | The assistant greets Maria and says it is automated | `channels`, `assistant` | Current greeting and notices | `InteractionReceived` | W2 |
| 3 | She describes the leak; the water heater playbook loads | `assistant` | Urgent call rule | Issue in her own words | |
| 4 | The assistant takes her name, number and address | `customers`, `requests` | Existing customer or new; details read back to her | Customer, contact, property, inquiry | W2, W5 |
| 5 | It confirms the business does this job and states the visit fee | `requests` | Service, area, approved fee | `ServiceRequest`, `InquiryQualified` | |
| 6 | It offers two arrival windows | `scheduling` | Hours, travel time, held slots, Google Calendar | Nothing yet | W3 |
| 7 | She picks 10 to 12; the assistant reads everything back | `assistant` | A clear yes | Nothing yet | W6 |
| 8 | The booking runs while she waits on the line | `control`, `scheduling` | All nine gateway checks | Slot reservation, then the calendar event | W1, W3, W6, W7 |
| 9 | Google confirms, and only then is she told it is booked | `scheduling` | Result is `confirmed` | `AppointmentConfirmed` | W4 |
| 10 | The work order is drafted and a confirmation text is sent | `jobs`, `channels` | Consent and opt-out | Draft work order, delivery receipt | W5 |
| 11 | The call ends and a summary is written | `channels`, `assistant` | Anything left unfinished | `CallEnded`, call summary | |

### Failure cases and required results

These are results the finished system must produce. They do not prescribe how.

| ID | What goes wrong | Required result | Spec reference |
|---|---|---|---|
| F1 | Maria is quiet for 25 seconds while looking for the model number | The call stays connected and continues with nothing lost | C02 acceptance criteria |
| F2 | The call drops just after she accepts a window | At most one booking. Whether she was notified is tracked separately from whether it was booked | Simulation B |
| F3 | Google Calendar does not answer | She is never told it is booked. Her request is kept, no duplicate event is created, and someone or something follows up | Simulation C |
| F4 | Another caller takes the same window first | One booking only. Maria is offered other windows | Simulation D |
| F5 | Her address is outside the service area | She gets the business's approved response. Nothing is booked | C03 acceptance criteria |

### Output: gaps found

Status: **Open**, except where the last column has an answer.

| ID | Step | What we found | Why it matters | Question to answer |
|---|---|---|---|---|
| W1 | 8 | Workflows run only in `worker` (rule T5), but Maria is waiting live in `voice`. The design does not say which process completes the booking | If the wrong one owns it, a crash can lose a booking or leave a slot held, or Maria waits too long | Which process completes a booking made during a live call, and how does the caller get the answer? **Answered 30 December 2026:** the process that has the caller. The gateway runs the booking there, and an unclear result goes to a person. |
| W2 | 2, 4 | `requests` creates the inquiry when it receives `InteractionReceived`. Events are not immediate, and the live call needs the inquiry straight away | Intake could stall, or two inquiries could be created for one call | How does a live call get its inquiry without waiting for an event or creating a second one? |
| W3 | 6, 8 | Availability is read when windows are offered. The booking sequence in section 10 does not check the calendar again before writing | Staff can add an appointment while the caller is deciding, which causes a double booking | How do we make sure the calendar is still free at the moment of writing? **Answered 30 December 2026:** we look again directly before writing, while we hold the lock. |
| W4 | 9 | `AppointmentConfirmed` in section 9 does not list `requests` as a consumer | The inquiry is never marked as converted, so it stays open and conversion reports are wrong | How does the inquiry learn that it became a booking? |
| W5 | 4, 10 | The design checks consent before sending a text but does not say when the assistant asks for it | If the call drops after booking, we may have no permission to send the confirmation | At what point in the call is permission to text obtained? **Answered 30 December 2026:** before the booking, together with the question if the details are right. |
| W6 | 7, 8 | `ActionRequest` carries an `idempotency_key`, but the design does not say what creates it or from what | A key that changes between retries would not stop a duplicate booking | What creates the key, and what is it based on? **Answered 30 December 2026:** our code makes the key from the conversation and the number of earlier attempts in it. The agent never makes a key. |
| W7 | 8 | A workflow can resume long after the call ended, and the design sets no limit on acting on Maria's earlier yes | The system could book a visit an hour later that she no longer expects | How long does a caller's acceptance stay valid, and what happens after that? |

### Using this test

- Turn F1 to F5 into automated end-to-end tests with synthetic data. They extend the phone test in section 14; they do not replace it.
- Check **saved records**, not only what the assistant said.
- When a gap is resolved, update the affected section, link the decision here, and change its status.
- Repeat this walkthrough on paper for other flows, such as cancelling or rescheduling, before building them.
