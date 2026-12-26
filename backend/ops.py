import json

from datetime import datetime

from fastapi import APIRouter, HTTPException

from .database import (
    chat_lock,
    open_db,
    load_conversation,
    save_conversation,
    now_utc
)

from .models import OperatorMessage


router = APIRouter(prefix="/api/ops")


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
            ORDER BY rowid DESC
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
            ORDER BY rowid DESC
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
            )
        ]

        statuses = [
            row[0]
            for row in db.execute(
                "SELECT status FROM outbox"
            )
        ]

    contacted = sum(
        bool(state.get("messages"))
        for state in states
    )

    confirmed_outcomes = {
        "reattempt_confirmed",
        "address_updated",
        "prepaid_confirmed",
        "rto_confirmed"
    }

    rescued_outcomes = {
        "reattempt_confirmed",
        "address_updated",
        "prepaid_confirmed"
    }

    resolved = [
        state
        for state in states
        if state.get("resolution") in confirmed_outcomes
    ]

    rescued = sum(
        state.get("resolution") in rescued_outcomes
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
        "rescued_percentage": (
            round(rescued / contacted * 100, 1)
            if contacted else 0
        ),
        "avg_resolution_minutes": (
            round(sum(durations) / len(durations), 1)
            if durations else None
        ),
        "pending_actions": statuses.count("pending"),
        "completed_actions": statuses.count("done"),
        "failed_actions": sum(
            status in ("failed", "needs_reconciliation")
            for status in statuses
        ),
        "total_conversations": len(states)
    }