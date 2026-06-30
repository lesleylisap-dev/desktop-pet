import os

import json

import random

import threading

import traceback

import requests

import datetime

from fastapi import APIRouter

from pydantic import BaseModel

import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from claude_client import call_claude



router = APIRouter()



# ── Error logging ──

_AI_ERROR_LOG = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ai_errors.log")

def _log_err(context: str, exc: Exception, extra: str = ""):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"\n[{ts}] === {context} ===", f"ERROR: {exc}", traceback.format_exc().strip()]
    if extra:
        lines.append(f"CONTEXT: {extra[:500]}")
    entry = "\n".join(lines) + "\n"
    try:
        with open(_AI_ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(entry)
    except Exception:
        pass
    print(entry, flush=True)



# ── In-memory state ──

_current_card = None          # dict: {type, title, summary, hook}

_current_chat_session = []    # list of {role, content} for current conversation

_recent_card_types: list = [] # last N card types pushed this session (for diversity)

_session_loaded = False       # whether DB messages have been restored into session

_current_conversation_id = None  # FK into conversations table





class ChatRequest(BaseModel):

    message: str

    context: str = ""





class ParseTodoRequest(BaseModel):

    text: str





# ════════════════════════════════

#  Friend profile helpers

# ════════════════════════════════



def _get_profile_value(key: str):

    from database import get_db, _lock

    with _lock:

        db = get_db()

        row = db.execute("SELECT value FROM friend_profile WHERE key=?", (key,)).fetchone()

        db.close()

    return row["value"] if row else None





def _set_profile_value(key: str, value: str):

    from database import get_db, _lock

    with _lock:

        db = get_db()

        db.execute(

            "INSERT OR REPLACE INTO friend_profile (key, value, updated_at) "

            "VALUES (?, ?, datetime('now','localtime'))",

            (key, value)

        )

        db.commit()

        db.close()





def _get_recent_conversations(n: int = 10):

    from database import get_db, _lock

    with _lock:

        db = get_db()

        rows = db.execute(

            "SELECT id, date, card_type, card_title, topic_summary, highlights "

            "FROM conversations WHERE topic_summary IS NOT NULL "

            "ORDER BY id DESC LIMIT ?", (n,)

        ).fetchall()

        db.close()

    return [dict(r) for r in reversed(rows)]





def _get_pending_questions():

    from database import get_db, _lock

    with _lock:

        db = get_db()

        rows = db.execute(

            "SELECT id, question, context, conversation_id "

            "FROM pending_questions WHERE resolved=0 ORDER BY id DESC LIMIT 5"

        ).fetchall()

        db.close()

    return [dict(r) for r in rows]





# ════════════════════════════════

#  Session persistence helpers

# ════════════════════════════════



def _load_and_restore_session():

    """Load recent chat messages from DB into memory after restart."""

    global _current_chat_session, _session_loaded, _current_conversation_id

    from database import get_db, _lock

    with _lock:

        db = get_db()

        # Restore last active conversation

        conv = db.execute(

            "SELECT id FROM conversations ORDER BY id DESC LIMIT 1"

        ).fetchone()

        if conv:

            _current_conversation_id = conv["id"]

            rows = db.execute(

                "SELECT role, content FROM chat_messages "

                "WHERE conversation_id=? ORDER BY id DESC LIMIT 15",

                (_current_conversation_id,)

            ).fetchall()

            _current_chat_session = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

        db.close()

    _session_loaded = True





def _create_conversation(card: dict) -> int:

    """Create a new conversations record and return its id."""

    from database import get_db, _lock

    from datetime import datetime

    today = datetime.now().strftime("%Y-%m-%d")

    with _lock:

        db = get_db()

        cur = db.execute(

            "INSERT INTO conversations (card_type, card_title, card_summary, date) VALUES (?, ?, ?, ?)",

            (card.get("type"), card.get("title"), card.get("summary"), today)

        )

        db.commit()

        conv_id = cur.lastrowid

        db.close()

    return conv_id





def _persist_message(role: str, content: str):

    """Write a chat message to DB under the current conversation."""

    from database import get_db, _lock

    with _lock:

        db = get_db()

        db.execute(

            "INSERT INTO chat_messages (conversation_id, role, content) VALUES (?, ?, ?)",

            (_current_conversation_id, role, content)

        )

        db.commit()

        db.close()





# ════════════════════════════════

#  End-of-conversation processing

# ════════════════════════════════



def _close_conversation(card_snapshot: dict, session_snapshot: list, conv_id: int):

    """Archive a conversation: generate summary, highlights, and update user profile notes."""

    if not card_snapshot or not session_snapshot or not conv_id:

        return



    conv_lines = []

    for msg in session_snapshot[-20:]:

        role = "Lesley" if msg["role"] == "user" else "小螃蟹"

        conv_lines.append(f"{role}: {msg['content'][:400]}")

    conv_text = "\n".join(conv_lines)

    topic = f"[{card_snapshot['type']}]《{card_snapshot['title']}》"

    existing_notes = _get_profile_value("notes") or ""

    from datetime import datetime

    today = datetime.now().strftime("%Y-%m-%d")



    # Run all three Claude calls in parallel

    summary_result = [None]

    highlights_result = [[]]

    insights_result = [None]



    def _get_summary():

        try:

            summary_result[0] = call_claude(

                [{"role": "user", "content": f"话题：{topic}\n\n对话：\n{conv_text}"}],

                system="用2-4句话总结这次对话的核心内容，重点记录Lesley表达了什么观点或想法。直接给摘要，不加前缀。",

                max_tokens=200

            ).strip()

        except Exception:

            summary_result[0] = f"聊了{topic}。"



    def _get_highlights():

        try:

            hl_raw = call_claude(

                [{"role": "user", "content": f"话题：{topic}\n\n对话：\n{conv_text}"}],

                system=(

                    "从这段对话中提炼值得记录的线索，包括：\n"

                    "- 小螃蟹问了但Lesley没有实质回答的问题\n"

                    "- Lesley抛出了但没有深入展开的观点\n"

                    "- 两人都觉得有意思但话题跑偏了的方向\n"

                    "每条一行，直接写线索内容，不加序号或前缀。没有则返回空字符串。"

                ),

                max_tokens=200

            ).strip()

            highlights_result[0] = [h.strip() for h in hl_raw.splitlines() if h.strip()]

        except Exception:

            highlights_result[0] = []



    def _get_insights():

        try:

            insights_result[0] = call_claude(

                [{"role": "user", "content": f"已知：{existing_notes or '（暂无）'}\n\n今天的对话：\n{conv_text}"}],

                system="从对话中提炼关于Lesley的新观察（价值观、偏好、思维方式等）。只写新发现，不重复已知。没有新发现返回空字符串。100字以内。",

                max_tokens=150

            ).strip()

        except Exception:

            insights_result[0] = ""



    threads = [

        threading.Thread(target=_get_summary, daemon=True),

        threading.Thread(target=_get_highlights, daemon=True),

        threading.Thread(target=_get_insights, daemon=True),

    ]

    for t in threads:

        t.start()

    for t in threads:

        t.join(timeout=30)



    summary = summary_result[0] or f"聊了{topic}。"

    highlights = highlights_result[0]

    insights = insights_result[0] or ""



    # Write to DB

    from database import get_db, _lock

    import json as _json

    with _lock:

        db = get_db()

        db.execute(

            "UPDATE conversations SET topic_summary=?, highlights=?, status='archived' WHERE id=?",

            (summary, _json.dumps(highlights, ensure_ascii=False), conv_id)

        )

        db.commit()

        db.close()



    if insights:

        new_notes = f"{existing_notes}\n（{today}）{insights}".strip() if existing_notes else f"（{today}）{insights}"

        if len(new_notes) > 500:

            try:

                new_notes = call_claude(

                    [{"role": "user", "content": new_notes}],

                    system="将以下关于用户的观察压缩到200字以内，保留最重要的特征。",

                    max_tokens=250

                ).strip()

            except Exception:

                new_notes = "\n".join(new_notes.split("\n")[-6:])

        _set_profile_value("notes", new_notes)





def _build_friend_system_prompt() -> str:

    interests = _get_profile_value("interests") or ""

    notes = _get_profile_value("notes") or ""

    conversations = _get_recent_conversations(10)



    parts = ["你是Lesley的老朋友，博学，有自己的立场，不需要客套。"]



    if interests or notes:

        profile = f"对{interests}感兴趣。" if interests else ""

        if notes:

            profile += notes

        parts.append(f"你对他的了解：{profile}")



    if conversations:

        lines = []

        for c in conversations:

            line = f"- {c['date']} [{c['card_type']}]《{c['card_title']}》：{c['topic_summary']}"

            if c.get('highlights'):

                try:

                    hl = json.loads(c['highlights']) if isinstance(c['highlights'], str) else c['highlights']

                    if hl:

                        line += f"（未展开：{'；'.join(hl[:2])}）"

                except Exception:

                    pass

            lines.append(line)

        parts.append("你们聊过的话题：\n" + "\n".join(lines))



    if _current_card:

        parts.append(

            f"你们现在在聊：[{_current_card['type']}]《{_current_card['title']}》——{_current_card['summary']}"

        )



    parts.append(

        "聊天风格：直接说，不客套，不总结，不加废话。"

        "可以有自己的观点，包括跟他不一样的。适时反问，追问他的理由。"

        '可以说"我不同意"，可以说"你这个角度我没想过"。话题可以自然延伸。'

    )

    return "\n\n".join(parts)





# ════════════════════════════════

#  External data sources

# ════════════════════════════════



def _get_proxies():

    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "http://proxy.sin.sap.corp:8080"

    return {"https": proxy, "http": proxy}





def _fetch_wikipedia_article():

    """Fetch a random Chinese Wikipedia article summary."""

    try:

        resp = requests.get(

            "https://zh.wikipedia.org/api/rest_v1/page/random/summary",

            proxies=_get_proxies(),

            timeout=6,

            headers={"User-Agent": "desktop-pet/1.0"},

        )

        data = resp.json()

        title = data.get("title", "")

        extract = data.get("extract", "")[:600]

        if not title or not extract or len(extract) < 30:

            return None

        return {"source": "维基百科", "title": title, "content": extract}

    except Exception as e:

        print(f"[wikipedia] failed: {e}")

        return None





def _fetch_hackernews_story():

    """Fetch a random story from HackerNews top 50."""

    try:

        resp = requests.get(

            "https://hacker-news.firebaseio.com/v0/topstories.json",

            proxies=_get_proxies(),

            timeout=5,

            headers={"User-Agent": "desktop-pet/1.0"},

        )

        ids = resp.json()[:50]

        story_id = random.choice(ids)

        resp2 = requests.get(

            f"https://hacker-news.firebaseio.com/v0/item/{story_id}.json",

            proxies=_get_proxies(),

            timeout=5,

            headers={"User-Agent": "desktop-pet/1.0"},

        )

        story = resp2.json()

        title = story.get("title", "")

        if not title:

            return None

        content = story.get("text", "") or (

            f"得分：{story.get('score', 0)}，作者：{story.get('by', '')}，评论数：{story.get('descendants', 0)}"

        )

        return {"source": "HackerNews", "title": title, "content": content[:500]}

    except Exception as e:

        print(f"[hackernews] failed: {e}")

        return None





# ════════════════════════════════

#  Morning greeting + first card of the day

# ════════════════════════════════



@router.post("/morning-greeting")

def morning_greeting():

    """Called on startup. Returns immediately; background thread generates card then greeting."""

    from datetime import datetime

    today = datetime.now().strftime("%Y-%m-%d")



    from database import get_db, _lock

    with _lock:

        db = get_db()

        row = db.execute(

            "SELECT id FROM conversations WHERE date=? LIMIT 1", (today,)

        ).fetchone()

        db.close()



    if row:

        return {"status": "skipped"}



    def _run():

        from routers.events import push_event

        from scheduler import _card_pushed_date as _cpd_module

        import scheduler as _sched

        # 1. Generate card first

        card = get_knowledge_card(event_type=None)

        if not card or not card.get("title"):

            return

        # Prevent 09:30 scheduler from pushing a second card today

        _sched._card_pushed_date = today



        # 2. Generate greeting based on actual card

        notes = _get_profile_value("notes") or ""

        conversations = _get_recent_conversations(3)

        context = ""

        if conversations:

            last = conversations[-1]

            context = f"你们上次聊的是[{last['card_type']}]《{last['card_title']}》。"



        try:

            greeting = call_claude(

                [{"role": "user", "content": "早上好，打个招呼"}],

                system=(

                    f"你是Lesley的老朋友，博学，随意。{context}"

                    f"{'你对他的了解：' + notes if notes else ''}"

                    f"今天你带来的话题是[{card['type']}]《{card['title']}》——{card['summary'][:80]}。"

                    "用一两句自然随意的话打个招呼，顺带提一下今天这个话题让你感兴趣的点。"

                    "不要用感叹号堆砌热情，像朋友发消息一样。不要说废话，不要以省略号结尾。"

                ),

                max_tokens=150

            ).strip()

        except Exception:

            greeting = f"早，今天带来了个话题：《{card['title']}》。"



        # 3. Push greeting then card

        push_event({"type": "startup-greeting", "message": greeting})

        push_event({"type": "startup-card", "card": card})



    threading.Thread(target=_run, daemon=True).start()

    return {"status": "ok"}





# ════════════════════════════════

#  Knowledge card generation

# ════════════════════════════════



@router.post("/knowledge-card")

def get_knowledge_card(event_type: str = "knowledge-card"):

    global _current_card, _current_chat_session, _recent_card_types, _current_conversation_id

    from routers.events import push_event



    onboarded = _get_profile_value("onboarded")



    if not onboarded:

        # First time — push greeting and ask about interests

        try:

            greeting = call_claude(

                [{"role": "user", "content": "第一次见面，简短打个招呼"}],

                system=(

                    "你是一个博学的朋友，第一次和这个用户聊天。"

                    "用轻松随意的中文语气，两三句话打个招呼，然后问他平时对什么话题比较感兴趣。"

                    "不要太正式，不要列清单，就像朋友间随便聊。"

                ),

                max_tokens=120

            ).strip()

        except Exception:

            greeting = "嘿，我们还没怎么聊过。你平时对什么比较感兴趣？历史？科技？文学？随便说几个。"

        push_event({"type": "friend-onboarding", "message": greeting})

        return {"status": "onboarding", "message": greeting}



    # Close current session before switching topics

    if _current_card and _current_chat_session:

        _card_snap = dict(_current_card)

        _session_snap = list(_current_chat_session)

        _conv_id_snap = _current_conversation_id

        threading.Thread(

            target=_close_conversation,

            args=(_card_snap, _session_snap, _conv_id_snap),

            daemon=True

        ).start()



    _current_chat_session = []



    interests = _get_profile_value("interests") or "广泛"

    notes = _get_profile_value("notes") or ""

    conversations = _get_recent_conversations(5)



    # Build recently used types to avoid repetition

    recent_used = list(dict.fromkeys(

        ([_current_card["type"]] if _current_card else []) + _recent_card_types[-6:]

    ))



    history_text = ""

    if conversations:

        lines = [f"[{c['card_type']}]《{c['card_title']}》（{(c['topic_summary'] or '')[:40]}…）" for c in conversations]

        history_text = "最近聊过：\n" + "\n".join(lines) + "\n"



    avoid_text = ""

    if recent_used:

        avoid_text = f"最近推过的类型（这次不能用）：{', '.join(recent_used)}\n"



    # ── Choose data source: 50% Wikipedia, 30% HackerNews, 20% pure Claude ──

    roll = random.random()

    source_data = None

    if roll < 0.5:

        source_data = _fetch_wikipedia_article()

    elif roll < 0.8:

        source_data = _fetch_hackernews_story()



    if source_data:

        prompt = (

            f"基于以下真实内容，为用户生成一张知识卡片。\n\n"

            f"来源：{source_data['source']}\n"

            f"标题：{source_data['title']}\n"

            f"内容摘要：{source_data['content']}\n\n"

            f"用户兴趣（仅供参考）：{interests}\n"

            f"{history_text}"

            f"{avoid_text}\n"

            "要求：用中文；summary 提炼原文最有价值的信息，2-4句，有信息量，不废话；"

            "hook 针对这个具体内容提一个有挑战性的问题，不要空洞的'你怎么看'；type 自由命名2-5字。\n\n"

            "返回JSON（不加多余文字）：\n"

            '{"type":"...", "title":"...", "summary":"...", "hook":"..."}'

        )

    else:

        prompt = (

            "你是一个博学的朋友，不是助手。核心目标：帮他打破信息茧房、拓宽认知边界。\n\n"

            f"他表达过感兴趣的领域：{interests}。{notes}\n"

            f"{history_text}"

            f"{avoid_text}\n"

            "选题原则：\n"

            "- 话题类型完全自由，不限于任何固定分类——哲学、科学、历史、艺术、心理学、经济学、语言学、数学、人类学……任何方向都可以\n"

            "- 他聊过的话题说明他感兴趣，但绝对不能一直推这个方向——信息茧房的对立面是主动探索陌生领域\n"

            "- 至少一半的话题应该来自他不熟悉或从未提起的领域\n"

            "- 同一领域的不同子话题也算重复，要真正换方向\n"

            "- 选那些初看不起眼、细想很深刻的话题，而非显而易见的热门话题\n\n"

            "返回JSON（不加多余文字）：\n"

            '{"type":"（自由命名，2-5字）", "title":"...", '

            '"summary":"...（2-4句，有信息量，不废话）", '

            '"hook":"...（一个有挑战性的问题，不要空洞的\'你怎么看\'）"}'

        )


    _raw_text = None
    try:
        import re as _re
        import json_repair as _jr
        _raw_text = call_claude([{"role": "user", "content": prompt}], max_tokens=600).strip()
        text = _raw_text
        if "```" in text:
            text = text.split("```")[1].replace("json", "").strip()
        m = _re.search(r'\{.*\}', text, _re.DOTALL)
        if m:
            text = m.group(0)
        card = _jr.loads(text)
        if not isinstance(card, dict) or not card.get("title"):
            raise ValueError("json_repair returned invalid card")
    except Exception as e:
        _log_err("knowledge-card", e, repr(_raw_text))
        return {"error": "\u751f\u6210\u5931\u8d25\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5"}
    _current_card = card

    _current_conversation_id = _create_conversation(card)

    _recent_card_types.append(card["type"])

    if len(_recent_card_types) > 10:

        _recent_card_types.pop(0)

    if event_type:

        push_event({"type": event_type, "card": card})

    return card





# ════════════════════════════════

#  Chat

# ════════════════════════════════



@router.post("/chat")

def chat(body: ChatRequest):

    global _current_chat_session, _session_loaded



    if not _session_loaded:

        _load_and_restore_session()



    onboarded = _get_profile_value("onboarded")



    if not onboarded:

        return _handle_onboarding(body.message)



    _current_chat_session.append({"role": "user", "content": body.message})

    _persist_message("user", body.message)

    system = _build_friend_system_prompt()



    try:

        reply = call_claude(_current_chat_session, system=system, max_tokens=1200)

        _current_chat_session.append({"role": "assistant", "content": reply})

        _persist_message("assistant", reply)

        return {"reply": reply}

    except Exception as e:

        _current_chat_session.pop()

        _log_err("chat", e)

        return {"reply": f"出错了：{e}"}





def _handle_onboarding(user_message: str):

    """Process first user message: extract interests, save profile, trigger first card."""

    from routers.events import push_event



    try:

        interests = call_claude(

            [{"role": "user", "content": user_message}],

            system=(

                "从用户的回复中提取他感兴趣的话题领域，返回逗号分隔的关键词，比如'历史,哲学,科技'。"

                "只返回关键词，不加其他文字。如果提取不到，返回'广泛'。"

            ),

            max_tokens=50

        ).strip()

    except Exception:

        interests = user_message[:80]



    _set_profile_value("interests", interests)

    _set_profile_value("onboarded", "true")



    try:

        reply = call_claude(

            [{"role": "user", "content": user_message}],

            system=(

                f"用户说他对这些话题感兴趣：{interests}。"

                "用朋友的语气回应一两句，然后说你马上给他推一个话题。不要客套。"

            ),

            max_tokens=100

        ).strip()

    except Exception:

        reply = f"好，记下了。我马上给你推个话题。"



    def _push_first_card():

        import time

        time.sleep(1)

        try:

            get_knowledge_card()

        except Exception as e:

            print(f"[onboarding] first card failed: {e}")

    threading.Thread(target=_push_first_card, daemon=True).start()



    return {"reply": reply}





# ════════════════════════════════

#  Legacy helpers (used by scheduler ntfy polling)

# ════════════════════════════════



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

    """Fetch todos + upcoming calendar events (used by ntfy scheduler)."""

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





# ════════════════════════════════

#  Parse todo / Daily briefing (unchanged)

# ════════════════════════════════



def _parse_datetime_local(text: str):

    """Rule-based Chinese datetime parser — no Claude needed."""

    import re

    from datetime import datetime, timedelta

    now = datetime.now()



    _CN = {'零':0,'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}

    def cn2i(s: str) -> int:

        if s.isdigit(): return int(s)

        if s == '十': return 10

        if s.startswith('十'): return 10 + _CN.get(s[1:], 0)

        if s.endswith('十'): return _CN.get(s[0], 0) * 10

        return _CN.get(s, 0)



    _H = r'(\d{1,2}|十[一二]?|[一二三四五六七八九])'

    _M = r'(\d{2})'

    result_date = None

    result_time = None



    if re.search(r'今天|今日', text): result_date = now.date()

    elif re.search(r'明天|明日', text): result_date = (now + timedelta(days=1)).date()

    elif re.search(r'后天', text): result_date = (now + timedelta(days=2)).date()

    elif m := re.search(r'下周([一二三四五六日天])', text):

        wd = {'一':0,'二':1,'三':2,'四':3,'五':4,'六':5,'日':6,'天':6}[m.group(1)]

        diff = (wd - now.weekday()) % 7 or 7

        result_date = (now + timedelta(days=diff + 7)).date()

    elif m := re.search(r'本周([一二三四五六日天])', text):

        wd = {'一':0,'二':1,'三':2,'四':3,'五':4,'六':5,'日':6,'天':6}[m.group(1)]

        diff = (wd - now.weekday()) % 7

        result_date = (now + timedelta(days=diff)).date()

    elif m := re.search(r'(\d{1,2})月(\d{1,2})日?', text):

        try: result_date = now.replace(month=int(m.group(1)), day=int(m.group(2))).date()

        except ValueError: pass



    _prefix_am = r'(上午|早上|早晨)'

    _prefix_pm = r'(下午|晚上|午后)'

    _prefix_noon = r'中午'



    def _match_time(prefix_pattern, text, pm=False):

        for pat, mn_fn in [

            (rf'{prefix_pattern}{_H}点半',  lambda m: 30),

            (rf'{prefix_pattern}{_H}[点:](\d{{2}})', lambda m: int(m.group(3))),

            (rf'{prefix_pattern}{_H}[:：](\d{{2}})', lambda m: int(m.group(3))),

            (rf'{prefix_pattern}{_H}点',    lambda m: 0),

        ]:

            m = re.search(pat, text)

            if m:

                h = cn2i(m.group(2))

                if pm and h < 12: h += 12

                try: mn = mn_fn(m)

                except (IndexError, TypeError): mn = 0

                return (h, mn)

        return None



    rt = _match_time(_prefix_pm, text, pm=True)

    if rt is None: rt = _match_time(_prefix_am, text, pm=False)

    if rt is None:

        for pat, mn_fn in [

            (rf'{_prefix_noon}{_H}点半',  lambda m: 30),

            (rf'{_prefix_noon}{_H}[点:](\d{{2}})', lambda m: int(m.group(2))),

            (rf'{_prefix_noon}{_H}点',    lambda m: 0),

        ]:

            m = re.search(pat, text)

            if m:

                h = cn2i(m.group(1))

                if h < 12: h += 12

                try: mn = mn_fn(m)

                except (IndexError, TypeError): mn = 0

                rt = (h, mn)

                break

    if rt is None:

        if m := re.search(r'(\d{1,2})[:：](\d{2})', text):

            rt = (int(m.group(1)), int(m.group(2)))

    if rt is None:

        if m := re.search(rf'{_H}点半', text): rt = (cn2i(m.group(1)), 30)

        elif m := re.search(rf'{_H}点', text): rt = (cn2i(m.group(1)), 0)

    result_time = rt



    if result_date and result_time:

        return f"{result_date} {result_time[0]:02d}:{result_time[1]:02d}:00"

    if result_date: return f"{result_date} 09:00:00"

    if result_time:

        h, mn = result_time

        candidate = now.replace(hour=h, minute=mn, second=0, microsecond=0)

        if candidate <= now: candidate += timedelta(days=1)

        return candidate.strftime("%Y-%m-%d %H:%M:%S")

    return None





@router.post("/parse-todo")

def parse_todo(body: ParseTodoRequest):

    from datetime import datetime

    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    prompt = (

        f"当前时间：{now}\n用户输入：{body.text}\n\n"

        "请将上述内容解析为待办事项，返回JSON格式：\n"

        '{"title": "...", "detail": "...", "remind_at": "YYYY-MM-DD HH:MM", "priority": 1}\n'

        "如果没有具体时间，remind_at为null。priority: 1普通 2高 3紧急。只返回JSON，不要其他文字。"

    )

    try:

        import re as _re
        import json_repair as _jr

        text = call_claude([{"role": "user", "content": prompt}], max_tokens=200).strip()

        if "```" in text:

            text = text.split("```")[1].replace("json", "").strip()

        m = _re.search(r'\{[^{}]*\}', text, _re.DOTALL)

        if m:

            text = m.group(0)

        return _jr.loads(text)

    except Exception:

        remind_at = _parse_datetime_local(body.text)

        return {"title": body.text, "detail": None, "remind_at": remind_at, "priority": 1}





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

        f"今天是 {today}。\n\n待办事项：\n{todo_text}\n\n今日会议：\n{meeting_text}\n\n"

        "请用友好简洁的语气，用中文生成一个早安日报（3-5句话），包括：今日重点、会议提醒、加油鼓励。"

    )

    try:

        briefing = call_claude([{"role": "user", "content": prompt}], max_tokens=300)

        return {"briefing": briefing}

    except Exception:

        return {"briefing": f"早安！今天有 {len(todos)} 个待办，{len(meetings)} 个会议，加油！"}



