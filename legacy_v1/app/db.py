"""SQLite 연결과 공통 유틸."""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import current_app, g, has_app_context

from config.settings import DB_PATH, DEFAULT_SETTINGS, SCHEMA_PATH


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), detect_types=0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_schema(conn: sqlite3.Connection):
    conn.executescript(Path(SCHEMA_PATH).read_text(encoding="utf-8"))
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value, updated_at, updated_by) VALUES (?,?,?,?)",
                     (k, v, now_str(), "system"))
    conn.commit()


def default_db_path() -> Path:
    if has_app_context():
        return Path(current_app.config["DB_PATH"])
    return DB_PATH


def loads(text, default=None):
    if text in (None, ""):
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
