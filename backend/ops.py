import json
import os

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException

from .database import (
    chat_lock,
    open_db,
    load_conversation,
    save_conversation,
    now_utc
)

from .models import OperatorMessage


# ==========================================
# OPTIONAL TOKEN PROTECTION
# ==========================================
# Active only when the OPS_TOKEN environment variable is set.
# If you set it, the ops page must send it in an
# "X-Ops-Token" header, otherwise the page will get 401 errors.

def require_ops_token(x_ops_token: str = Header(default="")):

    expected = os.getenv("OPS_TOKEN")

    if expected and x_ops_token != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")


router = APIRouter(
    prefix="/api/ops",
    dependencies=[Depends(require_ops_token)]
)


RESCUE_ACTIONS = {"reattempt", "address_update", "payment_change"}
RESOLVING_ACTIONS = RESCUE_ACTIONS | {"rto"}


def _find_text(data, keys):
    """Best-effort lookup of a field in the TMS data stored with a conversation."""

    if isinstance(data, dict):

        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value:
                return value

        for value in data.values():
            found = _find_text(value, keys)
            if found:
                return found

    elif isinstance(data, list):

        for item in data:
            found = _find_text(item, keys)
            if found:
                return found

    return None


def _reason(state):

    return (
        _find_text(state.get("ndr"), ("reason_code", "reason", "ndr_reason"))
        or _find_text(state.get("shipment"), ("reason_code", "reason", "ndr_reason"))
    )


# ==========================================
# CONVERSATION LIST
# ==========================================

@router.get("/conversations")
def conversations():

    with open_db() as db:

        rows = db.execute(
            """
            SELECT id, awb, state_json
            FROM conversations
            ORDER BY seq DESC
            """
        ).fetchall()

    result = []

    for conv_id, awb, raw in rows:

        state = json.loads(raw)

        result.append({
            "id": conv_id,
            "awb": awb,
            "status": (
                "closed"
                if state.get("closed")
                else "active"
            ),
            "reason": _reason(state),
            "resolution": state.get("resolution"),
            "human_takeover": state.get(
                "human_takeover",
                False
            ),
            "message_count": len(
                state.get("messages", [])
            )
        })

    return result


# ==========================================
# CONVERSATION DETAILS
# ==========================================

@router.get("/conversations/{conversation_id}")
def conversation_detail(conversation_id: str):

    with open_db() as db:

        state = load_conversation(
            db,
            conversation_id
        )

    return {
        "id": conversation_id,
        "awb": state.get("awb"),
        "status": (
            "closed"
            if state.get("closed")
            else "active"
        ),
        "reason": _reason(state),
        "resolution": state.get("resolution"),
        "human_takeover": state.get(
            "human_takeover",
            False
        ),
        "messages": state.get("messages", [])
    }


# ==========================================
# HUMAN TAKEOVER
# ==========================================

@router.post("/conversations/{conversation_id}/takeover")
def takeover(conversation_id: str):

    return set_takeover(conversation_id, True)


@router.post("/conversations/{conversation_id}/release")
def release(conversation_id: str):

    return set_takeover(conversation_id, False)


def set_takeover(conversation_id, enabled):

    with chat_lock:

        with open_db() as db:

            state = load_conversation(
                db,
                conversation_id
            )

            state["human_takeover"] = enabled

            save_conversation(
                db,
                conversation_id,
                state
            )

    return {
        "status": "success",
        "human_takeover": enabled
    }


# ==========================================
# OPERATOR REPLY
# ==========================================

@router.post("/conversations/{conversation_id}/reply")
def operator_reply(
    conversation_id: str,
    body: OperatorMessage
):

    with chat_lock:

        with open_db() as db:

            state = load_conversation(
                db,
                conversation_id
            )

            if not state.get("human_takeover"):

                raise HTTPException(
                    status_code=400,
                    detail="Take over the conversation first"
                )

            state.setdefault("messages", []).append({
                "role": "operator",
                "text": body.text,
                "timestamp": now_utc()
            })

            state["last_activity_at"] = now_utc()

            save_conversation(
                db,
                conversation_id,
                state
            )

    return {
        "status": "success",
        "reply": body.text
    }


# ==========================================
# OUTBOX MONITORING
# ==========================================

@router.get("/outbox")
def outbox():

    with open_db() as db:

        rows = db.execute(
            """
            SELECT id, action, payload, status
            FROM outbox
            ORDER BY seq DESC
            """
        ).fetchall()

    result = []

    for operation_id, action, raw, status in rows:

        try:
            payload = json.loads(raw)

        except (ValueError, TypeError):
            payload = {}

        result.append({
            "id": operation_id,
            "action": action,
            "awb": payload.get("awb"),
            "status": status
        })

    return result


# ==========================================
# OPS METRICS
# ==========================================

@router.get("/stats")
def stats():

    with open_db() as db:

        states = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT state_json FROM conversations"
            ).fetchall()
        ]

        outbox_rows = db.execute(
            "SELECT id, status FROM outbox"
        ).fetchall()

    status_by_id = {row[0]: row[1] for row in outbox_rows}
    statuses = list(status_by_id.values())

    contacted = sum(
        bool(state.get("messages"))
        for state in states
    )

    # Resolved = the TMS write really completed
    # (the outbox row reached 'done').
    resolved = [
        state
        for state in states
        if state.get("resolution_action") in RESOLVING_ACTIONS
        and status_by_id.get(state.get("outbox_id")) == "done"
    ]

    rescued = sum(
        state["resolution_action"] in RESCUE_ACTIONS
        for state in resolved
    )

    durations = []

    for state in resolved:

        try:

            duration = (
                datetime.fromisoformat(state["resolved_at"])
                - datetime.fromisoformat(state["created_at"])
            ).total_seconds() / 60

            if duration >= 0:
                durations.append(duration)

        except (KeyError, ValueError, TypeError):
            pass

    return {
        "contacted": contacted,
        "resolved": len(resolved),
        "rescued": rescued,
        "rescued_percentage": (
            round(rescued / contacted * 100, 1)
            if contacted else 0
        ),
        "avg_resolution_minutes": (
            round(sum(durations) / len(durations), 1)
            if durations else None
        ),
        "pending_actions": (
            statuses.count("pending")
            + statuses.count("processing")
        ),
        "completed_actions": statuses.count("done"),
        "failed_actions": sum(
            status in ("failed", "needs_reconciliation")
            for status in statuses
        ),
        "total_conversations": len(states)
    }