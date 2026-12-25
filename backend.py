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