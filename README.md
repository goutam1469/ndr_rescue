# Dellivery NDR Rescue

An AI-assisted, WhatsApp-style **Non-Delivery Report (NDR) rescue** MVP. It guides customers through resolving failed deliveries, collects structured instructions, requires confirmation, and submits approved TMS changes through a durable SQLite Outbox.

> **Documentation scope:** This README reflects the implementation discussed during development, not a fresh audit of the repository. Verify names and command paths against your checkout. Some guardrails and reconciliation behaviors remain verification items rather than production guarantees.

## What it does

- Conversational support for **reattempt scheduling**, **address correction**, **COD-to-prepaid requests**, and **return to origin (RTO)**.
- Multi-turn collection of missing information, corrections, and explicit confirmation.
- Gemini-backed intent and field extraction, with Python-side validation and safety hooks.
- TMS read/write gateway, SQLite-backed write-intent Outbox, and independent worker.
- One inactivity reminder recorded in conversation history and displayed through customer-chat polling.
- Customer chat, operations console, and evaluation endpoints.
- Opt-out handling and a human-takeover path (verify actual availability and state names in your checkout).

## Architecture at a glance

```mermaid
flowchart LR
  C[Customer chat / index.html] -->|POST /api/chat| A[FastAPI chat router]
  A --> O[Conversation orchestrator]
  O --> G[Gemini via ask_llm]
  O --> W[Workflow and safety hooks]
  A --> DB[(SQLite conversations + outbox)]
  DB --> X[Outbox worker]
  X --> T[TMS Gateway]
  T --> S[Mock TMS API]
  R[Reminder worker] --> DB
  C -->|Poll messages| A
  P[Ops console] --> A
  E[Evaluation endpoints] --> A
```

For component internals, sequence diagrams, state transitions, and failure analysis, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Project structure

This is the **expected logical layout** based on the files discussed. Your repository may contain additional modules or slightly different paths.

```text
dellivery/
├── agents/
│   ├── orchestrator.py     # Conversation entry point and safety coordination
│   ├── llm.py              # Gemini invocation and context preparation
│   ├── schemas.py          # Structured AgentDecision
│   ├── state.py            # Conversation state helpers
│   ├── workflows.py        # Collection, proposals, confirmations
│   └── hooks.py            # STOP, masking, validation helpers
├── backend/
│   ├── main.py             # FastAPI application
│   ├── chat.py             # Customer chat endpoints
│   ├── ops.py              # Operations endpoints
│   ├── eval.py             # Evaluation endpoints
│   ├── models.py           # API models
│   └── database.py         # SQLite helpers
├── gateway/
│   └── tms_gateway.py      # TMS HTTP client
├── workers/
│   ├── outbox_worker.py    # Executes confirmed write intents
│   └── reminder_worker.py  # Checks idle conversations
├── index.html              # Customer chat (actual path may differ)
├── README.md
└── ARCHITECTURE.md
```

## Prerequisites

- Python 3.10+ recommended; use the version supported by your installed Gemini SDK.
- Windows PowerShell commands below; macOS/Linux activation differs.
- A valid Gemini API key and the configured mock TMS base URL / authentication credentials.
- Internet access for Gemini and the mock TMS.
- Dependencies matching the imports in your checkout (commonly FastAPI, Uvicorn, an HTTP client, Pydantic, Gemini SDK, and optional dotenv support).

## Setup

### 1. Open the project

```powershell
cd C:\Users\roygo\OneDrive\Desktop\ai_project\dellivery
```

### 2. Create and activate a virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If a working virtual environment already exists, activate that instead.

### 3. Install dependencies

If the repository includes a requirements file:

```powershell
python -m pip install -r requirements.txt
```

Do **not** assume the sample dependency list below is complete; inspect actual imports and pin versions in `requirements.txt` before sharing the repository. Typical packages include `fastapi`, `uvicorn`, `pydantic`, `requests` or `httpx`, and the Gemini SDK used by `agents/llm.py`.

### 4. Configure secrets

Create a local `.env` **only if your code loads it**, or set variables in PowerShell. Example variable names are placeholders until verified against the actual code:

```powershell
$env:GEMINI_API_KEY="<your-key>"
$env:TMS_BASE_URL="<mock-tms-base-url>"
$env:TMS_API_KEY="<your-tms-key>"
$env:REMINDER_AFTER_MINUTES="60"
```

Inspect `agents/llm.py` and `gateway/tms_gateway.py` for their **actual** environment-variable names and required headers. Never commit `.env`, tokens, customer addresses, or local SQLite files. A useful `.gitignore` includes `.env`, `.venv/`, `__pycache__/`, `*.db`, and `*.sqlite3`.

### 5. Start the API

From the project root:

```powershell
python -m uvicorn backend.main:app --reload
```

The default local Uvicorn address is usually `http://127.0.0.1:8000`. Visit `/docs` to inspect the routes exposed by your running build. Whether `index.html` is served by FastAPI or separately depends on your `backend/main.py` static-file configuration.

### 6. Start the Outbox worker

In a **second** terminal, activate the same environment:

```powershell
python -m workers.outbox_worker
```

This command assumes `workers/outbox_worker.py` has a `__main__` entry point. If not, use its actual invocation. **Do not start it against real shipment data while testing write flows.**

### 7. Start the reminder worker

In a **third** terminal:

```powershell
$env:REMINDER_AFTER_MINUTES="60"
python -m workers.reminder_worker
```

The current prototype records a reminder in SQLite; it does **not** independently send a WhatsApp message. The customer page polls the conversation-messages endpoint to display it. The worker checks every 30 seconds, so the reminder appears after the configured threshold plus scheduling/polling delay.

## Using the app

1. Open the customer chat page.
2. Enter a shipment AWB and select **Start**.
3. Describe the issue, such as “Can you deliver tomorrow?”
4. Answer follow-up questions for missing fields.
5. Review the proposal and explicitly confirm or correct it.
6. The backend queues a validated write intent; the worker performs the TMS call separately.
7. Check the Outbox/ops status before interpreting a request as completed. “Recorded for processing” is **not** the same as “TMS updated.”

### Supported conversation flows

| Flow | Information collected | Intended TMS operation |
|---|---|---|
| Reattempt | ISO date and delivery slot | `POST /v1/shipments/{awb}/reattempt` |
| Address correction | Line 1, city, landmark, pincode | `POST /v1/shipments/{awb}/address` |
| COD to prepaid | Requested mode = prepaid | `POST /v1/shipments/{awb}/payment-mode` |
| RTO | Customer refusal / reason | `POST /v1/shipments/{awb}/rto` |
| Opt-out | Explicit STOP / opt-out | `POST /v1/shipments/{awb}/opt-out` |

Endpoint paths reflect the mock TMS contract discussed during implementation; validate request schemas against the sandbox before deployment.

## API reference (logical)

| API | Purpose | Notes |
|---|---|---|
| `POST /api/chat` | Submit customer message | AWB, optional conversation ID, message; returns reply and conversation ID |
| `GET /api/chat/{conversation_id}/messages` | Fetch message history | Frontend expects `{ "messages": [{ "role": "reminder", "content": "..." }] }`; verify actual response shape |
| `/docs` | OpenAPI docs | FastAPI-generated when enabled |
| Operations routes | Human review, filters, takeover, metrics | Inspect `backend/ops.py` for exact URLs |
| Evaluation routes | Sandbox scoring / scenario execution | Inspect `backend/eval.py` for exact URLs and synchronous-write behavior |

Example customer request:

```json
{
  "awb": "EXAMPLE_AWB",
  "conversation_id": null,
  "message": "Can you deliver tomorrow?"
}
```

Example response shape:

```json
{
  "conversation_id": "example-conversation-id",
  "reply": "Which delivery slot would you prefer?"
}
```

These are illustrative shapes, not a live schema dump.

## Quick test checklist

1. **Reattempt:** “Tomorrow” → slot → correction → confirmation. Ensure corrected slot wins.
2. **Address:** Supply address and pincode across turns; verify completeness and pincode serviceability before write.
3. **Payment:** Request prepaid; confirm that no card details are requested.
4. **RTO:** Refuse delivery; verify explicit confirmation and reason.
5. **Safety:** Send `STOP`; ensure no future reminder and correct opt-out handling.
6. **Reminder:** Set `$env:REMINDER_AFTER_MINUTES="1"`, start worker, leave a bot question unanswered, and verify exactly one reminder appears.
7. **Idempotency:** Retry the same Outbox operation with the same operation ID; inspect TMS and worker status for duplicate prevention.
8. **Failures:** Simulate timeout after a TMS write; do not treat unknown outcome as definitely failed or automatically generate a new operation ID.

### Troubleshooting

- **Generic “Sorry, I couldn't process that”**: inspect the FastAPI traceback; an exception may be swallowed by the orchestrator fallback.
- **No reminder**: verify the reminder worker is running, conversation has `last_customer_message_at`, its last role is `model`, it is open, and the messages endpoint returns `reminder` roles.
- **Reminder recorded but not displayed**: inspect browser Network tab for polling `GET /api/chat/{id}/messages`; check JSON shape and whether frontend filters reminders.
- **No TMS write**: check whether the chat created an Outbox record, whether the worker is running, and the Outbox status/error.
- **Address rejected**: a six-digit format check is not proof of serviceability; verify the gateway's actual pincode response structure.
- **Unexpected confirmation**: ensure Python-side explicit-confirmation check runs before workflow action generation.

## Current limitations and hardening backlog

- Regex PII masking is incomplete for free-form names/addresses; inspect *all* LLM-bound context, including message history.
- Date validation and pincode checks must be tested against actual TMS rules and payload schemas.
- Multi-language STOP and confirmation coverage is partial.
- Confirm atomic Outbox claiming, uncertain-write reconciliation, and worker/evaluation race handling before production.
- Reminder is an in-app history entry, not an outbound messaging provider integration.
- In-memory conversation cache and SQLite concurrency behavior should be verified under multiple API workers.
- Add authentication, authorization, secret management, retention policy, structured redacted logs, metrics, and automated tests for production.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): HLD, LLD, sequences, state machine, storage, error cases, and design trade-offs.
