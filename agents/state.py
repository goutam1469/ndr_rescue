def empty_collected():
    return {
        "date": None,
        "slot": None,
        "address": {},
        "payment_mode": None,
        "rto_reason": None
    }


def initialize_state(conversation):

    conversation.setdefault("workflow", None)
    conversation.setdefault("collected", empty_collected())
    conversation.setdefault("pending", None)
    conversation.setdefault("messages", [])


def merge_details(conversation, decision):

    collected = conversation["collected"]

    if decision.date is not None:
        collected["date"] = decision.date

    if decision.slot is not None:
        collected["slot"] = decision.slot

    if decision.address is not None:
        address = decision.address.model_dump(
            exclude_none=True
        )

        collected["address"].update(address)

    if decision.payment_mode is not None:
        collected["payment_mode"] = decision.payment_mode

    if decision.rto_reason is not None:
        collected["rto_reason"] = decision.rto_reason


def get_missing_fields(workflow, collected):

    if workflow == "schedule":
        required = ["date", "slot"]

        return [
            field
            for field in required
            if not collected.get(field)
        ]

    if workflow == "address_update":
        required = [
            "line1",
            "city",
            "pincode",
            "landmark"
        ]

        address = collected.get("address", {})

        return [
            field
            for field in required
            if not address.get(field)
        ]

    if workflow == "payment_change":
        return (
            []
            if collected.get("payment_mode") == "prepaid"
            else ["payment_mode"]
        )

    if workflow == "rto":
        return (
            []
            if collected.get("rto_reason")
            else ["rto_reason"]
        )

    return []


def reset_workflow(conversation):

    conversation["workflow"] = None
    conversation["pending"] = None
    conversation["collected"] = empty_collected()