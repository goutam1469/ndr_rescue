import re

from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo


# ==========================================
# SAFETY PRE-HOOK
# ==========================================

def pre_hook(message):

    text = message.strip().casefold()

    opt_out_commands = {
        "stop",
        "unsubscribe",
        "opt out"
    }

    if text in opt_out_commands:
        return "OPT_OUT"

    return "CONTINUE"


# ==========================================
# PII MASKING
# ==========================================

def mask_pii(message):

    # Indian phone numbers
    message = re.sub(
        r"(?<!\w)(?:\+91[\s-]?)?[6-9]\d{9}(?!\w)",
        "[PHONE]",
        message
    )

    # Six-digit pincodes
    message = re.sub(
        r"\b\d{6}\b",
        "[PINCODE]",
        message
    )

    return message


# ==========================================
# EXTRACT PINCODE LOCALLY
# ==========================================

def extract_pincode(message):

    match = re.search(
        r"\b[1-9]\d{5}\b",
        message
    )

    return match.group(0) if match else None


# ==========================================
# DATE VALIDATION
# ==========================================

def validate_schedule(date_string, slot):

    try:
        requested = date.fromisoformat(date_string)

    except (ValueError, TypeError):
        return False

    today = datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).date()

    if not today <= requested <= today + timedelta(days=3):
        return False

    if requested.weekday() == 6:
        return False

    return slot in {
        "morning",
        "afternoon",
        "evening"
    }


# ==========================================
# EXPLICIT CONFIRMATION
# ==========================================

def is_explicit_confirmation(message):

    text = message.strip().casefold()

    confirmations = {
        "yes",
        "yes confirm",
        "confirm",
        "confirmed",
        "haan",
        "han",
        "haan confirm"
    }

    return text in confirmations

# ==========================================
# TMS PINCODE VALIDATION
# ==========================================

def validate_pincode(pincode, gateway):

    if not isinstance(pincode, str):
        return False

    if not re.fullmatch(r"[1-9]\d{5}", pincode):
        return False

    result = gateway.check_pincode(pincode)

    # Fail closed if the response does not
    # explicitly confirm serviceability.
    if not isinstance(result, dict):
        return False

    return result.get("serviceable") is True
