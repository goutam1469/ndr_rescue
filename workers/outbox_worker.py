"""
Process pending TMS write intents from SQLite outbox.
"""

import argparse
import json
import os
import sqlite3
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

from gateway.tms_gateway import TMSGateway

#----------Setup----------

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT/"outbox.db"

load_dotenv()

#-----------Claim pending action--------

def claim_next():

    #-----Atomically claim one pending action

    with sqlite3.connect(DB_PATH, timeout = 15) as db:

        db.execute("BEGIN IMMEDIATE")

        row = db.execute(
            """
                SELECT id, action, payload
                FROM outbox
                WHERE status = 'pending'
                ORDER BY rowid
                LIMIT 1
            """
        ).fetchone()

        if row:

            db.execute(
                """
                    UPDATE outbox
                    SET status = 'processing'
                    WHERE id = ?
                """,
                (row[0],)
            )

        return row

#----------Update action status

def set_status(operation_id, status):

    with sqlite3.connect(DB_PATH, timeout=15) as db:

        db.execute(
            """
                UPDATE outbox
                SET status = ?
                WHERE id = ?
            """,
            (status, operation_id)
        )

#---------Execute TMS action

def execute_action(gateway, operation_id, action, payload):

    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object")

    if payload.get("id") != operation_id:
        raise ValueError("Payload ID must match outbox ID")

    awb = payload.get("awb")

    if not isinstance(awb, str) or not awb:
        raise ValueError("Missing AWB")

    #--------Delivery reattempt

    if action == "reattempt":

        date = payload.get("date")
        slot = payload.get("slot")

        return gateway.reattempt_delivery(
            awb = awb,
            date = date,
            slot = slot,
            note = "Customer confirmed delivery reattempt",
            idempotency_key = operation_id
        )

    #--------Address update

    if action == "address_update":

        address = {
            "line1": payload.get("line1"),
            "landmark": payload.get("landmark"),
            "city": payload.get("city"),
            "pincode": payload.get("pincode")
        }

        if not all(
            isinstance(value, str) and value.strip()
            for value in address.values()
        ):
            raise ValueError("Incomplete address")

        # Check serviceability before writing
        serviceability = gateway.check_pincode(
            address["pincode"]
        )

        if (
            not isinstance(serviceability, dict)
            or serviceability.get("serviceable") is not True
        ):
            raise ValueError(
                "Pincode is not confirmed serviceable"
            )

        return gateway.update_address(
            awb=awb,
            line1=address["line1"],
            landmark=address["landmark"],
            city=address["city"],
            pincode=address["pincode"],
            idempotency_key=operation_id
        )

    #------Payment change

    if action == "payment_change":

        if payload.get("mode") != "prepaid":
            raise ValueError("Invalid payment mode")

        return gateway.change_payment_mode(
            awb=awb,
            idempotency_key=operation_id
        )

    #------RTO

    if action == "rto":

        reason = payload.get("reason")

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Missing RTO reason")

        return gateway.request_rto(
            awb=awb,
            reason=reason,
            idempotency_key=operation_id
        )

    #-------Opt out

    if action == "opt_out":

        return gateway.opt_out(
            awb = awb,
            idempotency_key = operation_id
        )
    
    raise ValueError(f"Unsupported action: {action}")

#---------Process one action----

def process_one(gateway):

    row = claim_next()

    if row is None:
        print("No pending actions found.")
        return False

    operation_id, action, raw_payload = row

    try:

        payload = json.loads(raw_payload)

        execute_action(
            gateway,
            operation_id,
            action,
            payload
        )

    #-------Invalid operation-------

    except (ValueError, TypeError) as exc:

        set_status(operation_id, "failed")

        print(f"{operation_id}: invalid operation ({exc})")

    #-----HTTP errors-------

    except requests.HTTPError as exc:

        status_code = (
            exc.response.status_code
            if exc.response is not None
            else None
        )

        if (
            status_code is not None
            and 400 <= status_code < 500
            and status_code != 429
        ):

            set_status(operation_id, "failed")

            print(
                f"{operation_id}: rejected by TMS "
                f"(HTTP {status_code})"
            )

        else:

            set_status(
                operation_id,
                "needs_reconciliation"
            )

            print(
                f"{operation_id}: uncertain TMS outcome "
                f"(HTTP {status_code})"
            )

    #-------Network errors

    except requests.RequestException as exc:

        set_status(
            operation_id,
            "needs_reconciliation"
        )

        print(
            f"{operation_id}: uncertain TMS outcome "
            f"({type(exc).__name__})"
        )

    #-----Unexpected Errors

    except Exception:

        set_status(
            operation_id,
            "needs_reconciliation"
        )

        raise

    # -------Success

    else:

        set_status(operation_id, "done")

        print(
            f"{operation_id}: {action} completed"
        )

    return True

#--------------Main worker---------

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--loop",
        action="store_true",
        help="Keep checking for new actions"
    )

    args = parser.parse_args()

    api_key = os.getenv("TMS_API_KEY")

    if not api_key:
        raise RuntimeError(
            "Set TMS_API_KEY in your .env file"
        )

    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"Outbox database not found: {DB_PATH}"
        )

    gateway = TMSGateway(api_key=api_key)
    print("Outbox worker started")
    print("Database:", DB_PATH)
    print("Checking for pending actions...")

    try:

        while True:

            worked = process_one(gateway)

            if not worked:

                if not args.loop:
                    break

                time.sleep(2)

    except KeyboardInterrupt:

        print("Worker stopped")

    finally:

        gateway.close()


if __name__ == "__main__":
    main()