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


def log_view(conn, actor, action, target_type, target_id, detail=None, minutes=30):
    """열람 기록: 같은 사람이 같은 대상을 N분 안에 다시 연 것은 한 번으로 친다(새로고침마다 쌓이지 않게)."""
    from datetime import timedelta
    from app.db import now_dt
    since = (now_dt() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    if conn.execute("SELECT 1 FROM audit_logs WHERE action=? AND target_type=? AND target_id=? AND actor=? AND ts>=? LIMIT 1",
                    (action, target_type, str(target_id), actor, since)).fetchone():
        return False
    log(conn, actor, action, target_type, target_id, detail, commit=True)
    return True
