"""
Chat Logger
Connects to database/chatlogs.db and saves full conversation logs
when a chat session ends (widget closed or reset).
"""

import sqlite3
import json
import os
from datetime import datetime


CHATLOGS_DB = os.path.join("database", "chatlogs.db")
SCHEMA_FILE = os.path.join("database", "chatlogs_schema.sql")


def _get_connection():
    os.makedirs("database", exist_ok=True)
    conn = sqlite3.connect(CHATLOGS_DB, check_same_thread=False)
    return conn


def init_db():
    """Create the chatlogs database and table if they don't exist."""
    conn = _get_connection()
    try:
        schema_path = SCHEMA_FILE
        if os.path.exists(schema_path):
            with open(schema_path, "r") as f:
                conn.executescript(f.read())
        else:
            # Inline fallback so the app never crashes if the file is missing
            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT,
                    conversation TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
        conn.commit()
    finally:
        conn.close()


def save_conversation(session_id: str, history: list):
    """
    Persist the full conversation history for a session.
    history is a list of {"role": "user"|"assistant", "content": "..."} dicts.
    Skips saving if the history is empty.
    """
    if not history:
        return

    conn = _get_connection()
    try:
        conn.execute(
            "INSERT INTO conversations (session_id, conversation) VALUES (?, ?)",
            (session_id, json.dumps(history, ensure_ascii=False))
        )
        conn.commit()
    finally:
        conn.close()


def get_conversations(session_id: str = None):
    """
    Retrieve saved conversations.
    If session_id is provided, returns only that session's logs.
    Returns a list of dicts with id, session_id, conversation (parsed), created_at.
    """
    conn = _get_connection()
    try:
        if session_id:
            rows = conn.execute(
                "SELECT id, session_id, conversation, created_at FROM conversations WHERE session_id = ? ORDER BY created_at DESC",
                (session_id,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, session_id, conversation, created_at FROM conversations ORDER BY created_at DESC"
            ).fetchall()

        result = []
        for row in rows:
            try:
                convo = json.loads(row[2])
            except Exception:
                convo = row[2]
            result.append({
                "id": row[0],
                "session_id": row[1],
                "conversation": convo,
                "created_at": row[3]
            })
        return result
    finally:
        conn.close()


# Initialise the DB as soon as this module is imported
init_db()