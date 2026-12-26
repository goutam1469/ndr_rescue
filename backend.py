import os
import json
import sqlite3
import threading
import uuid
from pathlib import Path

from dotenv import load_dotenv

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from gateway.tms_gateway import TMSGateway
from agents.orchestrator import handle_message


load_dotenv()


# ==========================================
# SETUP
# ==========================================

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "outbox.db"

app = FastAPI(title="Delivery Support")

# Keeps conversations sequential in this prototype
chat_lock = threading.Lock()


# ==========================================
# REQUEST AND RESPONSE MODELS
# ==========================================

class ChatRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=20)
    conversation_id: str | None = None
    message: str = Field(min_length=1, max_length=3000)


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str


# ==========================================
# DATABASE
# ==========================================

def open_db():
    return sqlite3.connect(DB_PATH, timeout=15)


def init_db():

    with open_db() as db:

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL,
                state_json TEXT NOT NULL
            )
            """
        )

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            )
            """
        )


init_db()


# ==========================================
# SERVE FRONTEND
# ==========================================

@app.get("/")
def index():

    return FileResponse(
        ROOT / "frontend" / "index.html"
    )

# ==========================================
# SERVE OPS CONSOLE
# ==========================================

@app.get("/ops")
def ops_console():

    return FileResponse(
        ROOT / "ops" / "index.html"
    )

# ==========================================
# CHAT ENDPOINT
# ==========================================

@app.post("/api/chat", response_model=ChatResponse)
def chat(body: ChatRequest):

    print("\n========== CHAT DEBUG ==========")
    print("AWB:", body.awb)
    print("Conversation ID:", body.conversation_id)

    awb = body.awb.strip()

    # ----------------------------------
    # Validate input
    # ----------------------------------

    if not awb or not awb.isalnum():
        raise HTTPException(
            status_code=400,
            detail="Invalid AWB"
        )

    if not body.message.strip():
        raise HTTPException(
            status_code=400,
            detail="Message cannot be empty"
        )

    # ----------------------------------
    # Lock conversation processing
    # ----------------------------------

    with chat_lock:

        with open_db() as db:

            # ==================================
            # EXISTING CONVERSATION
            # ==================================

            if body.conversation_id:

                row = db.execute(
                    """
                    SELECT awb, state_json
                    FROM conversations
                    WHERE id = ?
                    """,
                    (body.conversation_id,)
                ).fetchone()

                if not row:
                    raise HTTPException(
                        status_code=404,
                        detail="Conversation not found"
                    )

                if row[0] != awb:
                    raise HTTPException(
                        status_code=400,
                        detail="AWB does not match conversation"
                    )

                conv_id = body.conversation_id

                conversation = json.loads(row[1])

                print("Loaded existing conversation")
                print(
                    "History length:",
                    len(conversation.get("messages", []))
                )

            # ==================================
            # NEW CONVERSATION
            # ==================================

            else:

                try:

                    gateway = TMSGateway(
                        api_key=os.getenv("TMS_API_KEY")
                    )

                    try:
                        shipment = gateway.get_shipment(awb)

                    finally:
                        gateway.close()

                except requests.HTTPError as exc:

                    status = (
                        exc.response.status_code
                        if exc.response is not None
                        else 502
                    )

                    if status == 404:
                        raise HTTPException(
                            status_code=404,
                            detail="Shipment not found"
                        ) from exc

                    raise HTTPException(
                        status_code=502,
                        detail="TMS could not load shipment"
                    ) from exc

                except (
                    requests.RequestException,
                    ValueError
                ) as exc:

                    raise HTTPException(
                        status_code=502,
                        detail="TMS temporarily unavailable"
                    ) from exc

                conv_id = str(uuid.uuid4())

                conversation = {
                    "awb": awb,
                    "shipment": shipment,
                    "date": None,
                    "slot": None,
                    "pending": None,
                    "messages": []
                }

                print("Created new conversation:", conv_id)

            # ==================================
            # CHECK CLOSED CONVERSATION
            # ==================================
            # IMPORTANT:
            # Everything from here onward is
            # OUTSIDE the if/else blocks.
            # This fixes the second-message bug.
            # ==================================

            if conversation.get("closed"):

                return ChatResponse(
                    conversation_id=conv_id,
                    reply=(
                        "Your request is already "
                        "recorded for processing."
                    )
                )

            # ==================================
            # CALL ORCHESTRATOR
            # ==================================

            try:

                result = handle_message(
                    conversation,
                    body.message
                )

                print("Orchestrator result:", {
                    "action": result.get("action"),
                    "has_payload": bool(result.get("payload"))
                })

            except Exception as exc:

                print("Orchestrator error:", type(exc).__name__)

                raise HTTPException(
                    status_code=502,
                    detail="Chat service temporarily unavailable"
                ) from exc

            # ==================================
            # EXTRACT ORCHESTRATOR RESULT
            # ==================================

            action = result.get("action", "none")

            reply = result.get(
                "reply",
                "I couldn't process that request."
            )

            payload = result.get("payload")

            # ==================================
            # SAVE WRITE INTENTS TO OUTBOX
            # ==================================

            if action in ("reattempt", "opt_out"):

                if (
                    not isinstance(payload, dict)
                    or not payload.get("id")
                ):
                    raise HTTPException(
                        status_code=500,
                        detail="Missing stable outbox operation ID"
                    )

                if payload.get("awb") != awb:
                    raise HTTPException(
                        status_code=500,
                        detail="Outbox AWB mismatch"
                    )

                db.execute(
                    """
                    INSERT OR IGNORE INTO outbox
                    (id, action, payload, status)
                    VALUES (?, ?, ?, 'pending')
                    """,
                    (
                        payload["id"],
                        action,
                        json.dumps(payload)
                    )
                )

                conversation["closed"] = True

                reply = (
                    "Your request has been "
                    "recorded for processing."
                )

                print("Queued action:", action)

            # ==================================
            # SAVE CONVERSATION STATE
            # ==================================

            db.execute(
                """
                INSERT INTO conversations
                (id, awb, state_json)
                VALUES (?, ?, ?)

                ON CONFLICT(id)
                DO UPDATE SET
                    state_json = excluded.state_json
                """,
                (
                    conv_id,
                    awb,
                    json.dumps(
                        conversation,
                        ensure_ascii=False
                    )
                )
            )
            
            # Save conversation and Outbox together
            db.commit()

            # ==================================
            # RETURN RESPONSE
            # ==================================

            print("Returning reply successfully")
            print("========== END DEBUG ==========\n")

            return ChatResponse(
                conversation_id=conv_id,
                reply=reply
            )

# ==========================================
# OPS CONSOLE API
# ==========================================

@app.get("/api/ops/conversations")
def get_conversations():

    with open_db() as db:

        rows = db.execute(
            """
            SELECT id, awb, state_json
            FROM conversations
            ORDER BY rowid DESC
            """
        ).fetchall()

    conversations = []

    for row in rows:

        state = json.loads(row[2])

        conversations.append({
            "id": row[0],
            "awb": row[1],
            "status": (
                "closed"
                if state.get("closed")
                else "active"
            ),
            "message_count": len(
                state.get("messages", [])
            )
        })

    return conversations

#-----------Ops console API----------

@app.get("/api/ops/conversations/{conversation_id}")
def get_conversation(conversation_id: str):

    with open_db() as db:

        row = db.execute(
            """
            SELECT id, awb, state_json
            FROM conversations
            WHERE id = ?
            """,
            (conversation_id,)
        ).fetchone()

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found"
        )

    state = json.loads(row[2])

    return {
        "id": row[0],
        "awb": row[1],
        "status": (
            "closed"
            if state.get("closed")
            else "active"
        ),
        "messages": state.get("messages", [])
    }


@app.get("/api/ops/outbox")
def get_outbox():

    with open_db() as db:

        rows = db.execute(
            """
            SELECT id, action, payload, status
            FROM outbox
            ORDER BY rowid DESC
            """
        ).fetchall()

    actions = []

    for row in rows:

        payload = json.loads(row[2])

        actions.append({
            "id": row[0],
            "action": row[1],
            "awb": payload.get("awb"),
            "status": row[3]
        })

    return actions


@app.get("/api/ops/stats")
def get_ops_stats():

    with open_db() as db:

        total_conversations = db.execute(
            "SELECT COUNT(*) FROM conversations"
        ).fetchone()[0]

        pending_actions = db.execute(
            """
            SELECT COUNT(*)
            FROM outbox
            WHERE status = 'pending'
            """
        ).fetchone()[0]

        completed_actions = db.execute(
            """
            SELECT COUNT(*)
            FROM outbox
            WHERE status = 'done'
            """
        ).fetchone()[0]

        failed_actions = db.execute(
            """
            SELECT COUNT(*)
            FROM outbox
            WHERE status IN (
                'failed',
                'needs_reconciliation'
            )
            """
        ).fetchone()[0]

    return {
        "total_conversations": total_conversations,
        "pending_actions": pending_actions,
        "completed_actions": completed_actions,
        "failed_actions": failed_actions
    }