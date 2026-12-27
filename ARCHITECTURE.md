# Dellivery NDR Rescue: Architecture (HLD + LLD)

> **Status:** Design documentation for the developed MVP, assembled from implementation discussions. It is **not** a line-by-line repository audit. Sections marked **verify** describe interfaces or behavior that must be reconciled with the latest source before claiming production readiness.

## 1. Problem and design goals

A Non-Delivery Report (NDR) represents a failed delivery attempt. The system aims to rescue actionable failures by collecting a customer's instructions conversationally and applying an approved change to a mock Transportation Management System (TMS).

### Functional goals

1. Understand English, Hindi, Hinglish, and Tamil customer messages (language coverage needs final testing).
2. Support four resolution paths: delivery reattempt, corrected address, COD-to-prepaid, and RTO.
3. Preserve multi-turn context; ask only for missing details and handle corrections.
4. Require explicit approval of a specific proposal before queuing a write.
5. Read shipment/NDR/pincode information and write approved outcomes to TMS.
6. Send **one** reminder when a customer leaves an agent question unanswered.
7. Expose chat, ops review/takeover, and evaluation interfaces.

### Non-functional goals

- **Safety:** No write based solely on model confidence; opt-out respected; avoid exposing PII.
- **Reliability:** Durable Outbox and idempotent TMS calls; distinguish confirmed success from uncertain outcome.
- **Maintainability:** Single conversation agent with modular orchestration, workflows, hooks, gateway, and workers.
- **Observability:** Track request IDs, operation IDs, conversation state, and write status without logging sensitive payloads.
- **Rate awareness:** The assignment's mock TMS was described as flaky and limited to approximately 30 requests/minute/key; gateway throttling and retries must be verified.

## 2. High-level design

### 2.1 System context

```mermaid
flowchart TB
  U[Customer] --> UI[Customer web chat]
  OP[Operations user] --> OPS[Ops console]
  EV[Evaluator] --> EVAL[Evaluation API]
  UI --> API[FastAPI backend]
  OPS --> API
  EVAL --> API
  API --> AG[Single Gemini conversation agent]
  AG <--> GEM[Gemini API]
  API <--> DB[(SQLite)]
  DB --> OW[Outbox worker]
  DB <--> RW[Reminder worker]
  OW --> GW[TMS Gateway]
  API --> GW
  GW <--> TMS[Mock TMS API]
```

**Key boundary:** The model proposes intent and extracts details. Deterministic Python code validates and authorizes write intents. The worker performs external side effects. The customer sees an acknowledgment of receipt, not a fabricated success.

### 2.2 Logical layers

| Layer | Responsibilities | Modules |
|---|---|---|
| Presentation | Customer chat, ops console, polling | `index.html`, ops UI |
| HTTP/API | Validate input, load/save state, route actions | `backend/main.py`, `chat.py`, `ops.py`, `eval.py`, `models.py` |
| Conversation intelligence | Context, Gemini decision, workflow progression | `agents/orchestrator.py`, `llm.py`, `schemas.py`, `state.py`, `workflows.py` |
| Guardrails | STOP, explicit confirmation, date/pincode format, PII | `agents/hooks.py`, workflow validation |
| Persistence | Conversations and durable write intents | `backend/database.py`, SQLite |
| Async execution | Retry/write processing and inactivity checks | `workers/outbox_worker.py`, `reminder_worker.py` |
| External integration | Authenticated TMS HTTP, idempotency, reads/writes | `gateway/tms_gateway.py` |

### 2.3 Deployment view

```mermaid
flowchart LR
  subgraph LocalHost[Local development machine]
    B[Browser / index.html]
    F[Uvicorn + FastAPI process]
    D[(SQLite file)]
    W1[Outbox worker process]
    W2[Reminder worker process]
    B <--> F
    F <--> D
    W1 <--> D
    W2 <--> D
  end
  F --> L[Gemini service]
  F --> T[Mock TMS]
  W1 --> T
```

This is a development deployment, **not** a recommended horizontally scaled production topology. SQLite is a shared local persistence point; multiple processes must coordinate updates and avoid stale overwrites.

## 3. End-to-end data flows

### 3.1 Customer conversation and write-intent creation

```mermaid
sequenceDiagram
  autonumber
  participant C as Customer UI
  participant API as Chat API
  participant DB as SQLite
  participant OR as Orchestrator
  participant L as Gemini
  participant WF as Workflows
  C->>API: POST /api/chat {awb, conversation_id, message}
  API->>DB: Load/create conversation
  API->>OR: handle_message(state, message)
  OR->>OR: STOP/PII pre-hooks and safe context
  OR->>L: Structured decision request
  L-->>OR: intent, fields, reply
  OR->>WF: process_decision(decision, state)
  alt Missing details
    WF-->>OR: ask follow-up; no action
  else Complete proposal
    WF-->>OR: confirmation prompt; pending proposal
  else Explicit confirmation and valid proposal
    WF-->>OR: action + operation payload
  end
  OR-->>API: reply, action, payload
  API->>DB: Save state; enqueue action when applicable
  API-->>C: Reply + conversation_id
```

**Data ownership:** Conversation state owns current workflow and proposal. Outbox owns the durable external operation. A customer-visible reply is not evidence of external completion.

### 3.2 Outbox to TMS write-back

```mermaid
sequenceDiagram
  autonumber
  participant API as Chat API
  participant DB as SQLite Outbox
  participant W as Outbox worker
  participant GW as TMS Gateway
  participant T as Mock TMS
  API->>DB: INSERT operation (pending, UUID)
  W->>DB: Atomically claim pending operation
  DB-->>W: operation ID, action, payload
  W->>W: Validate payload and action
  opt Address update
    W->>GW: Check pincode serviceability
    GW->>T: GET /v1/pincodes/{pincode}
    T-->>GW: Serviceability response
  end
  W->>GW: Execute action with stable idempotency key
  GW->>T: POST shipment write endpoint
  alt Confirmed success
    T-->>GW: Success response
    W->>DB: Mark done
  else Definite validation rejection
    T-->>GW: Rejection
    W->>DB: Mark failed; record safe reason
  else Timeout / response lost
    GW--xW: Outcome unknown
    W->>DB: Mark needs_reconciliation
  end
```

**Critical invariant:** Retries of one logical operation reuse the **same operation ID/idempotency key**. A timeout does not prove the TMS failed to apply the write.

### 3.3 Reminder flow

```mermaid
sequenceDiagram
  participant C as Customer UI
  participant API as Chat API
  participant DB as SQLite
  participant R as Reminder worker
  C->>API: Send customer message
  API->>DB: Persist last_customer_message_at
  API-->>C: Bot question
  loop Every 30 seconds
    R->>DB: Scan conversations in write transaction
    alt Eligible: idle >= threshold, open, last role model, not reminded
      R->>DB: Append role=reminder; reminder_sent=true
    end
  end
  loop Every 5 seconds
    C->>API: GET /api/chat/{id}/messages
    API->>DB: Read conversation history
    API-->>C: Messages
    C->>C: Show previously unseen reminders
  end
```

The reminder is currently **persisted and surfaced in the web chat**, not sent through a WhatsApp provider. It is one reminder per conversation because `reminder_sent` is a conversation-level boolean.

## 4. Low-level design

### 4.1 API and request lifecycle

`backend/main.py` creates the FastAPI application and includes route modules. `backend/chat.py` accepts the customer message, loads or creates state, calls `handle_message`, saves state, and queues approved operations. `backend/ops.py` exposes human oversight; `backend/eval.py` supports sandbox scenarios. Exact paths beyond the confirmed chat routes should be read from source.

**Expected chat request:**

```json
{"awb":"EXAMPLE_AWB","conversation_id":null,"message":"Tomorrow evening"}
```

**Expected chat response (illustrative):**

```json
{"conversation_id":"example-id","reply":"Please confirm delivery tomorrow evening."}
```

**Contract checks:** AWB belongs to conversation; conversation ID is valid; message nonempty and bounded; unknown action rejected; persisted payload uses an approved schema; no raw secret/PII in logs.

### 4.2 Conversation state model

A representative JSON state (some keys are conditional or **verify**):

```json
{
  "awb": "EXAMPLE_AWB",
  "workflow": "reattempt",
  "collected": {
    "date": "2026-12-23",
    "slot": "evening",
    "address": {"line1": null, "landmark": null, "city": null, "pincode": null},
    "payment_mode": null,
    "rto_reason": null
  },
  "pending": {
    "action": "reattempt",
    "data": {"date": "2026-12-23", "slot": "evening"}
  },
  "messages": [
    {"role": "user", "content": "Tomorrow evening"},
    {"role": "model", "content": "Please confirm..."}
  ],
  "last_customer_message_at": "2026-12-22T12:00:00+00:00",
  "reminder_sent": false,
  "closed": false,
  "human_takeover": false,
  "resolution": null,
  "resolved_at": null
}
```

The sample date and time are **illustrative**, not live data. State field names and `collected` nesting must match `agents/state.py` and `workflows.py`; do not copy the example as a migration script.

### 4.3 State machine

```mermaid
stateDiagram-v2
  [*] --> Open
  Open --> Collecting: Intent recognized
  Collecting --> Collecting: Partial fields / correction
  Collecting --> AwaitingConfirmation: Required fields complete
  AwaitingConfirmation --> Collecting: Correction / rejection
  AwaitingConfirmation --> Queued: Explicit confirm + valid proposal
  Queued --> Processing: Worker claims operation
  Processing --> Completed: TMS confirms success
  Processing --> Failed: Definite rejection
  Processing --> NeedsReconciliation: Unknown write outcome
  Open --> OptedOut: STOP
  Collecting --> OptedOut: STOP
  Open --> HumanTakeover: Escalation
  Collecting --> HumanTakeover: Escalation
```

**Invariants:**

- `pending` represents a **specific** proposed action and data snapshot.
- Corrections invalidate the previous proposal and require a new confirmation.
- `confirm` without `pending` never queues a write.
- Model output alone cannot authorize a write; deterministic confirmation and validation gates are required.
- A completed/opted-out/human-owned conversation is not reminder eligible.
- `closed` should be set consistently when an action is queued or the session is otherwise resolved; check actual implementation.

### 4.4 Agent module responsibilities

**`agents/orchestrator.py`**

1. Run pre-hook (STOP/opt-out and other early exits).
2. Extract locally protected fields such as pincode before redacting the LLM-bound message.
3. Construct safe context and call `ask_llm`.
4. Require Python-side explicit confirmation before dispatching a `confirm` intent.
5. Delegate state transitions to `process_decision`.
6. Append customer/model messages and return `{reply, action, payload}`.
7. Catch failures, log exception type safely, and return a no-write fallback.

**`agents/llm.py`**: Formats system prompt, current date/time zone, masked conversation state and history; requests a structured `AgentDecision`. Verify the model version, SDK, schema parser, timeout, and retry policy in source.

**`agents/schemas.py`**: Structured decision with intent, reply, and extracted workflow fields. The exact Pydantic field names and allowed enum values are source-of-truth.

**`agents/state.py`**: Initializes empty collected values and resets workflow state; must preserve history and global safety flags during workflow resets.

**`agents/workflows.py`**: Routes `confirm`, `reject`, `opt_out`, escalation, and workflow intents. Merges fields, determines missing fields, builds pending proposal, validates confirmed action data, generates UUID write intent, resets workflow.

**`agents/hooks.py`**: STOP detection, phone/pincode masking, local pincode extraction, date validation, explicit confirmation. Current regex-based masking is **not** a complete PII solution.

### 4.5 Workflow-specific validation

| Action | Proposed data | Deterministic checks | External checks |
|---|---|---|---|
| `reattempt` | `date`, `slot` | ISO date, allowed slot, allowed window, no Sunday | Shipment eligibility if required by TMS |
| `address_update` | `line1`, `landmark`, `city`, `pincode` | Nonempty fields, six-digit Indian pincode format | TMS serviceability; confirm response schema |
| `payment_change` | `mode=prepaid` | Explicit requested mode | Shipment/payment eligibility; never collect card credentials |
| `rto` | `reason` | Nonempty reason and explicit confirmation | TMS eligibility |
| `opt_out` | AWB, operation ID | STOP command / opt-out handling | TMS opt-out endpoint |

The discussed reattempt rule was **today through today+3 days in Asia/Kolkata, excluding Sunday**, with `morning`, `afternoon`, `evening` slots. Verify current sandbox constraints before deployment. Pincode **format** does not establish **serviceability**.

### 4.6 Persistence design

**SQLite conversations**: A `conversations` table stores a `conversation_id` and JSON state (`state_json`), as used by the reminder worker. Additional columns/indexes depend on the actual `backend/database.py` schema. Treat this as a logical, not exhaustive, DDL description.

**SQLite Outbox**: One record per approved logical operation, conceptually:

| Field | Meaning |
|---|---|
| `operation_id` / payload `id` | Stable unique identifier used as idempotency key |
| `awb` | Shipment reference |
| `action` | `reattempt`, `address_update`, `payment_change`, `rto`, `opt_out` |
| `payload` | Validated action data |
| `status` | `pending`, `processing`, `done`, `failed`, `needs_reconciliation` |
| `attempts`, `last_error`, timestamps | Recommended operational metadata; verify existing schema |

**Atomicity goal:** Save state and enqueue its action together so a confirmed request cannot be acknowledged without a durable operation record. Worker claims must also be atomic. SQLite `BEGIN IMMEDIATE` serializes writers; keep transactions short and never make network calls while holding a database write lock.

### 4.7 Outbox worker algorithm (pseudocode)

```text
loop:
    claim one eligible pending operation atomically
    if none: sleep and continue
    validate action and payload
    if address_update: check pincode serviceability
    execute TMS write with operation_id as idempotency key
    if definitive success: mark done
    elif definitive permanent rejection: mark failed
    else: mark needs_reconciliation / retry safely with same key
```

**Never** create a new operation ID simply because a network response was lost. Reconciliation should check TMS state or retry with the same idempotency key according to sandbox semantics. The exact reconciliation implementation remains a verification item.

### 4.8 TMS gateway contract

| HTTP | Path | Purpose |
|---|---|---|
| GET | `/v1/ndr` | Fetch NDR records (pagination) |
| GET | `/v1/shipments/{awb}` | Shipment context |
| GET | `/v1/pincodes/{pincode}` | Serviceability |
| POST | `/v1/shipments/{awb}/reattempt` | Reschedule |
| POST | `/v1/shipments/{awb}/address` | Correct address |
| POST | `/v1/shipments/{awb}/payment-mode` | Change to prepaid |
| POST | `/v1/shipments/{awb}/rto` | Return to origin |
| POST | `/v1/shipments/{awb}/opt-out` | Stop contact |

Gateway concerns: bearer credentials, stable idempotency header, bounded retries/backoff, rate limits, timeouts, response parsing, and safe error classification. Check actual request/response field names against the sandbox. Do not log raw customer address data or authentication headers.

### 4.9 Reminder worker design

**Inputs:** `REMINDER_AFTER_MINUTES` (default `60`), poll interval 30 seconds, conversation JSON state.

**Eligibility:**

```text
not reminder_sent
AND not closed / resolved / opted-out / human takeover
AND last stored message role == model
AND last_customer_message_at is timezone-aware and parseable
AND now - last_customer_message_at >= threshold
```

**Effect:** Append `{role: "reminder", content: generic_text}`, set `reminder_sent=true` and `reminder_sent_at`, persist in one transaction. Frontend polls `GET /api/chat/{id}/messages` every five seconds, filters `role=reminder`, and displays unseen entries.

**Subtle limitation:** Timer is measured from **last customer message**, not necessarily from the time the bot question was delivered. For precise behavior, persist `last_agent_question_at` and base eligibility on that. Also, `reminder_sent` is conversation-global: after one reminder it will not send another even if a later customer turn goes unanswered.

**Concurrency:** The worker's `BEGIN IMMEDIATE` prevents two reminder workers from concurrently recording the same reminder. However, **verify that chat state writes use compatible transactional synchronization**; otherwise a stale in-memory conversation save could overwrite a reminder added by the worker. A robust solution uses versioned updates or message/event rows instead of replacing the whole JSON document.

### 4.10 Customer UI

The customer page is a single HTML/CSS/JavaScript chat widget:

- `POST /api/chat` on form submission.
- `conversationId` retained for follow-up messages.
- Messages rendered with `textContent` to avoid interpreting customer text as HTML.
- Five-second polling for reminders after the conversation ID exists.
- `displayedReminderCount` prevents duplicate rendering in one page session; reset on **Start**.
- Existing UI is not a persistent, full-history renderer; refresh behavior should be tested.

**API shape caveat:** The polling code assumes `{messages:[{role,content}]}`. If the backend returns an array or different field names, adapt one side to match the other.

### 4.11 Ops console and evaluation API

The ops console is intended to expose conversation status, pending actions, takeover, and metrics. The exact implemented filters and route signatures must be verified in `backend/ops.py`.

The evaluation API may execute TMS writes synchronously for grading. **Avoid a race** where both the evaluation handler and background worker execute the same pending record. Use one shared atomic claim function or run with the worker stopped during local evaluation. Preserve the original operation ID across uncertain outcomes.

## 5. Security and privacy design

1. **Prompt injection:** Treat customer text and TMS fields as untrusted. Never allow them to override system rules.
2. **PII minimization:** Extract necessary structured data locally; mask phone/pincode and avoid passing raw address/history to Gemini where not necessary. Current regex masking is insufficient for arbitrary addresses and names.
3. **Authorization:** Validate that a conversation ID is authorized for the AWB and requesting user/session; do not expose other customers' histories through guessable IDs.
4. **Confirmation:** Require an exact pending proposal plus explicit customer confirmation, checked outside the model.
5. **Secrets:** Load API keys from environment/secret store; exclude `.env` and database snapshots from version control.
6. **Logs:** Redact messages, credentials, address fields, phone numbers, and pincode; log operation IDs/status instead.
7. **STOP:** Treat opt-out as high-priority; disable future reminders and marketing-style contact.
8. **Data retention:** Define retention and deletion rules before using real customer data.

## 6. Failure-mode analysis

| Failure | Risk | Desired handling |
|---|---|---|
| Gemini unavailable / malformed response | Broken conversation | No write; user-safe fallback; diagnostic error type |
| Ambiguous “yes” | Wrong shipment action | Require pending proposal and explicit confirmation |
| User corrects slot after proposal | Stale action | Invalidate pending; re-propose |
| TMS rejects pincode | Bad address update | Stop write; request serviceable pincode |
| TMS lookup times out | False permanent rejection | Classify temporary error separately |
| TMS write succeeds, response lost | Duplicate operation | Reconcile / same idempotency key |
| Two workers claim one record | Duplicate write | Atomic claim / unique operation ID |
| Reminder worker and chat both update JSON | Lost reminder/message | Versioned compare-and-swap or event table |
| Browser reload | Reminder display mismatch | Fetch and reconcile history with stable message IDs |
| Opt-out not reflected in flags | Unwanted reminder | Normalize status and resolution checks |
| Evaluation handler races worker | Double execution | Shared claim or isolated evaluation mode |

## 7. Testing strategy

### Unit tests

- Date boundaries: today, +3 days, +4 days, Sundays, invalid ISO dates, invalid slots.
- Pincode format, empty address fields, malformed action data.
- `confirm` without pending; correction invalidates pending; unsupported intent cannot queue write.
- STOP variations, masking, prompt-injection attempts, false confirmations.
- Reminder eligibility: 59/60/61 minutes, closed, takeover, opt-out, last message role, missing timestamp, already reminded.

### Integration tests

- Four workflows over multiple turns and explicit confirmations.
- Outbox enqueue → claim → gateway → final status.
- Pincode serviceability: true, false, malformed response, timeout.
- TMS lost-response scenario with stable idempotency key.
- Concurrent reminder and chat updates; concurrent workers.
- Ops takeover and no automated follow-up after takeover.
- Eval API with worker stopped and with shared atomic claim implemented.

### End-to-end acceptance scenarios

1. Reattempt: choose tomorrow/evening, correct to afternoon, confirm; only afternoon queued.
2. Address: line1/city/landmark/pincode collected across turns; serviceability checked before write.
3. Prepaid: confirmed COD-to-prepaid; no payment credentials requested.
4. RTO: refusal reason collected, explicit confirmation, correct TMS action.
5. STOP: opt-out; no reminder.
6. No response: one reminder appears automatically in chat; no duplicates.
7. Multilingual: Hindi, Hinglish, Tamil intent, slot, refusal, confirmation and STOP cases.

## 8. Design decisions and trade-offs

| Decision | Benefit | Trade-off |
|---|---|---|
| One Gemini conversation agent | Small, understandable MVP | Needs strict deterministic boundaries |
| Separate workflow/hooks modules | Easier debugging and testing | Must keep schemas/state synchronized |
| SQLite JSON state | Fast prototype, flexible shape | Concurrency and schema evolution risks |
| SQLite Outbox | Durable side effects, retry control | Worker and reconciliation complexity |
| External TMS gateway | Central auth/rate/retry logic | Another interface to maintain |
| In-app reminder worker | Minimal, no provider dependency | Not a real WhatsApp notification |
| Frontend polling | Easy to implement | Extra requests and display-state edge cases |

## 9. Future evolution (not MVP claims)

- Event-based conversation/message tables and optimistic versioning.
- Outbound WhatsApp provider adapter with delivery receipts and opt-out enforcement.
- Formal workflow state machine and schema migrations.
- Shared atomic claim and reconciliation service for worker/evaluation routes.
- Structured redacted telemetry, dashboards, alerts, and dead-letter handling.
- Stronger PII detection and data-minimization tests.
- Session authentication, access control, rate limiting, and data retention.
- Automated multilingual regression suite and adversarial safety testing.

## 10. Source-of-truth verification checklist

Before presenting this document as an audited implementation, compare it with:

- [ ] `backend/database.py`: exact table names, columns, transaction boundaries.
- [ ] `backend/chat.py`: request/response schemas, close/takeover flags, message history route.
- [ ] `backend/eval.py`: actual endpoint names, execution/claim behavior.
- [ ] `agents/schemas.py` and `state.py`: exact decision and collected-field schema.
- [ ] `agents/llm.py`: model name, SDK, history masking, prompt path, retries.
- [ ] `agents/hooks.py`: STOP/PII/confirmation coverage.
- [ ] `gateway/tms_gateway.py`: environment variable names, idempotency header, response shapes.
- [ ] `workers/outbox_worker.py`: exact status names, retry/reconciliation behavior.
- [ ] `workers/reminder_worker.py`: DB schema compatibility and status exclusions.
- [ ] `index.html`: polling contract and duplicate handling.

**Related:** [README.md](README.md) for local setup, operations, and smoke tests.
