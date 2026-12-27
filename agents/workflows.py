import uuid
import re

from .state import (
    merge_details,
    get_missing_fields,
    reset_workflow,
    empty_collected
)

from .hooks import validate_schedule


WORKFLOW_ACTIONS = {
    "schedule": "reattempt",
    "address_update": "address_update",
    "payment_change": "payment_change",
    "rto": "rto"
}

def validate_action_data(action, data):

    if action == "reattempt":
        return validate_schedule(
            data.get("date"),
            data.get("slot")
        )

    if action == "address_update":

        required = [
            "line1",
            "landmark",
            "city",
            "pincode"
        ]

        if not all(
            isinstance(data.get(field), str)
            and data[field].strip()
            for field in required
        ):
            return False

        return bool(
            re.fullmatch(
                r"[1-9]\d{5}",
                data["pincode"]
            )
        )

    if action == "payment_change":
        return data.get("mode") == "prepaid"

    if action == "rto":
        return bool(
            isinstance(data.get("reason"), str)
            and data["reason"].strip()
        )

    return False

def process_decision(decision, conversation):

    intent = decision.intent

    # ----------------------------------
    # Opt-out
    # ----------------------------------

    if intent == "opt_out":

        reset_workflow(conversation)

        return {
            "reply": "Your opt-out request has been received.",
            "action": "opt_out",
            "payload": {
                "id": str(uuid.uuid4()),
                "awb": conversation["awb"]
            }
        }

    # ----------------------------------
    # Escalation
    # ----------------------------------

    if intent == "escalate":

        conversation["pending"] = None

        return {
            "reply": decision.reply,
            "action": "escalate",
            "payload": {
                "awb": conversation["awb"]
            }
        }

    # ----------------------------------
    # Rejection
    # ----------------------------------

    if intent == "reject":

        reset_workflow(conversation)

        return {
            "reply": decision.reply,
            "action": "none",
            "payload": None
        }

    # ----------------------------------
    # Confirmation
    # ----------------------------------

    if intent == "confirm":

        pending = conversation.get("pending")

        if not pending:
            return {
                "reply": "Please confirm a proposed action first.",
                "action": "none",
                "payload": None
            }

        action = pending["action"]
        data = pending["data"]

        if action == "reattempt":

            if not validate_schedule(
                data["date"],
                data["slot"]
            ):

                conversation["pending"] = None

                return {
                    "reply": "Please choose another valid delivery date.",
                    "action": "none",
                    "payload": None
                }

            reset_workflow(conversation)

            return {
                "reply": "Your reattempt request has been received.",
                "action": "reattempt",
                "payload": {
                    "id": str(uuid.uuid4()),
                    "awb": conversation["awb"],
                    "date": data["date"],
                    "slot": data["slot"]
                }
            }

        # New write actions remain disabled
        # until Step 3 validation is implemented.
        conversation["pending"] = None

        # Address, payment, and RTO writes remain
    # disabled until their validations and
    # TMS integrations are complete.

    if intent == "confirm" and action in {
        "address_update",
        "payment_change",
        "rto"
    }:

        conversation["pending"] = None

        return {
            "reply": (
                "Thank you for confirming. "
                "Your request needs additional verification."
            ),
            "action": "none",
            "payload": None
        }

    # ----------------------------------
    # Collect workflow information
    # ----------------------------------

    current_workflow = conversation.get("workflow")

    if (
        intent == "other"
        and current_workflow in WORKFLOW_ACTIONS
        and not conversation.get("pending")
    ):
        intent = current_workflow

    if intent in WORKFLOW_ACTIONS:

        if current_workflow != intent:

            conversation["workflow"] = intent
            conversation["collected"] = empty_collected()

        # Any new workflow details invalidate
        # the previously proposed action.
        conversation["pending"] = None

        merge_details(conversation, decision)

        collected = conversation["collected"]

        missing = get_missing_fields(
            intent,
            collected
        )

        if missing:

            return {
                "reply": decision.reply,
                "action": "none",
                "payload": None
            }

        return prepare_confirmation(
            intent,
            conversation
        )

    # ----------------------------------
    # General conversation
    # ----------------------------------

    return {
        "reply": decision.reply,
        "action": "none",
        "payload": None
    }


def prepare_confirmation(workflow, conversation):

    collected = conversation["collected"]

    if workflow == "schedule":

        date = collected["date"]
        slot = collected["slot"]

        if not validate_schedule(date, slot):
            return {
                "reply": "Please choose a valid delivery date and slot.",
                "action": "none",
                "payload": None
            }

        data = {
            "date": date,
            "slot": slot
        }

        reply = (
            f"Please confirm delivery on {date} "
            f"during the {slot} slot."
        )

    elif workflow == "address_update":

        data = collected["address"].copy()

        reply = (
            "Please confirm your corrected address:\n"
            f"{data['line1']}, {data['landmark']}, "
            f"{data['city']} - {data['pincode']}"
        )

    elif workflow == "payment_change":

        data = {
            "mode": "prepaid"
        }

        reply = "Please confirm switching your order to prepaid."

    elif workflow == "rto":

        data = {
            "reason": collected["rto_reason"]
        }

        reply = "Please confirm that you want to return this order."

    else:
        return {
            "reply": "I couldn't understand the requested action.",
            "action": "none",
            "payload": None
        }

    conversation["pending"] = {
        "action": WORKFLOW_ACTIONS[workflow],
        "data": data
    }

    return {
        "reply": reply,
        "action": "none",
        "payload": None
    }