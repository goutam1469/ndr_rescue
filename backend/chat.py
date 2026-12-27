import json
import os
import uuid

import requests

from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException

from gateway.tms_gateway import TMSGateway
from agents.orchestrator import handle_message

from .database import chat_lock, open_db, now_utc
from .models import ChatRequest, ChatResponse


router = APIRouter()


@router.post("/api/chat", response_model=ChatResponse)
def chat(body: ChatRequest):

    awb = body.awb.strip()

    if not awb.isalnum():
        raise HTTPException(
            status_code=400,
            detail="Invalid AWB"
        )

    if not body.message.strip():
        raise HTTPException(
            status_code=400,
            detail="Message cannot be empty"
        )

    with chat_lock:

        with open_db() as db:

            # ----------------------------------
            # Existing conversation
            # ----------------------------------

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

            # ----------------------------------
            # New conversation
            # ----------------------------------

            else:

                try:

                    gateway = TMSGateway(
                        api_key=os.environ["TMS_API_KEY"]
                    )

                    try:
                        shipment = gateway.get_shipment(awb)

                    finally:
                        gateway.close()

                except requests.HTTPError as exc:

                    code = (
                        exc.response.status_code
                        if exc.response is not None
                        else 502
                    )

                    raise HTTPException(
                        status_code=404 if code == 404 else 502,
                        detail=(
                            "Shipment not found"
                            if code == 404
                            else "TMS could not load shipment"
                        )
                    ) from exc

                except requests.RequestException as exc:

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
                    "messages": [],
                    "created_at": now_utc(),
                    "resolved_at": None,
                    "resolution": None
                }

            # ----------------------------------
            # Closed conversation
            # ----------------------------------

            if conversation.get("closed"):

                return ChatResponse(
                    conversation_id=conv_id,
                    reply=(
                        "Your request is already "
                        "recorded for processing."
                    )
                )

            # ----------------------------------
            # Human takeover
            # ----------------------------------

            if conversation.get("human_takeover"):

                conversation.setdefault("messages", []).append({
                    "role": "user",
                    "text": body.message,
                    "timestamp": now_utc()
                })

                reply = (
                    "Your message has been sent "
                    "to our support team."
                )

                result = {
                    "action": "none",
                    "payload": None
                }

            # ----------------------------------
            # Gemini orchestrator
            # ----------------------------------

            else:

                try:
                    # Track the latest customer activity.
                    conversation["last_customer_message_at"] = (
                    datetime.now(timezone.utc).isoformat()
                    )
                    result = handle_message(
                        conversation,
                        body.message
                    )

                except Exception as exc:

                    raise HTTPException(
                        status_code=502,
                        detail="Chat service temporarily unavailable"
                    ) from exc

                reply = result.get(
                    "reply",
                    "I couldn't process that request."
                )

            # ----------------------------------
            # Save Outbox action
            # ----------------------------------

            action = result.get("action", "none")

            if action in (
                "reattempt",
                "address_update",
                "payment_change",
                "rto",
                "opt_out"
            ):

                payload = result.get("payload")

                if (
                    not isinstance(payload, dict)
                    or not payload.get("id")
                    or payload.get("awb") != awb
                ):
                    raise HTTPException(
                        status_code=500,
                        detail="Invalid Outbox payload"
                    )

                db.execute(
                    """
                    INSERT INTO outbox
                    (id, action, payload, status)
                    VALUES (?, ?, ?, 'pending')
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (
                        payload["id"],
                        action,
                        json.dumps(payload)
                    )
                )

                conversation["closed"] = True
                conversation["resolved_at"] = now_utc()

                conversation["resolution"] = f"{action}_requested"

                reply = (
                    "Your request has been "
                    "recorded for processing."
                )

            # ----------------------------------
            # Save conversation
            # ----------------------------------

            conversation["last_activity_at"] = now_utc()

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

            db.commit()

            return ChatResponse(
                conversation_id=conv_id,
                reply=reply
            )


# ==========================================
# CUSTOMER MESSAGE HISTORY
# ==========================================

@router.get("/api/chat/{conversation_id}/messages")
def chat_messages(conversation_id: str):

    # Local demo only.
    # Add conversation ownership checks before deployment.

    from .database import load_conversation

    with open_db() as db:

        state = load_conversation(
            db,
            conversation_id
        )

    return {
        "messages": [
            msg
            for msg in state.get("messages", [])
            if msg.get("role") in ("model", "operator", "reminder")
        ],
        "human_takeover": state.get(
            "human_takeover",
            False
        )
    }