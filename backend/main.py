from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
import asyncio
import os
import sys

# Redirect stdout/stderr to log file so pythonw errors are visible
_log_path = os.path.join(os.path.dirname(__file__), "data", "backend.log")
os.makedirs(os.path.dirname(_log_path), exist_ok=True)
_log_file = open(_log_path, "a", buffering=1, encoding="utf-8")
sys.stdout = _log_file
sys.stderr = _log_file

# Python 3.12 on Windows: IOCP proactor raises WinError 64 on accept().
# Selector event loop is stable and sufficient for a local-only server.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# Add backend dir to path so routers can import database
sys.path.insert(0, os.path.dirname(__file__))

from database import init_db
from scheduler import start_scheduler, stop_scheduler
from routers import todos, memos, calendar_outlook, ai, events


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    start_scheduler()
    # warm_cache blocks on Outlook COM init — run in background so /health is instant
    import threading
    threading.Thread(target=calendar_outlook.warm_cache, daemon=True).start()
    yield
    stop_scheduler()


app = FastAPI(title="Desktop Pet Secretary", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(todos.router, prefix="/todos", tags=["todos"])
app.include_router(memos.router, prefix="/memos", tags=["memos"])
app.include_router(calendar_outlook.router, prefix="/calendar", tags=["calendar"])
app.include_router(ai.router, prefix="/ai", tags=["ai"])
app.include_router(events.router, tags=["events"])


@app.get("/health")
def health():
    return {"status": "ok", "version": "1.0.1-debug"}


@app.get("/status")
def status():
    from database import get_db, _lock
    with _lock:
        db = get_db()
        open_todos = db.execute("SELECT COUNT(*) FROM todos WHERE status='open'").fetchone()[0]
        db.close()
    return {"todos_open": open_todos}


if __name__ == "__main__":
    os.makedirs(os.path.join(os.path.dirname(__file__), "data"), exist_ok=True)
    uvicorn.run(app, host="127.0.0.1", port=7789, log_level="warning")
