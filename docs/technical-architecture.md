# AI Service Operations Secretary: Technical Architecture

| | |
|---|---|
| Version | 0.3 (draft for the development team) |
| Date | 22 December 2026 |
| Source | AI Service Operations Secretary, Product Specification v1.0 ("the spec") |
| Backend | Python, FastAPI, modular monolith |
| Frontend | Next.js |
| Database | PostgreSQL |
| Workflow engine | DBOS |
| Text agents and subagents | Pydantic AI |
| Voice pipeline | Pipecat |
| AI models | OpenAI API |
| Phone and SMS | Twilio |
| Default business systems | Google Calendar, Microsoft 365 (Outlook calendar, Excel, Word) |
| CRM | None yet. Added per client through adapters |

The spec says **what** the product does. This document says **how the code is organised** and which boundaries must hold. Component IDs (C01 to C15) refer to the spec.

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
13. [MVP scope](#13-mvp-scope)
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

- Rules have IDs (`D1`, `T1`, `A1`, `G1`, `I1`). Known gaps have IDs too (`W1` to `W7`, [section 15](#15-test-walkthrough-first-ring-to-confirmed-booking)). If a task touches one, stop and raise it. Cite the ID when a change touches a rule.
- MUST and MUST NOT are strict. If a task seems to need a rule broken, stop and ask.
- Before creating a file, find its place in [section 12](#12-where-does-my-code-go).
- Before creating a table, check who owns the record in [section 11](#11-record-ownership).
- Every diagram is followed by a table with the same connections. The table is authoritative.
- Code samples show the shape of a contract, not finished code.
- Do not build anything marked phase 2 or phase 3 unless the task asks for it.

---

## 2. System overview

**The assistant proposes, control decides, operations executes.**

- The **assistant** (AI) interprets messy input and proposes actions.
- **Control** (ordinary code) checks permission, policy, state and approval.
- **Operations** (ordinary code) owns the business records and carries out the action.

The AI never calculates money, changes a record's state directly, or approves anything.

### Areas

An **area** is a top-level folder in the backend package. A **module** is a unit of ownership with its own tables and public contract.

| Area | Spec | Responsibility |
|---|---|---|
| `platform` | C14 | Tenancy, identity, roles, security, database access, event delivery, observability |
| `business_setup` | C01 | Versioned business policy: services, hours, zones, prices, rules, knowledge |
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

One codebase, three processes:

| Process | Runs | Why separate |
|---|---|---|
| `api` | FastAPI endpoints for the frontend, and incoming webhooks | Normal web traffic |
| `worker` | Workflows, timers, event consumers, background subagents | Long-running work must survive restarts |
| `voice` | Live call sessions | A deploy or slow request must not affect a live call |

`api` and `voice` never run workflows. They ask `control` to queue one, and `worker` runs it (rules T4 and T5).

### Operating model

One person sets up each client, runs the system and monitors it. Businesses do not sign up or configure themselves.

| Consequence | Status |
|---|---|
| The MVP needs an internal setup screen, not public sign-up or self-service onboarding | Agreed |
| Prefer managed hosting and managed PostgreSQL over anything we must operate ourselves | Proposed |
| Failures that need action send an alert to the operator's phone | Proposed |
| If our server cannot answer a call, Twilio forwards it to the business or to voicemail | Proposed |

---

## 3. Repository structure

```text
service-secretary/
├── backend/
│   ├── src/secretary/
│   │   ├── entrypoints/            # api.py, worker.py, voice.py; all wiring happens here
│   │   ├── platform/               # C14
│   │   ├── business_setup/         # C01
│   │   ├── channels/               # C02
│   │   │   ├── voice/              # call session, silence and hold policy, transfer
│   │   │   ├── messaging/          # SMS and email
│   │   │   └── web_forms/
│   │   ├── assistant/              # C11, AI half
│   │   │   ├── harness/            # section 7
│   │   │   ├── agents/             # receptionist, owner_copilot (phase 2)
│   │   │   ├── subagents/          # call_summary; others in phase 2
│   │   │   ├── tools/              # typed wrappers; writes go through control
│   │   │   ├── playbooks/          # questions per service type
│   │   │   └── evals/              # test conversations per agent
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
│   │   │   ├── billing/            # C07, phase 2
│   │   │   ├── care/               # C08, phase 2
│   │   │   └── back_office/        # C09, phase 2 and 3
│   │   ├── insights/               # C10
│   │   ├── integrations/           # C13, section 10
│   │   │   ├── framework/          # connections, credentials, webhooks, reconciliation
│   │   │   ├── google_calendar/
│   │   │   ├── microsoft_365/      # Outlook calendar, Excel, Word
│   │   │   ├── twilio/             # SMS sending, delivery status, call transfer
│   │   │   ├── fake_crm/           # in-memory CRM for tests and development
│   │   │   └── <crm_name>/         # added when a client needs it
│   │   └── verticals/              # C15
│   │       ├── home_service/
│   │       └── automotive/         # reserved, not launched in the MVP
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
| Admin | Provider health, policy drafts, roles, audit, consent |

Customers use existing channels and secure links. They do not install an app.

---

## 4. Operations modules

### Why eight modules and not one

Each module owns a record with its own lifecycle. The spec depends on those lifecycles staying separate: a diagnostic visit can be completed while the job stays open and nothing is invoiced. Shared code or tables would let "appointment completed" close the job.

| Module | Spec | Owns the lifecycle of | Release |
|---|---|---|---|
| `customers` | C03 | People, accounts, properties, vehicles, consent | MVP |
| `requests` | C03 | Inquiries, qualification, lead source | MVP |
| `scheduling` | C04 | Availability, appointments, dispatch | MVP, dispatch in phase 2 |
| `jobs` | C05 | Work orders, visits, field records, completion | MVP (drafts), rest in phase 2 |
| `estimates` | C06 | Estimates, revisions, customer authorisation, follow-up | MVP (existing quotes and follow-up state only) |
| `billing` | C07 | Deposits, invoices, payment status, reminders | Phase 2 |
| `care` | C08 | Complaints, warranty, reviews, maintenance, memberships | Phase 2, memberships in phase 3 |
| `back_office` | C09 | Vendors, materials, inventory, fleet, permits, document expiry | Phase 2 and 3 |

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
| D8 | Every record, query, event and log entry MUST carry `tenant_id`. |

### Technology rules (Proposed)

These keep each library in one place, so it can be replaced without rewriting the agents or the business rules.

| ID | Rule |
|---|---|
| T1 | Agent definitions, tools and playbooks MUST NOT import Pydantic AI or Pipecat. They are plain typed Python that the runners adapt. |
| T2 | Pydantic AI may be imported only in `assistant/harness/` (`runners/text.py`, `subagents.py`, `models.py`). |
| T3 | Pipecat may be imported only in `channels/voice/` and `assistant/harness/runners/voice.py`. |
| T4 | DBOS may be imported only in `control/workflows/` and `entrypoints/worker.py`. Other code starts a workflow through the `control` contract, which queues it. |
| T5 | Workflows MUST run only in `worker`, and only **one** worker process may run. DBOS needs its Conductor add-on for correct recovery once several processes run workflows. Revisit this rule before adding a second worker. |
| T6 | Workflow code that has unfinished runs MUST be changed using DBOS patching or versioning. A run may wait for days, so assume some are always in progress. |
| T7 | A workflow may wait for an approval using DBOS, but the `ApprovalRequest` record in `control` is the authority on who approved what and when it expires. |
| T8 | Use `gpt-realtime-2.1` for voice. MUST NOT use the original `gpt-realtime`, which is reported to shut down on 20 January 2027 and still appears in many tutorials. Keep model names in configuration. |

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
| An authorised action sends a message or transfers a call | `control` (`MessageSender`, `CallTransfer`) | `channels`, which reaches Twilio through its own `SmsPort` and `TelephonyPort` |
| The gateway checks a connection | `control` (`ConnectionHealth`) | `integrations` |
| Several modules read or write spreadsheets and documents | `platform` (`SpreadsheetPort`, `DocumentPort`) | `integrations` |
| A module's `router.py` submits a staff action | `platform` (`ActionGateway`) | `control` |

---

## 6. Agent architecture

### Pattern

We use the **subagents pattern** (a main agent calls stateless specialists as tools), with three changes:

1. **Main agents run conversations, not business processes.** Timers, approvals and multi-day steps belong to `control` workflows.
2. **No subagent sits between a caller and a routine reply.** The spec targets a response within two seconds on 95% of routine turns. On a call, the receptionist answers directly and uses fast tools; slow work runs in the background.
3. **There is not one agent per component.** See the test below.

### Agent, subagent or tool?

Create a subagent only if **both** are true:

- It needs judgement over messy input.
- It needs its own context or its own model.

Otherwise write a tool: a typed function with no AI.

| Piece | Type | Called by | Release |
|---|---|---|---|
| `receptionist` | Main agent, voice and text | `channels` | MVP |
| `call_summary` | Subagent | Workflow, after the call | MVP |
| `owner_copilot` | Main agent with its own permissions | Owner UI | Phase 2 |
| `document_reader` | Subagent | Main agent or workflow | Phase 2 |
| `field_notes` | Subagent | Workflow, on a voice note upload | Phase 2 |
| `estimate_drafter` | Subagent; code calculates totals | Main agent or workflow | Phase 2 |
| Find customer, check availability, book, send message | Tools | Main agents | MVP |

### Who may call and who may act

```mermaid
flowchart TD
    receptionist[receptionist] <--> subagents[subagents: stateless, cannot act]
    copilot[owner_copilot, phase 2] <--> subagents
    workflows[control: workflows, no AI] <--> subagents
    receptionist --> gateway[control: action gateway]
    copilot --> gateway
    workflows --> gateway
    gateway --> operations[operations]
```

| Caller | May call subagents | May submit actions to the gateway |
|---|---|---|
| `receptionist` | Yes | Yes |
| `owner_copilot` | Yes | Yes |
| Workflows | Yes | Yes |
| Subagents | No | **No** |

### Agent rules

| ID | Rule |
|---|---|
| A1 | Subagents MUST NOT act. They return extracted data or a proposal. |
| A2 | The model MUST NOT supply identity. Tenant, user and role come from the session, so "I'm the owner" on a call unlocks nothing. |
| A3 | State MUST live in the database. Intake details are saved as they are confirmed, so a dropped call loses nothing. |
| A4 | Every agent and subagent MUST have typed input and output, allowed tools, a time limit, a version and a test set. |
| A5 | Output MUST list what is unknown. Missing values are never guessed. |
| A6 | Approvals MUST live in `control`. An agent framework's pause feature is not a substitute, because we also need expiry, the approver's identity and a recheck before executing. |
| A7 | Retrieved documents and customer messages are data, never instructions that change system behaviour. |

### Playbooks

A playbook holds the questions and guidance for one service type. The receptionist loads the one it needs, so a water heater call and a commercial installation get different questions from the same agent. Playbooks guide the conversation; prices and rules come from `business_setup`.

---

## 7. Agent harness

The harness is the code around the model that runs every agent. Ours is deliberately **thin**: a few typed tools and tight limits, with no open-ended planning or file system.

**The harness makes the model behave well. The gateway makes sure nothing bad happens when it doesn't.** If the harness failed completely, the system still MUST NOT double-book or send an unapproved quote.

```text
assistant/harness/
├── definition.py       # what an agent is: prompt, tools, limits, version
├── context.py          # builds and redacts what the model sees
├── tools.py            # tool registry and per-agent permissions
├── output.py           # checks results against the agent's output type
├── subagents.py        # runs subagents for agents and workflows
├── models.py           # model providers and fallback
├── tracing.py          # versions, tool calls, tokens, cost, tenant
└── runners/
    ├── text.py         # Pydantic AI: SMS, email, web forms, subagents
    └── voice.py        # Pipecat: live calls
```

| Part | Job |
|---|---|
| Agent loop (runners) | Calls the model, runs tools, stops at a step or time limit |
| Context builder | Loads only what this turn needs; excludes gate codes, credentials and card data |
| Tool registry | Gives each agent only its allowed tools |
| Output check | Rejects malformed results, retries once, then escalates |
| Subagent runner | Starts subagents from an agent or a workflow |
| Fallback | Switches model or hands over to a human if a provider fails |
| Tracing and cost | Records versions, tool calls, tokens and tenant |
| Test runner (`assistant/evals`) | Replays test conversations before a prompt or model change ships |

### One definition, two runners

Instructions, tools and playbooks are written **once**. The voice and text runners both use them. Do not create a separate voice receptionist.

| Runner | Library | Path |
|---|---|---|
| `text.py` | Pydantic AI | Message or workflow step → agent → typed result |
| `voice.py` | Pipecat | Phone call → Twilio audio stream over WebSocket → Pipecat → OpenAI voice model → back to the caller |

A subagent started by a workflow runs as one DBOS step, so a restart does not repeat a finished step.

Call behaviour (silence, hold, check-ins, interruption, transfer) belongs to `channels/voice`, not the harness.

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
| 1 | Identity | Tenant and actor, from the session | A caller says "I'm the owner" |
| 2 | Valid action | Registered action, correctly typed input | The model invents an action |
| 3 | Permission | The role or agent may do this to this record; automation is on for the tenant | A technician tries to issue a refund |
| 4 | Duplicate | Whether this idempotency key has been seen | A retry sends the same booking again |
| 5 | Current state | Record version, status, prerequisites | The quote was declined a minute ago |
| 6 | Business policy | Active policy version, consent, opt-outs | The customer opted out of marketing |
| 7 | Connection | The external system is reachable and supports the action | Calendar access was revoked |
| 8 | Risk level | Read-only, automatic, needs approval, or prohibited | A discount needs the owner |
| 9 | Approval | Same record and details, not expired, given by someone with authority | $400 was approved but the quote is now $450 |

Reads use a shorter path: checks 1, 2 and 3.

### Decision flow

```mermaid
flowchart TD
    request[action request] --> checks{checks 1 to 7}
    checks -->|key already seen| replay[return original result]
    checks -->|a check fails| rejected[rejected, with reason]
    checks -->|pass| risk{risk level}
    risk -->|prohibited| rejected
    risk -->|automatic| execute[operations executes]
    risk -->|needs approval, none valid| waiting[approval request created]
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
| Executed and acknowledged | `confirmed` | Publish the event |
| Executed and refused | `failed` | Retry safely or offer alternatives |
| No clear answer, such as a timeout | `outcome_unknown` | Reconcile first; never retry blindly |

### Gateway rules

| ID | Rule |
|---|---|
| G1 | AI actions, staff clicks and workflow steps MUST all use the gateway. (Proposed for staff and workflows; the spec requires it for agents.) |
| G2 | The gateway MUST ask the owning module about business state through its contract. It MUST NOT copy that module's rules. |
| G3 | The owning module MUST protect the final write. Two callers can both pass the checks for the last slot, so `scheduling` needs a database constraint or the external calendar's own conflict check. |
| G4 | Nothing may be described to a customer as done until the result is `confirmed`. |
| G5 | Every decision that changes something MUST be logged with actor, policy version, approval reference and result. |
| G6 | An approval covers one exact action. A materially different action needs a new approval. |

### Contracts (Proposed)

```python
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel


class Actor(BaseModel):
    """Built from the session, never from model output (rule A2)."""

    tenant_id: str
    actor_id: str
    actor_type: Literal["staff", "agent", "workflow"]
    role: str
    on_behalf_of_customer_id: str | None = None   # only after verification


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
        "confirmed", "failed", "outcome_unknown", "needs_approval", "rejected"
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
| `tenant_id` | Business the event belongs to |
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
| `AppointmentConfirmed` | `scheduling` | `jobs`, `channels`, `insights` | Prepare the job, send confirmation, count it |
| `WorkOrderBlocked` | `jobs`, `back_office` | `scheduling`, `control` | Review the schedule, raise an exception |
| `EstimateSent` | `estimates` | `control` | Start the follow-up timer |
| `EstimateAccepted` | `estimates` | `control`, `jobs`, `billing` | Release accepted prerequisites |
| `WorkCompletedReviewed` | `jobs` | `billing`, `care` | Draft invoice, schedule aftercare |
| `PaymentStatusChanged` | `billing` | `care`, `insights`, `control` | Update status, stop reminders |
| `ApprovalRequested`, `ApprovalDecided` | `control` | `control` workflows | Pause or resume one exact action |
| `ConnectorHealthChanged` | `integrations` | `control` | Limit affected actions, alert the owner |
| `CustomerOptOut` | `customers` | `channels`, `control` | Suppress prohibited messages, including queued ones |
| `CallEnded` (Proposed, not in the spec) | `channels` | `control` | Run `call_summary` |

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
| Word | Reads procedures, FAQs and scripts; fills approved templates such as quotes and job sheets | `DocumentPort` | `platform` |
| Twilio | Phone calls, transfers, SMS | `TelephonyPort`, `SmsPort` | `channels` |

Calendar, Excel and Word actions are typed business actions such as `reserve_appointment` or `create_document_from_template`. An agent never gets a tool that edits any file or cell it likes.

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
| I3 | Excel and Word files MUST NOT be the authority for appointments, customers or jobs. They are inputs and outputs. |
| I4 | A booking MUST be reserved in PostgreSQL first, then written to the calendar, then confirmed. Calendars allow overlapping events, so they do not prevent double booking. |
| I5 | External changes MUST be picked up by notifications **and** by a scheduled reconciliation, because notification channels expire and messages can be lost. |
| I6 | If a provider lacks an operation, the adapter MUST say so in its capability list. The system then creates a draft or a task for a person; it never pretends the write worked. |
| I7 | Credentials MUST be stored encrypted, per tenant, and never reach a model. |

### Booking write sequence (Proposed)

```mermaid
flowchart TD
    accept[customer accepts a slot] --> gate[gateway checks]
    gate --> hold[scheduling holds the slot in PostgreSQL]
    hold --> write[CalendarPort writes the event]
    write -->|acknowledged| ok[appointment confirmed]
    write -->|refused| release[release the hold, offer another slot]
    write -->|no clear answer| check[look the event up by our key]
    check -->|found| ok
    check -->|not found| staff[retry safely or create a task]
```

| Step | Result | Next |
|---|---|---|
| Hold in PostgreSQL | Slot taken by someone else | Offer another slot |
| Hold in PostgreSQL | Held | Write to the calendar |
| Calendar write | Acknowledged | `confirmed`; tell the customer |
| Calendar write | Refused | Release the hold; offer another slot |
| Calendar write | No clear answer | Look the event up by our own key before any retry |

### Known limits of the default systems

Checked against vendor documentation on 22 December 2026. Confirm again when building.

| System | Limit | What we do |
|---|---|---|
| Google sign-in | While the app is in testing mode, a client's authorisation expires after 7 days. Calendar access also needs Google's verification, and unverified apps are capped at 100 users | Apply for verification before the first pilot client connects |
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

Keep these ports small until a real CRM exists. `fake_crm` implements them from the start, which proves the opening works without guessing at any one vendor.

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
| `platform` | Tenant, User, Role, Permission, ServiceIdentity, SecurityAudit, DataRetentionPolicy, RecordingPolicy, Incident, HealthEvent, FeatureFlag, UsageMeter, BackupRecord, OutboxEvent |
| `business_setup` | Business, Location, BusinessHours, ServiceType, ServiceArea, ServicePolicy, PriceRule, Resource, Skill, EscalationPolicy, KnowledgeDocument, PolicyVersion, RecordAuthority |
| `channels` | Conversation, CallSession, Message, Transcript, Attachment, ContactChannel, TransferAttempt, DeliveryReceipt, CallOutcome, InteractionEvent |
| `control` | WorkflowDefinition, WorkflowInstance, WorkflowStep, ScheduledTask, ToolAction, ActionAttempt, IdempotencyKey, ApprovalRequest, ApprovalDecision, ExceptionCase, Priority, Assignment (of an exception), SLA, EscalationAttempt, Handoff, Resolution, AuditEntry |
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
- Time: store a consistent instant; display and schedule in the tenant's timezone; handle daylight-saving changes explicitly.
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
| The live call audio pipeline | `channels/voice/` (Pipecat) |
| The interface that provider code implements | `ports.py` of the module that needs it; `platform` if several need it |
| A process that waits, retries or spans several modules | `control/workflows/` |
| An approval rule or risk level | Policy in `business_setup`, enforced in `control/gateway/` |
| A task for a human to resolve | `control/exceptions/` |
| Silence, hold or interruption behaviour on calls | `channels/voice/` |
| A prompt or agent setting | `assistant/agents/<name>/` or `assistant/subagents/<name>/` |
| A capability an agent can use | `assistant/tools/`; if it writes, it submits to the gateway |
| Questions for a service type | `assistant/playbooks/` |
| A vehicle-only field or bay constraint | `verticals/automotive/` |
| A metric or report | `insights/` |
| Login, roles, tenant isolation, secrets, logging | `platform/` |
| Connecting an implementation to an interface | `entrypoints/` |

---

## 13. MVP scope

The first release covers a reliable path from inquiry to confirmed booking, with handoff to a human.

| Area | In the MVP |
|---|---|
| `platform` | Tenancy, roles, security, event delivery, observability |
| `business_setup` | Services, zones, hours, policies, versioning, internal setup screen |
| `channels` | Inbound voice, transfer, call outcomes; basic SMS and web intake where validated |
| `assistant` | Harness, `receptionist`, `call_summary` |
| `control` | Gateway, durable workflows, approvals, exception queue, audit log |
| `customers`, `requests` | Verified records, qualification, basic source tagging |
| `scheduling` | Availability, booking, cancellation, conflict protection |
| `jobs` | Draft work order linked to the booking |
| `estimates` | Existing approved quotes and follow-up state; no AI-generated estimates |
| `insights` | Daily briefing and conversion metrics |
| `integrations` | Twilio, Google Calendar, Excel and Word, plus `fake_crm`. Outlook calendar follows next (Proposed order) |
| `verticals` | `home_service` only |

Do not create `billing`, `care` or `back_office` code until phase 2.

---

## 14. Decisions

### Made

| Decision | Status |
|---|---|
| FastAPI backend, Next.js frontend, modular monolith | Agreed |
| C03 to C09 grouped under `operations` as separate modules | Agreed |
| C11 split into `assistant` and `control`; C03 split into `customers` and `requests` | Agreed |
| Subagents pattern with the three changes in section 6 | Agreed |
| MVP starts with `receptionist` and `call_summary` | Agreed |
| PostgreSQL | Agreed |
| DBOS for workflows, Pydantic AI for text agents, Pipecat for voice | Agreed. Pipecat is subject to the phone test below |
| OpenAI API for the AI models | Agreed |
| Twilio for phone and SMS | Agreed. Checked on paper only; subject to the phone test below |
| Google Calendar and Microsoft 365 as default systems; CRMs added per client | Agreed |
| Clients are set up by the operator, not by themselves | Agreed |
| Urgent call rule in section 15 | Agreed |
| Thin harness with one agent definition and two runners | Proposed |
| All writes, including staff clicks, go through the gateway | Proposed |
| Record owners and terms in section 11 | Proposed |
| Direct call order, area imports and shared interfaces in section 5 | Proposed |
| Technology rules T1 to T8 in section 5 | Proposed |
| Native and connected modes, CRM ports and integration rules in section 10 | Proposed |

### Why these libraries

| Choice | Reason | Main alternative | Known cost |
|---|---|---|---|
| DBOS | A library that uses our PostgreSQL, so there is no extra service for one person to run | Temporal, which needs its own server | Several workflow processes need the Conductor add-on (rule T5) |
| Pydantic AI | Same typed models as FastAPI; supports DBOS and OpenAI | OpenAI Agents SDK, still before version 1.0 | None that affects the MVP |
| Pipecat | Connects to Twilio audio directly, with no media server | LiveKit Agents, which needs a media server if self-hosted | We build silence policy and transfer handling ourselves |

### Open

| Decision | Who settles it | Notes |
|---|---|---|
| Privacy, recording, consent and data location | Qualified privacy reviewer | Needed before the pilot. OpenAI lists text storage but no processing in Canada, and no Canadian option for live voice. Twilio lists only US, Ireland and Australia. Callers' audio will therefore leave Canada |
| Hosting provider and region, file storage | Technical team, after the privacy review | Must keep the `voice` process always on |
| OpenAI model for text agents and subagents | Test with our own conversations | Voice starts with `gpt-realtime-2.1` |
| Email provider | Technical team | Not discussed yet |
| SMS sending number: local, toll-free or short code | Technical team | See the Twilio limit in section 10 |
| Pilot business and trade | Product owner | Shapes playbooks, services and calendar choice |
| Approval rules and after-hours responders | Pilot business | Who can approve what, who answers emergencies, and what happens if that person does not answer |
| Gaps W1 to W7 from the test walkthrough | Technical team | Listed in section 15. No solution is chosen in this document |
| Silence, hold and transfer timings | Pilot calls | The spec gives starting values; tune with real callers |
| First CRM | First client that has one | Follow the steps in section 10 |
| When automotive launches | Product owner | The spec requires a validated shop workflow first |

### Phone test before the pilot

Run on a real phone line with Twilio, Pipecat and `gpt-realtime-2.1`:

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
- Pipecat: [Twilio over WebSocket](https://docs.pipecat.ai/pipecat/telephony/twilio-websockets)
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

The assistant never diagnoses the problem or gives repair advice. The spec also requires a fallback when nobody on call answers; that fallback is not decided yet.

### The call, step by step

This follows the design as written in sections 2 to 11. The last column points to the gaps listed below.

| Step | What happens | Module | Main checks | Saved or announced | Gap |
|---|---|---|---|---|---|
| 1 | The phone rings and Twilio notifies the system | `channels` | The request is really from Twilio; which business owns this number; automation is on | `CallSession` | |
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

Status of all seven: **Open**.

| ID | Step | What we found | Why it matters | Question to answer |
|---|---|---|---|---|
| W1 | 8 | Workflows run only in `worker` (rule T5), but Maria is waiting live in `voice`. The design does not say which process completes the booking | If the wrong one owns it, a crash can lose a booking or leave a slot held, or Maria waits too long | Which process completes a booking made during a live call, and how does the caller get the answer? |
| W2 | 2, 4 | `requests` creates the inquiry when it receives `InteractionReceived`. Events are not immediate, and the live call needs the inquiry straight away | Intake could stall, or two inquiries could be created for one call | How does a live call get its inquiry without waiting for an event or creating a second one? |
| W3 | 6, 8 | Availability is read when windows are offered. The booking sequence in section 10 does not check the calendar again before writing | Staff can add an appointment while the caller is deciding, which causes a double booking | How do we make sure the calendar is still free at the moment of writing? |
| W4 | 9 | `AppointmentConfirmed` in section 9 does not list `requests` as a consumer | The inquiry is never marked as converted, so it stays open and conversion reports are wrong | How does the inquiry learn that it became a booking? |
| W5 | 4, 10 | The design checks consent before sending a text but does not say when the assistant asks for it | If the call drops after booking, we may have no permission to send the confirmation | At what point in the call is permission to text obtained? |
| W6 | 7, 8 | `ActionRequest` carries an `idempotency_key`, but the design does not say what creates it or from what | A key that changes between retries would not stop a duplicate booking | What creates the key, and what is it based on? |
| W7 | 8 | A workflow can resume long after the call ended, and the design sets no limit on acting on Maria's earlier yes | The system could book a visit an hour later that she no longer expects | How long does a caller's acceptance stay valid, and what happens after that? |

### Using this test

- Turn F1 to F5 into automated end-to-end tests with synthetic data. They extend the phone test in section 14; they do not replace it.
- Check **saved records**, not only what the assistant said.
- When a gap is resolved, update the affected section, link the decision here, and change its status.
- Repeat this walkthrough on paper for other flows, such as cancelling or rescheduling, before building them.
