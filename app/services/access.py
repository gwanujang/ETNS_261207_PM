"""고객사별 접근 권한(v2.2 P4).

- 관리자는 모든 고객사를 본다. 담당자는 user_clients에 배정된 고객사만 본다(배정이 없으면 아무것도 보지 못한다).
- 문서 하나를 여는 모든 경로(작업 화면·API·다운로드·검수 리포트)는 doc_for_user 하나를 거친다.
  권한이 없으면 문서가 없는 것처럼 404로 답하고 감사 로그에 ACCESS_DENIED를 남긴다.
- 목록·집계 쿼리는 scope_sql로 같은 조건을 붙인다.
- Supabase RLS가 아니라 앱 코드에서 검사한다: Flask 서버가 DB 소유자 계정으로 접속하기 때문(RLS는 REST API 차단용).
"""
import re

from flask import abort

from app.db import now_str, one, rows
from app.services import audit


def is_admin(user):
    return bool(user) and user["role"] == "admin"


def approval_required(conn):
    from app.services import settings_service
    return bool(settings_service.get(conn, "approval_required"))


def can_decide(conn, user):
    """예외 처리·마감 해제·정정 검토·기준 확인을 직접 할 수 있는가. 내부 결재를 끄면(기본) 담당자 누구나, 켜면 운영 권한자만."""
    return bool(user) and (is_admin(user) or not approval_required(conn))


def allowed_clients(conn, user):
    """→ None(제한 없음, 관리자) 또는 고객사 코드 집합."""
    if is_admin(user):
        return None
    if not user:
        return set()
    return {r["client_code"] for r in rows(conn, "SELECT client_code FROM user_clients WHERE user_id=?", (user["id"],))}


def can_see_client(conn, user, client_code):
    allowed = allowed_clients(conn, user)
    return allowed is None or client_code in allowed


def scope_sql(conn, user, col="d.client_code"):
    """목록 쿼리에 붙일 조건: (' AND ...', params)."""
    allowed = allowed_clients(conn, user)
    if allowed is None:
        return "", []
    if not allowed:
        return " AND 1=0", []
    codes = sorted(allowed)
    return f" AND {col} IN ({','.join('?' * len(codes))})", codes


def _deny(conn, user, target_type, target_id):
    audit.log(conn, (user or {}).get("display_name") or "anonymous", "ACCESS_DENIED", target_type, target_id,
              {"user": (user or {}).get("username")}, result="error", commit=True)
    abort(404)


def doc_for_user(conn, user, doc_id):
    d = one(conn, "SELECT * FROM documents WHERE id=?", (doc_id,))
    if d is None:
        abort(404)
    if not can_see_client(conn, user, d["client_code"]):
        _deny(conn, user, "document", doc_id)
    return d


def check_request(conn, user, request_no):
    """업로드·새 문서: 고른 ESRM 요청의 고객사를 볼 수 있어야 한다."""
    r = one(conn, "SELECT client_code FROM esrm_mock_requests WHERE request_no=?", ((request_no or "").strip(),))
    if r is not None and not can_see_client(conn, user, r["client_code"]):
        _deny(conn, user, "esrm_request", request_no)


def filter_requests(conn, user, reqs):
    allowed = allowed_clients(conn, user)
    return reqs if allowed is None else [r for r in reqs if r["client_code"] in allowed]


_WORK_LINK = re.compile(r"^/work/(\d+)")
_RUN_LINK = re.compile(r"^/inspections/([A-Za-z0-9_-]+)$")


def _link_client(conn, link):
    m = _WORK_LINK.match(link or "")
    if m:
        d = one(conn, "SELECT client_code FROM documents WHERE id=?", (int(m.group(1)),))
        return d["client_code"] if d else ""
    m = _RUN_LINK.match(link or "")
    if m:
        d = one(conn, "SELECT d.client_code FROM inspection_runs r JOIN documents d ON d.id=r.document_id "
                      "WHERE r.run_code=?", (m.group(1),))
        return d["client_code"] if d else ""
    return None   # 문서와 무관한 알림


def filter_notifications(conn, user, items):
    """문서로 연결되는 알림(예: 기준 변경으로 결과가 달라진 문서)은 그 문서를 볼 수 있는 사람에게만."""
    allowed = allowed_clients(conn, user)
    if allowed is None:
        return items
    out = []
    for n in items:
        c = _link_client(conn, n["link"])
        if c is None or c in allowed:
            out.append(n)
    return out


def set_clients(conn, user_id, codes, actor):
    before = {r["client_code"] for r in rows(conn, "SELECT client_code FROM user_clients WHERE user_id=?", (user_id,))}
    after = {c for c in codes if c}
    for c in after - before:
        conn.execute("INSERT INTO user_clients(user_id, client_code, granted_by, granted_at) VALUES (?,?,?,?)",
                     (user_id, c, actor, now_str()))
    for c in before - after:
        conn.execute("DELETE FROM user_clients WHERE user_id=? AND client_code=?", (user_id, c))
    if before != after:
        audit.log(conn, actor, "ACCESS_CHANGE", "user", user_id, {"added": sorted(after - before), "removed": sorted(before - after)})
    return after


def all_clients(conn):
    """알려진 고객사: ESRM 요청 + 문서."""
    from app.services.esrm_service import SYSTEM_REQUEST_NO   # 기준 반영 기록용 내부 요청은 고객사가 아님
    out = {r["client_code"]: r["client_name"] for r in rows(conn, "SELECT DISTINCT client_code, client_name FROM esrm_mock_requests "
                                                                   "WHERE request_no<>?", (SYSTEM_REQUEST_NO,))}
    for r in rows(conn, "SELECT DISTINCT client_code FROM documents"):
        out.setdefault(r["client_code"], r["client_code"])
    return dict(sorted(out.items()))
