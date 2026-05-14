import threading
import queue
import re
from datetime import datetime, timedelta
from fastapi import APIRouter

router = APIRouter()

_outlook_queue: queue.Queue = queue.Queue()
_outlook_ready = threading.Event()
outlook_available = False  # set True when COM connects, False on error


def _outlook_worker():
    global outlook_available
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        outlook = None
        _outlook_ready.set()  # unblock warm_cache immediately; Dispatch happens lazily
        while True:
            fn = _outlook_queue.get()
            if fn is None:
                break
            for attempt in range(2):
                try:
                    if outlook is None:
                        outlook = win32com.client.Dispatch("Outlook.Application")
                    fn(outlook)
                    outlook_available = True
                    break
                except Exception as e:
                    outlook = None  # force reconnect next attempt / next task
                    outlook_available = False
                    if attempt == 1:
                        print(f"[outlook] task error: {e}")
    except Exception as e:
        print(f"[outlook] worker init error: {e}")
        _outlook_ready.set()


_worker_thread = threading.Thread(target=_outlook_worker, daemon=True)
_worker_thread.start()


def _run_sync(fn):
    """Run fn(outlook) on the COM thread, return result synchronously."""
    result_box = []
    done = threading.Event()

    def task(outlook):
        try:
            result_box.append(fn(outlook))
        except Exception as e:
            result_box.append({"error": str(e)})
        done.set()

    _outlook_queue.put(task)
    done.wait(timeout=10)
    return result_box[0] if result_box else {"error": "timeout"}


def _extract_teams_url(body: str) -> str:
    m = re.search(r"https://teams\.microsoft\.com/l/meetup-join/[^\s\"<>]+", body or "")
    return m.group(0) if m else ""


def _fetch_upcoming(outlook, hours: int = 48) -> list:
    ns = outlook.GetNamespace("MAPI")
    cal = ns.GetDefaultFolder(9)  # olFolderCalendar = 9
    items = cal.Items
    items.IncludeRecurrences = True
    items.Sort("[Start]")

    now = datetime.now()
    end = now + timedelta(hours=hours)
    fmt = "%m/%d/%Y %H:%M %p"

    restrict = (
        f"[Start] >= '{now.strftime(fmt)}' AND [Start] <= '{end.strftime(fmt)}'"
    )
    try:
        filtered = items.Restrict(restrict)
    except Exception:
        filtered = items

    results = []
    for item in filtered:
        try:
            meeting_status = getattr(item, "MeetingStatus", -1)
            subject = item.Subject or ""
            if meeting_status == 5 or subject.startswith("Canceled:"):
                continue
            # win32com returns local time tagged as +00:00 — strip tz, use value as-is
            start_local = item.Start.replace(tzinfo=None)
            end_local = item.End.replace(tzinfo=None)
            results.append({
                "subject": item.Subject or "",
                "start_time": start_local.strftime("%Y-%m-%d %H:%M"),
                "end_time": end_local.strftime("%Y-%m-%d %H:%M"),
                "location": item.Location or "",
                "join_url": _extract_teams_url(item.Body or ""),
                "outlook_id": item.EntryID,
                "meeting_status": getattr(item, "MeetingStatus", -1),
                "response_status": getattr(item, "ResponseStatus", -1),
            })
            if len(results) >= 20:
                break
        except Exception:
            continue
    return results


def warm_cache():
    """Initial sync on startup — runs async, don't block."""
    _outlook_ready.wait(timeout=5)

    def task(outlook):
        from database import get_db, _lock
        meetings = _fetch_upcoming(outlook, hours=336)  # 14 days
        with _lock:
            db = get_db()
            for m in meetings:
                db.execute(
                    "INSERT OR REPLACE INTO calendar_cache "
                    "(outlook_id, subject, start_time, end_time, location, join_url, "
                    "meeting_status, response_status) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (m["outlook_id"], m["subject"], m["start_time"],
                     m["end_time"], m["location"], m["join_url"],
                     m.get("meeting_status", -1), m.get("response_status", -1))
                )
            db.commit()
            db.close()

    _outlook_queue.put(task)


@router.get("/upcoming")
def get_upcoming(hours: int = 336):
    _outlook_ready.wait(timeout=5)
    result = _run_sync(lambda o: _fetch_upcoming(o, hours))
    if isinstance(result, dict) and "error" in result:
        # Fall back to DB cache
        from database import get_db, _lock
        with _lock:
            db = get_db()
            from datetime import datetime
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            rows = db.execute(
                "SELECT * FROM calendar_cache WHERE start_time >= ? "
                "AND meeting_status != 5 AND subject NOT LIKE 'Canceled:%' "
                "ORDER BY start_time LIMIT 20",
                (now,)
            ).fetchall()
            db.close()
        return [dict(r) for r in rows]
    return result


@router.get("/today")
def get_today():
    today = datetime.now().strftime("%Y-%m-%d")
    _outlook_ready.wait(timeout=5)
    result = _run_sync(lambda o: _fetch_upcoming(o, hours=24))
    if isinstance(result, list):
        return [m for m in result if m["start_time"].startswith(today)]
    return []


@router.get("/next")
def get_next():
    meetings = get_upcoming(hours=336)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for m in sorted(meetings, key=lambda x: x.get("start_time", "")):
        if m.get("start_time", "") >= now:
            # compute minutes until
            try:
                start_dt = datetime.strptime(m["start_time"], "%Y-%m-%d %H:%M")
                minutes = int((start_dt - datetime.now()).total_seconds() / 60)
                m["minutes_until"] = minutes
            except Exception:
                m["minutes_until"] = None
            return m
    return {}


@router.post("/refresh")
def refresh():
    warm_cache()
    return {"ok": True}
