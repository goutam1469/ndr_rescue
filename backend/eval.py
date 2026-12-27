import json
import logging
import uuid

import requests

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agents.orchestrator import handle_message
from gateway.tms_gateway import TMSGateway
from workers.outbox_worker import execute_action

from .database import (
    chat_lock,
    open_db,
    now_utc
)


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/eval")

WRITE_ACTIONS = (
    "reattempt",
    "address_update",
    "payment_change",
    "rto",
    "opt_out"
)


# ==========================================
# REQUEST MODELS
# ==========================================

class StartConversationRequest(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class CustomerMessageRequest(BaseModel):
    text: str = Field(min_length=1)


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
        "last_activity_at": now_utc(),
        "closed": False
    }

    # Initial message for the customer.
    # This will become failure-reason-specific
    # when the NDR flows are completed.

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

            # The TMS key lives in the database, not in memory,
            # so it survives restarts. It is never put in the
            # conversation state or sent to the LLM.
            db.execute(
                """
                INSERT INTO eval_keys (conversation_id, api_key)
                VALUES (?, ?)
                """,
                (conversation_id, body.tms_api_key)
            )

            db.commit()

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

        with open_db() as db:

            key_row = db.execute(
                "SELECT api_key FROM eval_keys WHERE conversation_id = ?",
                (conversation_id,)
            ).fetchone()

            if not key_row:
                raise HTTPException(
                    status_code=404,
                    detail="Evaluation conversation not found"
                )

            api_key = key_row[0]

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

            # ----------------------------------
            # Opted out: never message again
            # ----------------------------------

            if conversation.get("opted_out"):

                return {"messages": []}

            # ----------------------------------
            # Closed conversation
            # ----------------------------------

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
            # Human takeover: the agent stays out
            # ----------------------------------

            if conversation.get("human_takeover"):

                conversation.setdefault("messages", []).append({
                    "role": "user",
                    "text": body.text,
                    "timestamp": now_utc()
                })

                conversation["last_activity_at"] = now_utc()

                db.execute(
                    "UPDATE conversations SET state_json = ? WHERE id = ?",
                    (
                        json.dumps(conversation, ensure_ascii=False),
                        conversation_id
                    )
                )

                db.commit()

                return {
                    "messages": [
                        {
                            "text": (
                                "Your message has been sent "
                                "to our support team."
                            )
                        }
                    ]
                }

            # ----------------------------------
            # Ask the orchestrator
            # ----------------------------------

            try:

                result = handle_message(
                    conversation,
                    body.text
                )

            except Exception:

                logger.exception("Orchestrator failed")

                result = {
                    "reply": (
                        "Sorry, I couldn't process that. "
                        "Please try again."
                    ),
                    "action": "none",
                    "payload": None
                }

            action = result.get("action", "none")

            reply = result.get(
                "reply",
                "I'm sorry, I couldn't process that."
            )

            payload = result.get("payload")

            # ----------------------------------
            # Execute TMS write-back
            # ----------------------------------

            if action in WRITE_ACTIONS:

                if (
                    not isinstance(payload, dict)
                    or not payload.get("id")
                    or payload.get("awb") != conversation["awb"]
                ):
                    raise HTTPException(
                        status_code=500,
                        detail="Invalid write-back payload"
                    )

                # STOP is permanent, whatever happens at the TMS.
                if action == "opt_out":
                    conversation["opted_out"] = True

                # Persist the write intent before sending anything
                # to the TMS. Status 'processing' keeps the
                # background worker from sending the same row.

                db.execute(
                    """
                    INSERT INTO outbox
                    (id, action, payload, status)
                    VALUES (?, ?, ?, 'processing')
                    ON CONFLICT (id) DO NOTHING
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

                    execute_action(
                        gateway=gateway,
                        operation_id=payload["id"],
                        action=action,
                        payload=payload
                    )

                except ValueError:

                    # Invalid data, for example a pincode
                    # that is not serviceable. Nothing was
                    # written, so the conversation stays open.

                    db.execute(
                        "UPDATE outbox SET status = 'failed' WHERE id = ?",
                        (payload["id"],)
                    )

                    reply = (
                        "We couldn't apply that change. "
                        "Please check the details and try again."
                    )

                except requests.HTTPError as exc:

                    code = (
                        exc.response.status_code
                        if exc.response is not None
                        else None
                    )

                    if (
                        code is not None
                        and 400 <= code < 500
                        and code != 429
                    ):

                        # The TMS refused the request.
                        db.execute(
                            "UPDATE outbox SET status = 'failed' WHERE id = ?",
                            (payload["id"],)
                        )

                        reply = (
                            "We couldn't apply that change. "
                            "Please check the details and try again."
                        )

                    else:

                        # Outcome unknown: the TMS may have applied
                        # the write even though the reply was lost.
                        db.execute(
                            """
                            UPDATE outbox
                            SET status = 'needs_reconciliation'
                            WHERE id = ?
                            """,
                            (payload["id"],)
                        )

                        conversation["closed"] = True
                        conversation["needs_human"] = True

                        reply = (
                            "Your request was received, "
                            "but we couldn't verify its status. "
                            "Our team will confirm it shortly."
                        )

                except requests.RequestException:

                    db.execute(
                        """
                        UPDATE outbox
                        SET status = 'needs_reconciliation'
                        WHERE id = ?
                        """,
                        (payload["id"],)
                    )

                    conversation["closed"] = True
                    conversation["needs_human"] = True

                    reply = (
                        "Your request was received, "
                        "but we couldn't verify its status. "
                        "Our team will confirm it shortly."
                    )

                else:

                    db.execute(
                        "UPDATE outbox SET status = 'done' WHERE id = ?",
                        (payload["id"],)
                    )

                    conversation["closed"] = True
                    conversation["resolved_at"] = now_utc()
                    conversation["resolution"] = f"{action}_confirmed"

                    # Read by the ops metrics.
                    conversation["resolution_action"] = action
                    conversation["outbox_id"] = payload["id"]

                    reply = (
                        "Your request has been "
                        "successfully recorded."
                    )

                finally:
                    gateway.close()

            # ----------------------------------
            # Save updated conversation
            # ----------------------------------

            conversation["last_activity_at"] = now_utc()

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