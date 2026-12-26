import uuid
import logging

from .state import initialize_state
from .hooks import (
    pre_hook,
    mask_pii,
    extract_pincode,
    is_explicit_confirmation
)
from .llm import ask_llm
from .workflows import process_decision

logger = logging.getLogger(__name__)

def handle_message(conversation, message):

    # Initialize conversation memory
    initialize_state(conversation)

    # 1. Safety pre-hook
    safety = pre_hook(message)

    if safety == "OPT_OUT":

        conversation["pending"] = None
        conversation["workflow"] = None

        result = {
            "reply": "Your opt-out request has been received.",
            "action": "opt_out",
            "payload": {
                "id": str(uuid.uuid4()),
                "awb": conversation["awb"]
            }
        }

    else:

        # Extract pincode locally before masking
        pincode = extract_pincode(message)

        # Store it only when correcting an address
        if (
            pincode
            and conversation.get("workflow") == "address_update"
        ):
            conversation["collected"]["address"]["pincode"] = pincode

        # Mask message before Gemini receives it
        safe_message = mask_pii(message)

        # Ask Gemini
        try:

            decision = ask_llm(
                conversation,
                safe_message
            )

            # Do not allow Gemini alone to authorize writes.
            if decision.intent == "confirm":

                if not is_explicit_confirmation(message):

                    result = {
                        "reply": (
                            "Please explicitly confirm "
                            "the proposed action."
                        ),
                    "action": "none",
                    "payload": None
                }

                else:

                    result = process_decision(
                        decision,
                        conversation
                    )

            else:

                result = process_decision(
                    decision,
                    conversation
                )

        except Exception:

            logger.exception("Orchestrator failed while processing message")
            result = {
                "reply": (
                    "Sorry, I couldn't process that. "
                    "Please try again."
                ),
                "action": "none",
                "payload": None
            }

    # 5. Update conversation history
    conversation["messages"].append({
        "role": "user",
        "text": mask_pii(message)
    })

    conversation["messages"].append({
        "role": "model",
        "text": result["reply"]
    })

    return result