from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional
from database import get_db, _lock

router = APIRouter()


class TodoCreate(BaseModel):
    title: str
    detail: Optional[str] = None
    remind_at: Optional[str] = None
    priority: int = 1


class TodoUpdate(BaseModel):
    title: Optional[str] = None
    detail: Optional[str] = None
    remind_at: Optional[str] = None
    priority: Optional[int] = None
    status: Optional[str] = None


@router.get("")
def list_todos(status: str = "open"):
    with _lock:
        db = get_db()
        rows = db.execute(
            "SELECT * FROM todos WHERE status=? ORDER BY priority DESC, created_at DESC",
            (status,)
        ).fetchall()
        db.close()
    return [dict(r) for r in rows]


@router.post("")
def create_todo(body: TodoCreate):
    with _lock:
        db = get_db()
        cur = db.execute(
            "INSERT INTO todos (title, detail, remind_at, priority) VALUES (?,?,?,?)",
            (body.title, body.detail, body.remind_at, body.priority)
        )
        db.commit()
        row = db.execute("SELECT * FROM todos WHERE id=?", (cur.lastrowid,)).fetchone()
        db.close()
    return dict(row)


@router.patch("/{todo_id}")
def update_todo(todo_id: int, body: TodoUpdate):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if not fields:
        raise HTTPException(400, "No fields to update")
    set_clause = ", ".join(f"{k}=?" for k in fields)
    with _lock:
        db = get_db()
        db.execute(f"UPDATE todos SET {set_clause} WHERE id=?", (*fields.values(), todo_id))
        db.commit()
        row = db.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone()
        db.close()
    if not row:
        raise HTTPException(404, "Not found")
    return dict(row)


@router.post("/{todo_id}/done")
def mark_done(todo_id: int):
    with _lock:
        db = get_db()
        db.execute("UPDATE todos SET status='done' WHERE id=?", (todo_id,))
        db.commit()
        db.close()
    return {"ok": True}


@router.delete("/{todo_id}")
def delete_todo(todo_id: int):
    with _lock:
        db = get_db()
        db.execute("UPDATE todos SET status='cancelled' WHERE id=?", (todo_id,))
        db.commit()
        db.close()
    return {"ok": True}
