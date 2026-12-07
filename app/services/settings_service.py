"""설정(key-value, 값은 JSON)."""
import copy
from datetime import date, datetime

from app.db import dumps, loads, now_str
from config.settings import DEFAULT_SETTINGS


def get_all(conn) -> dict:
    s = copy.deepcopy(DEFAULT_SETTINGS)
    for r in conn.execute("SELECT key, value FROM settings"):
        s[r["key"]] = loads(r["value"], s.get(r["key"]))
    return s


def get(conn, key):
    r = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if r is None:
        return copy.deepcopy(DEFAULT_SETTINGS.get(key))
    return loads(r["value"], DEFAULT_SETTINGS.get(key))


def set_value(conn, key, value, actor="system"):
    conn.execute(
        "INSERT INTO settings(key, value, updated_at, updated_by) VALUES (?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, dumps(value), now_str(), actor))


def today(conn) -> date:
    """업무 기준일. 샘플 모드에서 '샘플 시계'가 지정되면 그 날짜를 쓴다(시연용)."""
    if get(conn, "sample_mode"):
        clock = get(conn, "sample_clock")
        if clock:
            try:
                return datetime.strptime(clock, "%Y-%m-%d").date()
            except ValueError:
                pass
    return date.today()
