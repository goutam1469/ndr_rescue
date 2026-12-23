import os
import json
import sqlite3
from dotenv import load_dotenv

from gateway.tms_gateway import TMSGateway
from agents.orchestrator import handle_message

load_dotenv()

#Initialize Gateway
gateway = TMSGateway(
    api_key = os.getenv("TMS_API_KEY")
)

#Initialize database for pending actions
db = sqlite3.connect("outbox.db")

db.execute(
    """
    CREATE TABLE IF NOT EXISTS outbox (
        id TEXT PRIMARY KEY,
        action TEXT NOT NULL,
        payload TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
    )
    """
)

# Add status to an existing outbox table if it was created by the old schema.
columns = {
    row[1] for row in db.execute("PRAGMA table_info(outbox)")
}
if "status" not in columns:
    db.execute(
        "ALTER TABLE outbox "
        "ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'"
    )

def save_action(action, payload):

    with db:
        db.execute(
            """
                INSERT OR IGNORE INTO outbox
                (id, action, payload, status)
                VALUES(?, ?, ?, 'pending')
            """,
            (
                payload['id'],
                action,
                json.dumps(payload)
            )
        )

def start_conversation(awb):

    shipment = gateway.get_shipment(awb)

    conversation = {
        "awb": awb,
        "shipment": shipment,
        "date": None,
        "slot": None,
        "messages": []
    }

    return conversation

def process_message(conversation, message):
    result = handle_message(
        conversation,
        message
    )

    action = result["action"]
    payload = result["payload"]

    if action in ["reattempt", "opt_out"]:

        if not payload:
            raise ValueError("Missing action payload")

        save_action(action, payload)

        print("Queued action:", action)

        reply = "Your request has been recorded for processing"

    else:
        reply = result["reply"]

    return reply

def main():

    awb = input("Enter shipment AWB: ")
    
    conversation = start_conversation(awb)

    print("\nShipment loaded successfully.")
    print("Delivery Support Bot")
    print("Type 'stop' to quit. \n")

    while True:

        message = input("Customer: ")

        if message.lower() == "quit":
            break

        reply = process_message(
            conversation,
            message
        )

        print("Bot: ", reply)


if __name__ == "__main__":
    try:
        main()
    finally:
        db.close()
        gateway.close()