import json
import os
import threading
from contextlib import contextmanager

from datetime import datetime, timezone
from pathlib import Path

import psycopg
from fastapi import HTTPException


ROOT = Path(__file__).resolve().parents[1]

chat_lock = threading.Lock()


def now_utc():
    return datetime.now(timezone.utc).isoformat()


class _DB:
    """Lets the existing code keep its '?' placeholders."""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        return self.conn.execute(sql.replace("?", "%s"), params)

    def commit(self):
        self.conn.commit()


@contextmanager
def open_db():
    conn = psycopg.connect(
        os.environ["DATABASE_URL"],
        connect_timeout=10,
        prepare_threshold=None   # required behind Neon's pooler
    )
    try:
        yield _DB(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():

    with open_db() as db:

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL,
                state_json TEXT NOT NULL,
                seq BIGSERIAL
            )
            """
        )

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                seq BIGSERIAL
            )
            """
        )

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS eval_keys (
                conversation_id TEXT PRIMARY KEY,
                api_key TEXT NOT NULL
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