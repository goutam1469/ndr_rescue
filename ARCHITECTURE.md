# Dellivery NDR Rescue: Architecture (HLD + LLD)

> **Status:** Design documentation for the deployed MVP (Render web service + Neon PostgreSQL). It describes the code as built, including its known gaps (section 9). Items marked **verify** are interfaces that were not re-checked against the live TMS sandbox.

**Live app:** https://ndr-rescue-s8d6.onrender.com (customer chat `/`, ops console `/ops`, health `/health`)

## 1. Problem and design goals

A Non-Delivery Report (NDR) represents a failed delivery attempt. The system aims to rescue actionable failures by collecting a customer's instructions conversationally and applying an approved change to a mock Transportation Management System (TMS).

### Functional goals

1. Understand English, Hindi, Hinglish, and Tamil customer messages (language coverage needs final testing).
2. Support four resolution paths: delivery reattempt, corrected address, COD-to-prepaid, and RTO.
3. Preserve multi-turn context; ask only for missing details and handle corrections.
4. Require explicit approval of a specific proposal before queuing a write.
5. Read shipment/NDR/pincode information and write approved outcomes to the TMS.
6. Send **one** reminder when a customer leaves an agent question unanswered.
7. Expose chat, ops review/takeover, and evaluation interfaces.

### Non-functional goals

- **Safety:** No write based solely on model confidence; opt-out respected; avoid exposing PII.
- **Reliability:** Durable outbox and idempotent TMS calls; distinguish confirmed success from uncertain outcome.
- **Persistence:** Conversations, the outbox and evaluator credentials survive restarts and redeploys (the free host has no persistent disk, hence PostgreSQL).
- **Maintainability:** Single conversation agent with modular orchestration, workflows, hooks, gateway, and workers.
- **Observability:** Track operation IDs, conversation state, and write status without logging sensitive payloads.
- **Rate awareness:** The mock TMS is flaky and limited to about 30 requests/minute/key; gateway throttling and retries are listed under **verify** (section 4.8).

## 2. High-level design

### 2.1 System context

```mermaid
graph TD;
  A[Customer Chat] --> B[FastAPI];
  C[Ops Console] --> B;
  H[Evaluation hooks] --> B;
  B --> D[Conversation Agent];
  D --> E[Gemini];
  B --> F[PostgreSQL];
  F --> G[Outbox Worker];
  F --> R[Reminder Worker];
  G --> I[TMS Gateway];
  B --> I;
  I --> J[Mock TMS];
```

**Key boundary:** The model proposes intent and extracts details. Deterministic Python code validates and authorizes write intents. The outbox worker (customer chat) or the evaluation request itself (eval hooks) performs the external side effect. The customer is never told a write succeeded unless the TMS confirmed it.

### 2.2 Logical layers

| Layer | Responsibilities | Modules |
|---|---|---|
| Presentation | Customer chat, ops console, polling | `frontend/index.html`, `ops/index.html` |
| HTTP/API | Validate input, load/save state, route actions | `backend/main.py`, `chat.py`, `ops.py`, `eval.py`, `models.py` |
| Conversation intelligence | Context, Gemini decision, workflow progression | `agents/orchestrator.py`, `llm.py`, `schemas.py`, `state.py`, `workflows.py` |
| Guardrails | STOP, explicit confirmation, date/pincode format, PII masking | `agents/hooks.py`, workflow validation |
| Persistence | Conversations, durable write intents, evaluator keys | `backend/database.py`, PostgreSQL |
| Async execution | Write processing and inactivity checks | `workers/outbox_worker.py`, `workers/reminder_worker.py` |
| External integration | Authenticated TMS HTTP, idempotency, reads/writes | `gateway/tms_gateway.py` |

### 2.3 Deployment view

```mermaid
graph LR;
  A[Browser] --> B[FastAPI on Render];
  B --> C[Neon PostgreSQL];
  B --> D[Outbox thread];
  B --> E[Reminder thread];
  D --> C;
  E --> C;
  B --> F[Gemini];
  D --> G[Mock TMS];
  B --> G;
```

| Item | Value |
|---|---|
| Host | Render free web service, one process |
| Database | Neon PostgreSQL, connection string in `DATABASE_URL` |
| Start command | `uvicorn backend.main:app --host 0.0.0.0 --port $PORT` |
| Workers | Both workers start as daemon threads from the FastAPI lifespan hook when `RUN_WORKERS` is true (default). A free Render plan runs a single process, so they cannot be separate services |
| Keep-alive | The free plan sleeps after about 15 minutes idle; an uptime monitor calls `/health` every 5 minutes |
| Concurrency | Run exactly one web worker. Chat handling is serialised by an in-process lock, so `--workers N` would break that guarantee |

Environment variables:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `GEMINI_API_KEY` | LLM access |
| `TMS_API_KEY` | TMS key used by the customer chat path and the outbox worker |
| `ENABLE_EVAL` | `true` exposes `/api/eval/*` |
| `RUN_WORKERS` | `false` disables the background workers (use while developing with `--reload`) |
| `REMINDER_AFTER_MINUTES` | Silence before the reminder (default 60) |
| `OPS_TOKEN` | Optional; when set, `/api/ops/*` requires an `X-Ops-Token` header |

This is a pilot topology, **not** a horizontally scaled production design. Database access goes through one helper (`open_db()`), so the database engine is isolated to `backend/database.py`.

### Diagram viewing notes

The diagrams use only basic Mermaid `graph` nodes and arrows to avoid sequence-diagram parser incompatibilities. If your editor does not support Mermaid, open this file in GitHub's **Preview** view. The numbered flows below also explain each diagram in plain text.

## 3. End-to-end data flows

### 3.1 Customer conversation and write-intent creation

```mermaid
graph TD;
  A[Customer message] --> B[Load state];
  B --> C[STOP check and PII masking];
  C --> D[Gemini decision];
  D --> E[Workflow validation];
  E --> F[Save state];
  F --> G[Reply to customer];
  E --> H[Queue approved action];
```

**Flow in plain language:** The customer submits a message; the API loads state; the orchestrator checks for STOP, masks phone numbers and pincodes, and asks Gemini for a structured interpretation; Python workflows collect missing fields or validate a confirmation; the API saves the resulting state and queues any approved write.

**Data ownership:** Conversation state owns the current workflow and proposal. The outbox owns the durable external operation. A customer-visible reply is not evidence of external completion.

### 3.2 Outbox to TMS write-back

```mermaid
graph TD;
  A[Confirmed request] --> B[PostgreSQL outbox];
  B --> C[Worker or eval request claims it];
  C --> D[TMS Gateway];
  D --> E[Mock TMS];
  E --> F[Record outcome];
```

Two paths share the same action executor (`execute_action` in `workers/outbox_worker.py`):

| | Customer chat (`/api/chat`) | Evaluation hooks (`/api/eval/...`) |
|---|---|---|
| Who sends the write | Outbox worker, within a few seconds | The request itself, inline |
| Outbox status on insert | `pending` | `processing`, so the worker skips it |
| What the customer sees | "Recorded for processing" | The real outcome: confirmed, rejected, or unverified |
| TMS key used | `TMS_API_KEY` | The evaluator's key, read from `eval_keys` |

**Critical invariant:** Retries of one logical operation reuse the **same operation ID / idempotency key**. A timeout does not prove the TMS failed to apply the write.

Outcome handling (eval path; the worker uses the same status names):

| Outcome | Outbox status | Conversation | Reply |
|---|---|---|---|
| Success | `done` | Closed; `resolution_action` and `outbox_id` set | "Successfully recorded" |
| Validation error or TMS 4xx (not 429) | `failed` | Stays open | "Please check the details and try again" |
| Timeout, 5xx, 429 or network error | `needs_reconciliation` | Closed; `needs_human` set | "Received, but we could not verify it; our team will confirm" |

### 3.3 Reminder flow

```mermaid
graph TD;
  A[Customer message] --> B[Save last_activity_at];
  B --> C[Agent reply];
  C --> D[Reminder worker checks inactivity];
  D --> E[Store one reminder];
  E --> F[Browser polls messages];
  F --> G[Display reminder];
```

**Flow in plain language:** Every chat turn stores `last_activity_at`. The worker checks open, idle conversations whose last message came from the bot and appends one reminder. The browser polls the messages endpoint and displays it.

The reminder is **persisted and surfaced in the web chat**, not sent through a WhatsApp provider. It is one reminder per conversation because `reminder_sent` is a conversation-level boolean. Reminders are stored with a `content` field, while ordinary messages use `text`; the chat page reads `content` for reminders.

## 4. Low-level design

### 4.1 API and request lifecycle

`backend/main.py` creates the FastAPI app, creates the tables at import time (`init_db()`), starts the workers from the lifespan hook, includes the routers, and serves the pages. The eval router is included only when `ENABLE_EVAL=true`.

| Route | Purpose |
|---|---|
| `POST /api/chat` | Customer message. Body `{awb, conversation_id, message}`, response `{conversation_id, reply}` |
| `GET /api/chat/{id}/messages` | Customer-visible messages (roles `model`, `operator`, `reminder`) and the takeover flag |
| `POST /api/eval/conversations` | Body `{awb, tms_api_key}`. Reads the NDR and shipment from the TMS with that key, stores the key, returns `{conversation_id, messages:[{text}]}` |
| `POST /api/eval/conversations/{id}/messages` | Body `{text}`. Runs one turn, including any TMS write, then returns `{messages:[{text}]}` |
| `GET/POST /api/ops/...` | Ops console API (section 4.11) |
| `GET /`, `GET /ops`, `GET /health` | Customer page, ops page, health check |

**Contract checks:** AWB belongs to the conversation; conversation ID is valid; message nonempty and bounded; write actions require a payload with an `id` and a matching AWB; an unknown action never reaches the outbox.

**Concurrency:** One process-wide `threading.Lock` (`chat_lock`) serialises chat, eval, takeover and reminder updates, so a read-modify-write of a conversation cannot interleave. The cost is that a slow model call blocks other conversations (section 8).

### 4.2 Conversation state model

A representative JSON state (stored in `conversations.state_json`; some keys are conditional):

```json
{
  "awb": "EXAMPLE_AWB",
  "shipment": {},
  "ndr": {},
  "workflow": "schedule",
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
    {"role": "user", "text": "Tomorrow evening"},
    {"role": "model", "text": "Please confirm delivery on 2026-12-23 during the evening slot."}
  ],
  "created_at": "2026-12-22T12:00:00+00:00",
  "last_activity_at": "2026-12-22T12:00:05+00:00",
  "reminder_sent": false,
  "closed": false,
  "human_takeover": false,
  "opted_out": false,
  "needs_human": false,
  "resolution": null,
  "resolution_action": null,
  "outbox_id": null,
  "resolved_at": null
}
```

Field notes:

- `workflow` is one of `schedule`, `address_update`, `payment_change`, `rto`.
- Customer messages are stored **masked** (`mask_pii`).
- `resolution_action` and `outbox_id` link a conversation to its outbox row. The ops metrics count a conversation as resolved only when that row's status is `done`.
- `opted_out` is set by the eval path on an opt-out action. The chat path closes the conversation on opt-out, which also stops reminders.
- The sample dates are **illustrative**.

### 4.3 State machine

```mermaid
graph TD;
  A[Open] --> B[Collecting];
  B --> C[Awaiting confirmation];
  C --> B;
  C --> D[Queued];
  D --> E[Processing];
  E --> F[Completed];
  E --> G[Failed];
  E --> H[Needs reconciliation];
```

**Invariants:**

- `pending` represents a **specific** proposed action and data snapshot.
- Any new workflow detail from the customer clears `pending`, so an earlier "yes" cannot apply to changed data.
- `confirm` without `pending` never queues a write.
- Model output alone cannot authorize a write. The orchestrator requires `is_explicit_confirmation(message)` on the customer's own words before it honours a `confirm` intent.
- A closed, opted-out, or human-owned conversation is not reminder eligible.
- The write payload `id` is a UUID today. A deterministic id derived from the content (hash of AWB, action and payload) is a planned improvement, so a repeated identical request would be deduplicated by the TMS (section 9).

### 4.4 Agent module responsibilities

**`agents/orchestrator.py`**

1. Initialise memory fields.
2. Run the pre-hook (STOP / opt-out early exit).
3. Extract the pincode locally (address flow) before masking the LLM-bound message.
4. Mask phone numbers and pincodes, then call `ask_llm`.
5. Require Python-side explicit confirmation before a `confirm` intent proceeds.
6. Delegate state transitions to `process_decision`.
7. Append the masked customer message and the reply to history and return `{reply, action, payload}`.
8. On any exception, log it (without the customer's text) and return a no-write fallback reply.

**`agents/llm.py`**: Builds the system prompt, today's date in Asia/Kolkata, masked conversation history (last 20 messages) and a masked state summary (address fields replaced by placeholders); requests a structured `AgentDecision` from Gemini as JSON. Verify the model name and SDK version against the deployed environment.

**`agents/schemas.py`**: `AgentDecision` with `intent` (schedule, address_update, payment_change, rto, confirm, reject, opt_out, escalate, other), `reply`, `date`, `slot`, `address`, `payment_mode`, `rto_reason`, `needs_more_information`.

**`agents/state.py`**: Initialises and resets workflow state, merges extracted details, computes missing fields per workflow. Resets keep message history.

**`agents/workflows.py`**: Routes `confirm`, `reject`, `opt_out`, escalation and workflow intents. Merges fields, determines missing fields, builds the pending proposal, validates confirmed data, produces the write action, resets the workflow.

**`agents/hooks.py`**: STOP detection, phone and pincode masking, local pincode extraction, schedule validation, explicit confirmation, pincode serviceability check. Regex masking is **not** a complete PII solution (section 5).

### 4.5 Workflow-specific validation

| Action | Proposed data | Deterministic checks | External checks |
|---|---|---|---|
| `reattempt` | `date`, `slot` | ISO date, allowed slot, today to +3 days (Asia/Kolkata), no Sunday | TMS validates again on write |
| `address_update` | `line1`, `landmark`, `city`, `pincode` | Nonempty fields, six-digit Indian pincode format | TMS pincode serviceability check in the executor before the write |
| `payment_change` | `mode=prepaid` | Explicit requested mode | TMS sends the payment link; no payment details are collected |
| `rto` | `reason` | Nonempty reason and explicit confirmation | TMS eligibility |
| `opt_out` | AWB, operation ID | STOP command | TMS opt-out endpoint |

Pincode **format** does not establish **serviceability**; the executor checks serviceability against the TMS before an address write and rejects the operation otherwise.

### 4.6 Persistence design

Tables are created by `init_db()` (`CREATE TABLE IF NOT EXISTS`). Database access goes through `open_db()`, a context manager over `psycopg` that commits on success, rolls back on error and always closes the connection. A small wrapper converts `?` placeholders to `%s`, so SQL elsewhere stays readable.

| Table | Columns | Notes |
|---|---|---|
| `conversations` | `id` (text, PK), `awb`, `state_json` (text), `seq` (bigserial) | `seq` gives a stable newest-first ordering |
| `outbox` | `id` (text, PK), `action`, `payload` (JSON text), `status`, `seq` | `id` is the idempotency key sent to the TMS |
| `eval_keys` | `conversation_id` (PK), `api_key` | The evaluator's TMS key per conversation. Server-side only: never in conversation state, never sent to the LLM |

Outbox statuses: `pending`, `processing`, `done`, `failed`, `needs_reconciliation`.

**Atomicity:** The outbox row is written before any TMS call, so a confirmed request cannot be acknowledged without a durable operation record. Inserts use `ON CONFLICT (id) DO NOTHING`, so saving the same intent twice is harmless. Worker claims use `FOR UPDATE SKIP LOCKED`, and the claim transaction is committed **before** the network call, so no database lock is held during a TMS request.

### 4.7 Outbox worker algorithm

```text
loop (every 2 s when idle):
    claim one 'pending' row (SELECT ... FOR UPDATE SKIP LOCKED), set it 'processing', commit
    if none: sleep and continue
    validate action and payload (payload id must equal the outbox id)
    if address_update: check pincode serviceability, reject if not serviceable
    execute the TMS write with the outbox id as the idempotency key
    if success: status 'done'
    elif invalid data or TMS 4xx (not 429): status 'failed'
    else (timeout, 5xx, 429, network error): status 'needs_reconciliation'
```

**Never** create a new operation ID simply because a network response was lost. Rows in `needs_reconciliation` are flagged for the ops desk. Automatic reconciliation (read the shipment back, then decide) is not implemented yet (section 9).

### 4.8 TMS gateway contract

| HTTP | Path | Purpose |
|---|---|---|
| GET | `/v1/ndr` | Fetch NDR records (paginated; `?awb=` for one shipment) |
| GET | `/v1/shipments/{awb}` | Shipment context |
| GET | `/v1/pincodes/{pincode}` | Serviceability |
| POST | `/v1/shipments/{awb}/reattempt` | Reschedule |
| POST | `/v1/shipments/{awb}/address` | Correct address |
| POST | `/v1/shipments/{awb}/payment-mode` | Change to prepaid |
| POST | `/v1/shipments/{awb}/rto` | Return to origin |
| POST | `/v1/shipments/{awb}/opt-out` | Stop contact |

Gateway concerns: bearer credentials, `Idempotency-Key` header on every write, bounded retries with backoff, rate limits, timeouts, response parsing and safe error classification. **Verify** against `gateway/tms_gateway.py` which of these are implemented (retry and backoff on 5xx, `Retry-After` on 429, a limiter under 30 requests a minute per key, a pagination iterator), and move anything missing to section 9. Authentication headers and raw customer addresses must not be logged.

### 4.9 Reminder worker design

**Inputs:** `REMINDER_AFTER_MINUTES` (default `60`), poll interval 30 seconds, conversation state.

**Eligibility:**

```text
not reminder_sent
AND not closed / resolved / opted-out / human takeover
AND last stored message role == model
AND last_activity_at (or created_at) is timezone-aware and parseable
AND now - last_activity_at >= threshold
```

**Effect:** Append `{role: "reminder", content: generic_text}`, set `reminder_sent=true` and `reminder_sent_at`, and save. The worker takes the same `chat_lock` as the chat endpoints, so it cannot overwrite a conversation that is mid-update (and vice versa). The browser polls `GET /api/chat/{id}/messages` every five seconds, filters `role=reminder`, and displays unseen entries.

**Limitations:**

- The timer runs from the last activity (customer message or operator reply), which is close to, but not exactly, the time the bot's question was delivered.
- `reminder_sent` is conversation-global, so after one reminder no second reminder is sent even if a later turn goes unanswered.
- After the reminder there is no automatic escalation yet. The brief says an unanswered conversation goes to the ops team, so an escalated queue is a planned addition.

### 4.10 Customer UI

The customer page is a single HTML/CSS/JavaScript chat widget:

- `POST /api/chat` on form submission, with relative URLs (works on any host).
- `conversationId` retained for follow-up messages.
- Messages rendered with `textContent` to avoid interpreting customer text as HTML.
- Five-second polling for reminders after the conversation ID exists; `displayedReminderCount` prevents duplicate rendering in one page session and resets on **Start**.
- The page is not a persistent, full-history renderer; a refresh starts a fresh view.
- The opening line shown by the page ("How can I help with your delivery?") is static and not specific to the failure reason.

### 4.11 Ops console and evaluation API

| Ops endpoint | Purpose |
|---|---|
| `GET /api/ops/conversations` | List: id, AWB, status (`active` / `closed`), reason, resolution, takeover flag, message count |
| `GET /api/ops/conversations/{id}` | Full message history |
| `POST /api/ops/conversations/{id}/takeover`, `/release` | Pause or resume the agent |
| `POST /api/ops/conversations/{id}/reply` | Operator message (only during takeover) |
| `GET /api/ops/outbox` | Every write with its status |
| `GET /api/ops/stats` | Metrics below |

| Metric | Definition |
|---|---|
| Contacted | Conversations with at least one message |
| Resolved | Conversations whose write reached `done` (reattempt, address, prepaid or RTO) |
| Rescued | Resolved by reattempt, address update or prepaid (RTO is resolved, not rescued) |
| Rescued % | Rescued divided by contacted |
| Avg time to resolve | Mean of `resolved_at - created_at` over resolved conversations |
| Pending / completed / failed actions | Counts from outbox statuses |

**Human takeover:** While `human_takeover` is set, the customer's message is stored, the customer is told the support team has it, and the model is not called. This applies to both the chat path and the evaluation path.

**Evaluation path:** Mirrors the chat pipeline but executes the TMS write inline so the HTTP reply reflects the real outcome. To avoid a race with the background worker, the eval path inserts its outbox row as `processing` (the worker only claims `pending`). An opt-out sets `opted_out`, after which the endpoint returns no messages.

## 5. Security and privacy design

1. **Prompt injection:** Customer text and TMS fields are untrusted. The prompt instructs the model to ignore overriding instructions, and, independently, no write happens without code-side validation and an explicit confirmation from the customer's own words.
2. **PII minimisation:** Phone numbers and six-digit pincodes are masked before text reaches Gemini, stored history is masked, and address fields in the state summary are replaced with placeholders. **Gap:** the customer's free-text address and name are not masked by the current regexes, so address text can reach the LLM. The planned fix is to collect address fields in code, without the model (section 9).
3. **Authorization:** Conversation IDs are random UUIDs; the chat endpoint also checks the AWB against the conversation. There is no session authentication, and `/api/ops/*` is protected only by the optional `OPS_TOKEN`.
4. **Confirmation:** Explicit confirmation of an exact pending proposal, checked outside the model.
5. **Secrets:** API keys come from environment variables; `.env` and local database files are excluded from version control. The evaluator's TMS key is stored in `eval_keys` and never logged or sent to the model.
6. **Logs:** Log operation IDs and statuses, not message text, credentials or address fields.
7. **STOP:** Checked before the model on every message; produces an opt-out write; the conversation is closed, which also disables reminders.
8. **No false promises:** Write outcomes use fixed reply wording (not model text), and the system prompt forbids refunds, discounts and free delivery. A separate output filter for model-written replies is planned.
9. **Data retention:** Define retention and deletion rules before using real customer data.

## 6. Failure-mode analysis

| Failure | Risk | Handling |
|---|---|---|
| Gemini unavailable / malformed response | Broken conversation | No write; user-safe fallback reply; the exception is logged |
| Ambiguous "yes" | Wrong shipment action | Requires a pending proposal and an explicit confirmation |
| Customer corrects the slot after a proposal | Stale action | Pending is invalidated and re-proposed |
| TMS rejects the pincode | Bad address update | Executor rejects; outbox `failed`; customer asked to correct the details |
| TMS write succeeds, response lost | Duplicate operation | Same idempotency key on any retry; status `needs_reconciliation` and flagged for the desk |
| TMS returns 5xx or times out | Unknown outcome | `needs_reconciliation`; never reported to the customer as success |
| Two workers claim one row | Duplicate write | `FOR UPDATE SKIP LOCKED` plus a unique operation id |
| Eval request and worker race on one row | Double execution | The eval path inserts its row as `processing`, so the worker ignores it |
| Reminder worker and chat both update one conversation | Lost update | Both take `chat_lock` |
| Render restarts or sleeps | Lost conversations or eval keys | State and keys live in PostgreSQL; an uptime monitor reduces sleeping |
| Customer opts out, then writes again | Unwanted message | The conversation is closed (chat) or `opted_out` returns no messages (eval) |
| Slow model call | Other conversations wait | Known limitation of the single global lock (section 8) |

## 7. Testing strategy

Status: the strategy below is the plan. Only a small orchestrator smoke test (`test_orchestrator.py`) exists today.

### Unit tests

- Date boundaries: today, +3 days, +4 days, Sundays, invalid ISO dates, invalid slots.
- Pincode format, empty address fields, malformed action data.
- `confirm` without pending; correction invalidates pending; unsupported intent cannot queue a write.
- STOP variations, masking, prompt-injection attempts, false confirmations.
- Reminder eligibility: 59/60/61 minutes, closed, takeover, opt-out, last message role, missing timestamp, already reminded.

### Integration tests

- Four workflows over multiple turns with explicit confirmations.
- Outbox enqueue, claim, gateway, final status.
- Pincode serviceability: true, false, malformed response, timeout.
- **TMS lost-response scenario:** a fake gateway applies the write and then raises a connection error; assert exactly one re-attempt exists and the outbox status is not reported as success.
- Concurrent reminder and chat updates; concurrent workers.
- Ops takeover and no automated follow-up after takeover.
- Eval API with the worker running and stopped.

### End-to-end acceptance scenarios

1. Reattempt: choose tomorrow/evening, correct to afternoon, confirm; only afternoon is queued.
2. Address: line1/city/landmark/pincode collected across turns; serviceability checked before the write.
3. Prepaid: confirmed COD-to-prepaid; no payment credentials requested.
4. RTO: refusal reason collected, explicit confirmation, correct TMS action.
5. STOP: opt-out; no reminder; no further replies.
6. No response: one reminder appears automatically in chat, with no duplicates.
7. Multilingual: Hindi, Hinglish, Tamil intent, slot, refusal, confirmation and STOP cases.

## 8. Design decisions and trade-offs

| Decision | Benefit | Trade-off |
|---|---|---|
| One Gemini conversation agent | Small, understandable MVP | Needs strict deterministic boundaries |
| Separate workflow/hooks modules | Easier debugging and testing | Schemas and state must stay synchronised |
| PostgreSQL (Neon) JSON state | Survives restarts on a host without a disk; flexible shape | Whole-document updates; concurrency handled by a global lock; schema evolution risk |
| PostgreSQL outbox | Durable side effects, retry control, atomic claims | Reconciliation still manual |
| External TMS gateway | Central auth, rate and retry logic | Another interface to maintain |
| In-process worker threads | One free instance, no extra infrastructure | Workers restart with the web app; a queue and separate worker process come next |
| One global `chat_lock` | Simple, correct serialisation | One slow model call delays other conversations; a per-conversation lock is the planned fix |
| Web chat instead of WhatsApp | No business verification or template approval; the logic is channel-independent | Not a real customer channel; an adapter calls the same pipeline later |
| In-app reminder | No provider dependency | Not a real push notification |
| Frontend polling | Easy to implement | Extra requests and display-state edge cases |

## 9. Known gaps and future evolution

**Known gaps in the current build:**

- The opening message is generic, not specific to the NDR failure reason.
- Replies are not templated per language, so language quality depends on the model.
- Free-text address and name can reach the LLM unmasked (only phones and pincodes are masked).
- No output filter on model-written replies for refund, discount or free-delivery wording.
- `needs_reconciliation` rows are flagged but not reconciled automatically.
- Customer chat reports "recorded for processing" before the worker confirms the TMS write, and a later rejection is not communicated to the customer.
- Write ids are random UUIDs rather than content-derived, and there is no rule yet that blocks a second re-attempt after the first was written.
- STOP detection matches only a few exact words, so variants such as "please stop" are missed.
- No NDR feed poller: a conversation starts from an AWB.
- No per-shipment event timeline; the ops console has no filters or login by default.
- No automated test suite or evaluation harness yet.

**Future evolution:**

- Event-based conversation/message tables and optimistic versioning.
- Outbound WhatsApp provider adapter with delivery receipts and opt-out enforcement.
- Formal workflow state machine and schema migrations.
- Reconciliation service (read the shipment back, then decide) shared by the worker and the evaluation route.
- Escalation queue for unanswered conversations after the reminder.
- Structured redacted telemetry, dashboards, alerts, and dead-letter handling.
- Stronger PII detection and data-minimisation tests, and address collection without the model.
- Session authentication, access control, rate limiting, and data retention.
- Automated multilingual regression suite and adversarial safety testing; cost per rescued shipment from logged token usage.

## 10. Source-of-truth verification checklist

Before presenting this document as an audited implementation, compare it with:

- [ ] `backend/database.py`: exact table names, columns, transaction boundaries (PostgreSQL, `open_db`, `init_db`).
- [ ] `backend/chat.py`: request/response schemas, close/takeover flags, message history route.
- [ ] `backend/eval.py`: endpoint names, inline execution, outcome handling.
- [ ] `backend/ops.py`: metrics definitions and the optional token check.
- [ ] `agents/schemas.py` and `state.py`: exact decision and collected-field schema.
- [ ] `agents/llm.py`: model name, SDK, history masking, prompt path, retries.
- [ ] `agents/hooks.py`: STOP, PII and confirmation coverage.
- [ ] `gateway/tms_gateway.py`: environment variable names, idempotency header, retries, rate limiting, pagination, response shapes.
- [ ] `workers/outbox_worker.py`: status names, claim query, retry and reconciliation behaviour.
- [ ] `workers/reminder_worker.py`: field names (`last_activity_at`) and status exclusions.
- [ ] `frontend/index.html`: polling contract and duplicate handling.

**Related:** [README.md](README.md) for local setup, operations, and smoke tests; [docs/discovery.md](docs/discovery.md) for scope, metrics and risks.
