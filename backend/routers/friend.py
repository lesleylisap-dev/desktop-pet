import sys
import os
import json
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from fastapi import APIRouter, HTTPException
from database import get_db, _lock

router = APIRouter()


@router.get("/profile")
def get_profile():
    with _lock:
        db = get_db()
        rows = db.execute("SELECT key, value, updated_at FROM friend_profile").fetchall()
        db.close()
    return {r["key"]: {"value": r["value"], "updated_at": r["updated_at"]} for r in rows}


@router.get("/history")
def get_history():
    with _lock:
        db = get_db()
        rows = db.execute(
            "SELECT id, date, topic_type, topic_title, summary, created_at "
            "FROM friend_history ORDER BY id DESC LIMIT 30"
        ).fetchall()
        db.close()
    return [dict(r) for r in rows]


@router.get("/journal")
def get_journal(limit: int = 50):
    """Return all conversation journal entries, newest first."""
    with _lock:
        db = get_db()
        rows = db.execute(
            "SELECT id, date, card_type, card_title, card_summary, "
            "topic_summary, highlights, status, created_at "
            "FROM conversations ORDER BY id DESC LIMIT ?",
            (limit,)
        ).fetchall()
        db.close()
    result = []
    for r in rows:
        entry = dict(r)
        if entry["highlights"]:
            try:
                entry["highlights"] = json.loads(entry["highlights"])
            except Exception:
                entry["highlights"] = []
        else:
            entry["highlights"] = []
        result.append(entry)
    return result


@router.get("/journal/{conv_id}/messages")
def get_journal_messages(conv_id: int):
    """Return all chat messages for a specific conversation."""
    with _lock:
        db = get_db()
        conv = db.execute(
            "SELECT id, date, card_type, card_title, card_summary, "
            "topic_summary, highlights, status, created_at "
            "FROM conversations WHERE id=?", (conv_id,)
        ).fetchone()
        if not conv:
            db.close()
            raise HTTPException(status_code=404, detail="Conversation not found")
        messages = db.execute(
            "SELECT role, content, created_at FROM chat_messages "
            "WHERE conversation_id=? ORDER BY id",
            (conv_id,)
        ).fetchall()
        db.close()
    entry = dict(conv)
    if entry["highlights"]:
        try:
            entry["highlights"] = json.loads(entry["highlights"])
        except Exception:
            entry["highlights"] = []
    else:
        entry["highlights"] = []
    entry["messages"] = [dict(m) for m in messages]
    return entry


@router.delete("/reset")
def reset_profile():
    """Reset onboarding state (for testing)."""
    with _lock:
        db = get_db()
        db.execute("DELETE FROM friend_profile WHERE key='onboarded'")
        db.commit()
        db.close()
    return {"status": "reset"}
