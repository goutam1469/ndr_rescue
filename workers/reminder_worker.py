import os
import json
import time
import sqlite3

from datetime import datetime, timezone, timedelta

from backend.database import DB_PATH


REMINDER_AFTER_MINUTES = int(
    os.getenv("REMINDER_AFTER_MINUTES", "60")
)

CHECK_INTERVAL_SECONDS = 30

REMINDER_TEXT = (
    "Just checking in! Would you like to "
    "continue with your delivery request?"
)


def utc_now():
    return datetime.now(timezone.utc)


def parse_timestamp(value):
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(value)

        if parsed.tzinfo is None:
            return None

        return parsed.astimezone(timezone.utc)

    except (ValueError, TypeError):
        return None


def needs_reminder(conversation, now):

    # Already reminded
    if conversation.get("reminder_sent"):
        return False

    # Conversation finished
    if conversation.get("closed"):
        return False

    if conversation.get("resolved_at"):
        return False

    # Human operator has taken over
    if conversation.get("human_takeover"):
        return False

    if conversation.get("status") in {
        "closed",
        "resolved",
        "opted_out",
        "human_takeover"
    }:
        return False

    # Only remind when the last message
    # came from the bot.
    messages = conversation.get("messages") or []

    if not messages:
        return False

    if messages[-1].get("role") != "model":
        return False

    last_activity = parse_timestamp(
        conversation.get("last_customer_message_at")
    )

    if last_activity is None:
        return False

    elapsed = now - last_activity

    return elapsed >= timedelta(
        minutes=REMINDER_AFTER_MINUTES
    )


def check_reminders():

    now = utc_now()
    reminders_sent = 0

    with sqlite3.connect(
        DB_PATH,
        timeout=10
    ) as conn:

        conn.execute("BEGIN IMMEDIATE")

        rows = conn.execute(
            """
            SELECT conversation_id, state_json
            FROM conversations
            """
        ).fetchall()

        for conversation_id, state_json in rows:

            conversation = json.loads(state_json)

            if not needs_reminder(conversation, now):
                continue

            # Record reminder in conversation history.
            conversation.setdefault(
                "messages", []
            ).append({
                "role": "reminder",
                "content": REMINDER_TEXT
            })

            conversation["reminder_sent"] = True
            conversation["reminder_sent_at"] = (
                now.isoformat()
            )

            conn.execute(
                """
                UPDATE conversations
                SET state_json = ?
                WHERE conversation_id = ?
                """,
                (
                    json.dumps(
                        conversation,
                        ensure_ascii=False
                    ),
                    conversation_id
                )
            )

            reminders_sent += 1

        conn.commit()

    return reminders_sent


def main():

    print("Reminder worker started.")

    while True:

        try:
            count = check_reminders()

            if count:
                print(
                    f"Recorded {count} reminder(s)."
                )

        except Exception as exc:
            print(
                "Reminder worker error:",
                type(exc).__name__
            )

        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()