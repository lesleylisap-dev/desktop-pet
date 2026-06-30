import asyncio
import threading
import time
from datetime import datetime

from database import get_db, _lock
from routers.events import push_event

_running = False
_thread = None
_last_calendar_refresh = 0.0
_card_pushed_date = ""

NTFY_TOPIC = "pet-remind-416cb63ae2cb"
NTFY_QUERY_TOPIC = "pet-query-416cb63ae2cd"

_ntfy_last_poll_time = 0.0


def _ntfy_push(title: str, message: str = ""):
    try:
        import urllib.request
        req = urllib.request.Request(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=message.encode("utf-8") if message else title.encode("utf-8"),
            headers={"Title": title.encode("utf-8"), "Content-Type": "text/plain; charset=utf-8"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5)
    except Exception as e:
        print(f"[ntfy] push failed: {e}")


def _poll_ntfy_queries():
    """Poll incoming query topic, call Claude, push reply back."""
    global _ntfy_last_poll_time
    import urllib.request
    import json as _json

    since = int(_ntfy_last_poll_time)
    _ntfy_last_poll_time = time.time()

    try:
        url = f"https://ntfy.sh/{NTFY_QUERY_TOPIC}/json?poll=1&since={since}"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=10) as resp:
            content = resp.read().decode("utf-8").strip()
        if not content:
            return
        for line in content.splitlines():
            if not line.strip():
                continue
            try:
                msg = _json.loads(line)
            except Exception:
                continue
            if msg.get("event") != "message":
                continue
            query = msg.get("message", "").strip()
            if not query:
                continue
            try:
                from claude_client import call_claude
                from routers.ai import _build_context
                import re as _re
                ctx = _build_context()
                today = datetime.now().strftime("%Y-%m-%d")
                system = (
                    f"你是一个贴心的桌面秘书助手。今天是{today}。\n"
                    "判断用户意图：\n"
                    "1. 如果用户明确要创建待办/提醒/任务，只返回 CREATE_TODO: 后跟JSON，"
                    '格式：{"title":"标题","remind_at":"YYYY-MM-DD HH:MM:SS或null"}，不加其他任何内容。\n'
                    "2. 其他情况（提问、查询等）正常用中文回答，简洁。"
                )
                if ctx:
                    system += f"\n\n用户信息：\n{ctx}"
                reply = call_claude([{"role": "user", "content": query}], system=system, max_tokens=500)
                if reply.strip().startswith("CREATE_TODO:"):
                    m = _re.search(r'\{[^}]+\}', reply, _re.DOTALL)
                    if m:
                        parsed = _json.loads(m.group())
                        title = parsed.get("title") or query
                        ra = parsed.get("remind_at")
                        remind_at = None if (not ra or ra == "null") else ra
                        with _lock:
                            db = get_db()
                            db.execute("INSERT INTO todos (title, remind_at) VALUES (?, ?)", (title, remind_at))
                            db.commit()
                            db.close()
                        confirm = f"已创建：{title}"
                        if remind_at:
                            confirm += f"\n⏰ {remind_at[:16]}"
                        _ntfy_push("✅ 待办创建", confirm)
                        push_event({"type": "todo-created", "title": title})
                    else:
                        _ntfy_push("❌ 创建失败", "格式解析失败")
                else:
                    encoded = reply.encode("utf-8")
                    if len(encoded) > 3800:
                        reply = encoded[:3800].decode("utf-8", errors="ignore") + "…（已截断）"
                    _ntfy_push("🤖 AI回复", reply)
            except Exception as e:
                _todo_prefixes = ("待办：", "待办:", "新建：", "新建:", "添加：", "添加:")
                _created = False
                for _p in _todo_prefixes:
                    if query.startswith(_p):
                        _content = query[len(_p):].strip()
                        try:
                            with _lock:
                                db = get_db()
                                db.execute("INSERT INTO todos (title, remind_at) VALUES (?, ?)", (_content, None))
                                db.commit()
                                db.close()
                            _ntfy_push("✅ 待办创建", f"已创建：{_content}（无时间）")
                            push_event({"type": "todo-created", "title": _content})
                            _created = True
                        except Exception:
                            pass
                        break
                if not _created:
                    # Claude unavailable — create todo from raw message as fallback
                    try:
                        with _lock:
                            db = get_db()
                            db.execute("INSERT INTO todos (title, remind_at) VALUES (?, ?)", (query, None))
                            db.commit()
                            db.close()
                        _ntfy_push("✅ 待办创建", f"已创建（AI不可用）：{query}")
                        push_event({"type": "todo-created", "title": query})
                    except Exception:
                        _ntfy_push("❌ 创建失败", f"出错了：{e}")
    except Exception as e:
        print(f"[ntfy-poll] error: {e}")


def _check_reminders():
    from datetime import timedelta
    now_dt = datetime.now()
    # Fire exactly when remind_at is 10 minutes from now (minute-precision match)
    target = (now_dt + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
    with _lock:
        db = get_db()
        due = db.execute(
            "SELECT id, title FROM todos WHERE status='open' AND reminded=0 "
            "AND remind_at IS NOT NULL AND substr(remind_at,1,16) = ?",
            (target,)
        ).fetchall()
        for row in due:
            db.execute("UPDATE todos SET reminded=1 WHERE id=?", (row["id"],))
            msg = f"10分钟后：{row['title']}"
            db.execute(
                "INSERT INTO notifications_log (type, message) VALUES ('reminder', ?)",
                (msg,)
            )
            push_event({"type": "reminder", "message": msg, "title": row["title"], "id": row["id"]})
            _ntfy_push(f"⏰ 待办提醒", msg)
        db.commit()
        db.close()


def _check_calendar_reminders():
    """Push calendar-alert for meetings starting in ~10 min, work hours 08:00-18:00 only."""
    from datetime import timedelta
    now_dt = datetime.now()
    target = (now_dt + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
    with _lock:
        db = get_db()
        due = db.execute(
            "SELECT id, subject, start_time, join_url FROM calendar_cache "
            "WHERE notified=0 AND substr(start_time,1,16)=? "
            "AND substr(start_time,12,5) >= '08:00' AND substr(start_time,12,5) < '18:00' "
            "AND (meeting_status NOT IN (0,5) OR subject LIKE 'Schedule an Expert%') "
            "AND (response_status IS NULL OR response_status != 4)",
            (target,)
        ).fetchall()
        for row in due:
            db.execute("UPDATE calendar_cache SET notified=1 WHERE id=?", (row["id"],))
            msg = f"10分钟后：{row['subject']}"
            db.execute(
                "INSERT INTO notifications_log (type, message) VALUES ('calendar', ?)",
                (msg,)
            )
            push_event({
                "type": "calendar-alert",
                "message": msg,
                "subject": row["subject"],
                "start_time": row["start_time"],
                "join_url": row["join_url"] or "",
            })
            _ntfy_push(f"📅 会议提醒", msg)
        db.commit()
        db.close()


def _refresh_calendar_cache():
    """Refresh Outlook calendar cache every 15 min (or every 2 min if Outlook unavailable)."""
    global _last_calendar_refresh
    from routers.calendar_outlook import outlook_available
    interval = 900 if outlook_available else 120
    if time.time() - _last_calendar_refresh >= interval:
        _last_calendar_refresh = time.time()
        from routers.calendar_outlook import warm_cache
        warm_cache()


def _check_daily_briefing():
    """Trigger morning briefing at 09:00."""
    now_str = datetime.now().strftime("%H:%M")
    if now_str == "09:00":
        push_event({"type": "daily-briefing", "message": "早安！点击查看今日日程"})


def _check_knowledge_card():
    """Push knowledge card once per day at 09:30."""
    global _card_pushed_date
    now_dt = datetime.now()
    now_str = now_dt.strftime("%H:%M")
    today = now_dt.strftime("%Y-%m-%d")
    if now_str == "09:30" and _card_pushed_date != today:
        _card_pushed_date = today
        try:
            from routers.ai import get_knowledge_card
            get_knowledge_card()
        except Exception as e:
            print(f"[scheduler] knowledge card error: {e}")


def _ntfy_daily_briefing():
    """Push today's meetings + open todos via ntfy at 07:50."""
    if datetime.now().strftime("%H:%M") != "07:50":
        return
    today = datetime.now().strftime("%Y-%m-%d")
    lines = []
    with _lock:
        db = get_db()
        meetings = db.execute(
            "SELECT subject, start_time FROM calendar_cache "
            "WHERE substr(start_time,1,10)=? "
            "AND (meeting_status NOT IN (0,5) OR subject LIKE 'Schedule an Expert%') "
            "AND (response_status IS NULL OR response_status != 4) "
            "ORDER BY start_time",
            (today,)
        ).fetchall()
        todos = db.execute(
            "SELECT title FROM todos WHERE status='open' AND substr(remind_at,1,10)=? ORDER BY remind_at",
            (today,)
        ).fetchall()
        db.close()
    if meetings:
        lines.append(f"📅 今日会议（{len(meetings)}个）：")
        for m in meetings:
            lines.append(f"  {m['start_time'][11:16] if m['start_time'] else '??'} {m['subject']}")
    else:
        lines.append("📅 今日无会议")
    open_count = len(todos)
    if todos:
        lines.append(f"✅ 待办（{open_count}项）：")
        for t in todos[:5]:
            lines.append(f"  • {t['title']}")
        if open_count > 5:
            lines.append(f"  ...还有{open_count - 5}项")
    else:
        lines.append("✅ 暂无待办")
    msg = "\n".join(lines)
    encoded = msg.encode("utf-8")
    if len(encoded) > 3800:
        msg = encoded[:3800].decode("utf-8", errors="ignore") + "…"
    _ntfy_push("🌅 早安日报", msg)


def _scheduler_loop():
    global _running
    last_minute = ""
    while _running:
        now_minute = datetime.now().strftime("%H:%M")
        if now_minute != last_minute:
            last_minute = now_minute
            try:
                _check_reminders()
            except Exception as e:
                print(f"[scheduler] reminder check error: {e}")
            try:
                _check_calendar_reminders()
            except Exception as e:
                print(f"[scheduler] calendar reminder check error: {e}")
            try:
                _check_daily_briefing()
            except Exception as e:
                print(f"[scheduler] briefing check error: {e}")
            try:
                _check_knowledge_card()
            except Exception as e:
                print(f"[scheduler] knowledge card check error: {e}")
            try:
                _ntfy_daily_briefing()
            except Exception as e:
                print(f"[scheduler] ntfy briefing error: {e}")
        try:
            _poll_ntfy_queries()
        except Exception as e:
            print(f"[scheduler] ntfy poll error: {e}")
        try:
            _refresh_calendar_cache()
        except Exception as e:
            print(f"[scheduler] calendar refresh error: {e}")
        time.sleep(10)


def start_scheduler():
    global _running, _thread, _ntfy_last_poll_time
    _ntfy_last_poll_time = time.time()  # only process messages from now on
    _running = True
    _thread = threading.Thread(target=_scheduler_loop, daemon=True)
    _thread.start()


def stop_scheduler():
    global _running
    _running = False
