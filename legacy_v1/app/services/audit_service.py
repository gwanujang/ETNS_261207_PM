"""감사 로그 기록(append-only)."""
from app.db import dumps, now_str
from app.services.privacy import mask_obj


def log(conn, actor, action, target_type=None, target_id=None, detail=None, result="ok", commit=True):
    conn.execute(
        "INSERT INTO audit_logs(ts, actor, action, target_type, target_id, detail, result) VALUES (?,?,?,?,?,?,?)",
        (now_str(), actor or "system", action, target_type,
         None if target_id is None else str(target_id),
         dumps(mask_obj(detail)) if detail is not None else None, result),
    )
    if commit:
        conn.commit()
