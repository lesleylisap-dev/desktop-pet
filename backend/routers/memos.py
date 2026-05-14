import os
import json
from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional
from database import get_db, _lock
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from claude_client import call_claude

router = APIRouter()


class MemoCreate(BaseModel):
    content: str
    tags: Optional[list[str]] = None


class MemoSearch(BaseModel):
    query: str


@router.get("")
def list_memos():
    with _lock:
        db = get_db()
        rows = db.execute("SELECT * FROM memos ORDER BY created_at DESC LIMIT 50").fetchall()
        db.close()
    return [dict(r) for r in rows]


@router.post("")
def create_memo(body: MemoCreate):
    tags_json = json.dumps(body.tags or [], ensure_ascii=False)
    with _lock:
        db = get_db()
        cur = db.execute(
            "INSERT INTO memos (content, tags) VALUES (?,?)",
            (body.content, tags_json)
        )
        db.commit()
        row = db.execute("SELECT * FROM memos WHERE id=?", (cur.lastrowid,)).fetchone()
        db.close()
    return dict(row)


@router.delete("/{memo_id}")
def delete_memo(memo_id: int):
    with _lock:
        db = get_db()
        db.execute("DELETE FROM memos WHERE id=?", (memo_id,))
        db.commit()
        db.close()
    return {"ok": True}


@router.post("/search")
def search_memos(body: MemoSearch):
    with _lock:
        db = get_db()
        rows = db.execute("SELECT * FROM memos ORDER BY created_at DESC LIMIT 100").fetchall()
        db.close()
    if not rows:
        return {"answer": "暂无备忘录", "matches": []}

    memo_text = "\n".join(
        f"[{r['id']}] {r['created_at'][:16]}  {r['content']}" for r in rows
    )
    prompt = (
        f"以下是所有工作备忘录：\n\n{memo_text}\n\n"
        f"用户问题：{body.query}\n\n"
        "请根据备忘录内容回答用户的问题。如果没有相关记录，直接说没有找到相关内容。"
        "回答简洁，用中文。"
    )
    try:
        answer = call_claude([{"role": "user", "content": prompt}], max_tokens=512)
    except Exception as e:
        answer = f"搜索出错：{e}"

    return {"answer": answer, "matches": [dict(r) for r in rows[:5]]}
