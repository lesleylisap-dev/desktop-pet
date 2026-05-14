import os
import json
from fastapi import APIRouter
from pydantic import BaseModel
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from claude_client import call_claude

router = APIRouter()


class ChatRequest(BaseModel):
    message: str
    context: str = ""


class ParseTodoRequest(BaseModel):
    text: str


def _get_live_meetings():
    """Query Outlook directly for next 14 days. Falls back to DB cache."""
    from datetime import datetime, timedelta
    now = datetime.now()
    try:
        from routers.calendar_outlook import _run_sync, _fetch_upcoming
        result = _run_sync(lambda o: _fetch_upcoming(o, hours=336))
        if isinstance(result, list):
            cutoff = (now + timedelta(days=14)).strftime("%Y-%m-%d")
            today_str = now.strftime("%Y-%m-%d %H:%M")
            return [m for m in result if m["start_time"] >= today_str and m["start_time"][:10] < cutoff]
    except Exception:
        pass
    # Fallback: DB cache
    from database import get_db, _lock
    today = now.strftime("%Y-%m-%d")
    with _lock:
        db = get_db()
        rows = db.execute(
            "SELECT subject, start_time, end_time, location FROM calendar_cache "
            "WHERE start_time >= ? AND start_time < ? ORDER BY start_time LIMIT 50",
            (today, (now + timedelta(days=14)).strftime("%Y-%m-%d"),)
        ).fetchall()
        db.close()
    return [dict(r) for r in rows]


def _build_context():
    """Fetch todos + upcoming calendar events to inject into system prompt."""
    from database import get_db, _lock
    from datetime import datetime, timedelta
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        with _lock:
            db = get_db()
            todos = db.execute(
                "SELECT title, remind_at, priority, status FROM todos WHERE status='open' ORDER BY priority DESC LIMIT 20"
            ).fetchall()
            db.close()
        meetings = _get_live_meetings()
    except Exception:
        return ""

    parts = [f"当前时间：{now.strftime('%Y-%m-%d %H:%M')}"]

    if todos:
        todo_lines = []
        for t in todos:
            line = f"- {t['title']}"
            if t['remind_at']:
                line += f"（提醒：{t['remind_at'][:16]}）"
            if t['priority'] >= 2:
                line += f"【优先级{'高' if t['priority']==2 else '紧急'}】"
            todo_lines.append(line)
        parts.append("待办事项（未完成）：\n" + "\n".join(todo_lines))

    if meetings:
        meeting_lines = []
        for m in meetings:
            day = m['start_time'][:10]
            label = "今天" if day == today else ("明天" if day == tomorrow else day)
            line = f"- {label} {m['start_time'][11:16]}–{m['end_time'][11:16] if m['end_time'] else '?'}  {m['subject']}"
            if m['location']:
                line += f"  @{m['location']}"
            meeting_lines.append(line)
        parts.append("日历安排（未来14天）：\n" + "\n".join(meeting_lines))

    return "\n\n".join(parts)


@router.post("/chat")
def chat(body: ChatRequest):
    ctx = body.context or _build_context()
    system = "你是一个贴心的桌面秘书助手，帮助用户管理工作。回答简洁，用中文。"
    if ctx:
        system += f"\n\n你已知道以下用户信息，可直接基于此回答，无需说'我没有权限访问'：\n{ctx}"
    try:
        reply = call_claude([{"role": "user", "content": body.message}], system=system)
        return {"reply": reply}
    except Exception as e:
        return {"reply": f"出错了：{e}"}


@router.post("/parse-todo")
def parse_todo(body: ParseTodoRequest):
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    prompt = (
        f"当前时间：{now}\n"
        f"用户输入：{body.text}\n\n"
        "请将上述内容解析为待办事项，返回JSON格式：\n"
        '{"title": "...", "detail": "...", "remind_at": "YYYY-MM-DD HH:MM", "priority": 1}\n'
        "如果没有具体时间，remind_at为null。priority: 1普通 2高 3紧急。"
        "只返回JSON，不要其他文字。"
    )
    try:
        text = call_claude([{"role": "user", "content": prompt}], max_tokens=200).strip()
        if "```" in text:
            text = text.split("```")[1].replace("json", "").strip()
        return json.loads(text)
    except Exception:
        return {"title": body.text, "detail": None, "remind_at": None, "priority": 1}


@router.post("/daily-briefing")
def daily_briefing():
    from database import get_db, _lock
    from datetime import datetime
    today = datetime.now().strftime("%Y-%m-%d")

    with _lock:
        db = get_db()
        todos = db.execute(
            "SELECT title, remind_at FROM todos WHERE status='open' ORDER BY priority DESC LIMIT 10"
        ).fetchall()
        meetings = db.execute(
            "SELECT subject, start_time FROM calendar_cache WHERE start_time LIKE ? ORDER BY start_time LIMIT 10",
            (f"{today}%",)
        ).fetchall()
        db.close()

    todo_text = "\n".join(f"- {r['title']}" + (f" ({r['remind_at'][:16]})" if r['remind_at'] else "") for r in todos) or "无待办"
    meeting_text = "\n".join(f"- {r['subject']} @ {r['start_time'][11:16]}" for r in meetings) or "无会议"

    prompt = (
        f"今天是 {today}。\n\n"
        f"待办事项：\n{todo_text}\n\n"
        f"今日会议：\n{meeting_text}\n\n"
        "请用友好简洁的语气，用中文生成一个早安日报（3-5句话），包括：今日重点、会议提醒、加油鼓励。"
    )
    try:
        briefing = call_claude([{"role": "user", "content": prompt}], max_tokens=300)
        return {"briefing": briefing}
    except Exception:
        return {"briefing": f"早安！今天有 {len(todos)} 个待办，{len(meetings)} 个会议，加油！"}
