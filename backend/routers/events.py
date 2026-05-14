import asyncio
import json
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

router = APIRouter()

_clients: list[asyncio.Queue] = []
_loop: asyncio.AbstractEventLoop | None = None


def push_event(data: dict):
    """Push an event to all SSE clients. Thread-safe (safe to call from any thread)."""
    payload = json.dumps(data, ensure_ascii=False)
    if _loop is None:
        return
    for q in list(_clients):
        _loop.call_soon_threadsafe(q.put_nowait, payload)


@router.get("/events")
async def sse_events():
    global _loop
    _loop = asyncio.get_event_loop()
    q: asyncio.Queue = asyncio.Queue()
    _clients.append(q)

    async def generator():
        try:
            while True:
                try:
                    data = await asyncio.wait_for(q.get(), timeout=30)
                    yield f"data: {data}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            _clients.remove(q)

    return StreamingResponse(generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/hook/claude-done")
async def hook_claude_done():
    push_event({"type": "claude-done", "message": "Claude 任务完成"})
    return {"ok": True}


@router.post("/hook/permission")
async def hook_permission(body: dict = {}):
    tool = body.get("tool_name", "工具")
    push_event({"type": "permission", "message": f"Claude 需要确认：{tool}", "tool": tool})
    return {"ok": True}


@router.post("/debug/test-reminder")
async def debug_test_reminder(body: dict = {}):
    msg = body.get("message", "10分钟后：测试提醒")
    title = body.get("title", "测试提醒")
    push_event({"type": "reminder", "message": msg, "title": title})
    return {"ok": True}


@router.post("/debug/test-calendar-alert")
async def debug_test_calendar_alert(body: dict = {}):
    subj = body.get("subject", "测试会议")
    msg = f"10分钟后：{subj}"
    push_event({"type": "calendar-alert", "message": msg, "subject": subj,
                "start_time": "", "join_url": body.get("join_url", "")})
    return {"ok": True}
