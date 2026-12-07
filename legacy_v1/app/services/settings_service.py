"""설정(key-value) 조회·저장."""
import json

from app.db import now_str
from app.services import audit_service
from config.settings import DEFAULT_SETTINGS

CHECK_TYPES = ["CALC", "RULE", "INPUT", "ANOMALY"]


def get_all(conn) -> dict:
    data = dict(DEFAULT_SETTINGS)
    for r in conn.execute("SELECT key, value FROM settings"):
        data[r["key"]] = r["value"]
    return data


def get(conn, key):
    return get_all(conn).get(key)


def typed(conn) -> dict:
    s = get_all(conn)
    try:
        scope = json.loads(s.get("auto_scope") or "[]")
    except ValueError:
        scope = []
    return {
        "fix_mode": s["fix_mode"],
        "auto_scope": [x for x in scope if x in CHECK_TYPES],
        "amount_threshold": int(float(s["amount_threshold"] or 0)),
        "recent_rule_days": int(float(s["recent_rule_days"] or 0)),
        "briefing_time": s["briefing_time"],
        "rule_apply_mode": s["rule_apply_mode"],
        "sample_mode": s["sample_mode"] == "1",
        "llm_enabled": s["llm_enabled"] == "1",
        "operator_name": s["operator_name"] or "담당자",
        "anomaly_yoy_ratio": float(s["anomaly_yoy_ratio"] or 0.5),
        "anomaly_z": float(s["anomaly_z"] or 3.0),
    }


def save(conn, updates: dict, actor: str):
    before = get_all(conn)
    changed = {}
    for k, v in updates.items():
        if k not in DEFAULT_SETTINGS:
            continue
        v = "" if v is None else str(v)
        if before.get(k) != v:
            changed[k] = {"from": before.get(k), "to": v}
        conn.execute(
            "INSERT INTO settings(key, value, updated_at, updated_by) VALUES (?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (k, v, now_str(), actor),
        )
    conn.commit()
    if changed:
        audit_service.log(conn, actor, "SETTING_CHANGE", "settings", None, changed)
    return changed
