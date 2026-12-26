import json
import sqlite3
import threading

from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "outbox.db"

chat_lock = threading.Lock()


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def open_db():
    return sqlite3.connect(DB_PATH, timeout=15)


def init_db():

    with open_db() as db:

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL,
                state_json TEXT NOT NULL
            )
            """
        )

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


def load_conversation(db, conversation_id):

    row = db.execute(
        """
        SELECT state_json
        FROM conversations
        WHERE id = ?
        """,
        (conversation_id,)
    ).fetchone()

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found"
        )

    return json.loads(row[0])


def save_conversation(db, conversation_id, state):

    db.execute(
        """
        UPDATE conversations
        SET state_json = ?
        WHERE id = ?
        """,
        (
            json.dumps(state, ensure_ascii=False),
            conversation_id
        )
    )