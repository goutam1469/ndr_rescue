from typing import Literal
from pydantic import BaseModel


class AddressDetails(BaseModel):
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None


class AgentDecision(BaseModel):

    intent: Literal[
        "schedule",
        "address_update",
        "payment_change",
        "rto",
        "confirm",
        "reject",
        "opt_out",
        "escalate",
        "other"
    ]

    reply: str

    date: str | None = None

    slot: Literal[
        "morning",
        "afternoon",
        "evening"
    ] | None = None

    address: AddressDetails | None = None

    payment_mode: Literal["prepaid"] | None = None

    rto_reason: str | None = None

    needs_more_information: bool = False