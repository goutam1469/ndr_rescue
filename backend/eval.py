import json
import os
import uuid

import requests

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agents.orchestrator import handle_message
from gateway.tms_gateway import TMSGateway

from .database import (
    chat_lock,
    open_db,
    now_utc
)


router = APIRouter(prefix="/api/eval")


# ==========================================
# REQUEST MODELS
# ==========================================

class StartConversationRequest(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class CustomerMessageRequest(BaseModel):
    text: str = Field(min_length=1)


# ==========================================
# EVALUATION CREDENTIALS
# ==========================================

# Local prototype only.
# Keep credentials out of conversation state,
# Gemini prompts, and the SQLite database.

eval_keys = {}


# ==========================================
# START EVALUATION CONVERSATION
# ==========================================

@router.post("/conversations")
def start_eval_conversation(
    body: StartConversationRequest
):

    gateway = TMSGateway(
        api_key=body.tms_api_key
    )

    try:

        # Fetch the NDR for this shipment
        ndr = gateway._request(
            method="GET",
            endpoint="/v1/ndr",
            params={"awb": body.awb}
        )

        # Fetch shipment details
        shipment = gateway.get_shipment(body.awb)

    except requests.RequestException as exc:

        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve shipment from TMS"
        ) from exc

    finally:
        gateway.close()

    conversation_id = str(uuid.uuid4())

    conversation = {
        "awb": body.awb,
        "ndr": ndr,
        "shipment": shipment,
        "date": None,
        "slot": None,
        "pending": None,
        "messages": [],
        "created_at": now_utc(),
        "closed": False
    }

    # Initial message for the customer.
    # This will become failure-reason-specific
    # when we complete the NDR flows.

    initial_message = (
        "Hello! We couldn't complete your delivery. "
        "I'm here to help resolve the issue. "
        "Would you like to arrange another delivery attempt?"
    )

    conversation["messages"].append({
        "role": "model",
        "text": initial_message
    })

    with chat_lock:

        with open_db() as db:

            db.execute(
                """
                INSERT INTO conversations
                (id, awb, state_json)
                VALUES (?, ?, ?)
                """,
                (
                    conversation_id,
                    body.awb,
                    json.dumps(
                        conversation,
                        ensure_ascii=False
                    )
                )
            )

            db.commit()

        eval_keys[conversation_id] = body.tms_api_key

    return {
        "conversation_id": conversation_id,
        "messages": [
            {"text": initial_message}
        ]
    }


# ==========================================
# PROCESS EVALUATION CUSTOMER MESSAGE
# ==========================================

@router.post("/conversations/{conversation_id}/messages")
def eval_customer_message(
    conversation_id: str,
    body: CustomerMessageRequest
):

    with chat_lock:

        api_key = eval_keys.get(conversation_id)

        if not api_key:
            raise HTTPException(
                status_code=404,
                detail="Evaluation conversation not found"
            )

        with open_db() as db:

            row = db.execute(
                """
                SELECT state_json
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

            conversation = json.loads(row[0])

            if conversation.get("closed"):

                return {
                    "messages": [
                        {
                            "text": (
                                "Your request has already "
                                "been recorded."
                            )
                        }
                    ]
                }

            # ----------------------------------
            # Ask the Gemini orchestrator
            # ----------------------------------

            result = handle_message(
                conversation,
                body.text
            )

            action = result.get("action", "none")

            reply = result.get(
                "reply",
                "I'm sorry, I couldn't process that."
            )

            payload = result.get("payload")

            # ----------------------------------
            # Execute TMS write-back
            # ----------------------------------

            if action in ("reattempt", "opt_out"):

                if (
                    not isinstance(payload, dict)
                    or not payload.get("id")
                    or payload.get("awb") != conversation["awb"]
                ):
                    raise HTTPException(
                        status_code=500,
                        detail="Invalid write-back payload"
                    )

                # Persist the write intent before
                # sending anything to the TMS.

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

                db.commit()

                gateway = TMSGateway(api_key=api_key)

                try:

                    if action == "reattempt":

                        gateway.reattempt_delivery(
                            awb=payload["awb"],
                            date=payload["date"],
                            slot=payload["slot"],
                            idempotency_key=payload["id"]
                        )

                    elif action == "opt_out":

                        gateway.opt_out(
                            awb=payload["awb"],
                            idempotency_key=payload["id"]
                        )

                except requests.RequestException:

                    # The TMS may have completed the
                    # write even if the response was lost.

                    db.execute(
                        """
                        UPDATE outbox
                        SET status = 'needs_reconciliation'
                        WHERE id = ?
                        """,
                        (payload["id"],)
                    )

                    reply = (
                        "Your request was received, "
                        "but we couldn't verify its status."
                    )

                else:

                    db.execute(
                        """
                        UPDATE outbox
                        SET status = 'done'
                        WHERE id = ?
                        """,
                        (payload["id"],)
                    )

                    reply = (
                        "Your request has been "
                        "successfully recorded."
                    )

                finally:
                    gateway.close()

                conversation["closed"] = True

            # ----------------------------------
            # Save updated conversation
            # ----------------------------------

            db.execute(
                """
                UPDATE conversations
                SET state_json = ?
                WHERE id = ?
                """,
                (
                    json.dumps(
                        conversation,
                        ensure_ascii=False
                    ),
                    conversation_id
                )
            )

            db.commit()

    return {
        "messages": [
            {"text": reply}
        ]
    }