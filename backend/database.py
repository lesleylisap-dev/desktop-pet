import sqlite3
import os
import threading

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "pet.db")
_lock = threading.Lock()


def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with _lock:
        conn = get_db()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                detail TEXT,
                remind_at TEXT,
                reminded INTEGER DEFAULT 0,
                priority INTEGER DEFAULT 1,
                status TEXT DEFAULT 'open',
                created_at TEXT DEFAULT (datetime('now','localtime'))
            );
            CREATE TABLE IF NOT EXISTS memos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                summary TEXT,
                tags TEXT,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            );
            CREATE TABLE IF NOT EXISTS calendar_cache (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                outlook_id TEXT,
                subject TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT,
                location TEXT,
                join_url TEXT,
                notified INTEGER DEFAULT 0,
                cached_at TEXT DEFAULT (datetime('now','localtime')),
                UNIQUE(outlook_id, start_time)
            );
            CREATE TABLE IF NOT EXISTS notifications_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                type TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            );
        """)
        conn.commit()
        # Migrate: add meeting_status / response_status if missing
        for col, default in [("meeting_status", -1), ("response_status", -1)]:
            try:
                conn.execute(
                    f"ALTER TABLE calendar_cache ADD COLUMN {col} INTEGER DEFAULT {default}"
                )
                conn.commit()
            except Exception:
                pass  # column already exists
        conn.close()
