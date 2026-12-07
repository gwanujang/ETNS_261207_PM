"""감사 로그(append-only). 상세 내용은 마스킹 후 저장."""
from app.db import dumps, now_str
from app.services import privacy


def log(conn, actor, action, target_type=None, target_id=None, detail=None, result="ok", commit=False):
    conn.execute(
        "INSERT INTO audit_logs(ts, actor, action, target_type, target_id, detail, result) VALUES (?,?,?,?,?,?,?)",
        (now_str(), actor or "system", action, target_type, None if target_id is None else str(target_id),
         dumps(privacy.mask_obj(detail or {})), result))
    if commit:
        conn.commit()
