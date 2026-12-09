"""할 일 서랍(헤더 [할 일 N]): 긴급 건과 이어서 할 일을 한곳에 모은다. 판정 없이 DB 상태만 읽는다."""
from app.db import rows
from app.services import notify
from app.services.ruleset import versions

URGENT_KINDS = ("auto_applied", "reinspect_diff", "regression_failed")


def build(conn, user):
    """→ {"urgent": [...], "next": [...], "count": n}. 항목: {title, sub, link, nid?}"""
    if not user:
        return {"urgent": [], "next": [], "count": 0}
    admin = user["role"] == "admin"
    urgent, nxt = [], []
    if admin:
        replaced = versions.replaced_blocked_ids(conn)
        for v in rows(conn, "SELECT * FROM rule_set_versions WHERE status='blocked' ORDER BY id DESC"):
            if v["id"] not in replaced:
                urgent.append({"title": f"기준 반영 차단: {v['label']}", "sub": "회귀 테스트 실패로 반영되지 않았습니다",
                               "link": f"/rulesets/{v['tax_year']}"})
        failed = conn.execute("SELECT COUNT(*) FROM esrm_outbox WHERE status='failed'").fetchone()[0]
        if failed:
            urgent.append({"title": f"ESRM 전송 실패 {failed}건", "sub": "내 문서에서 재전송", "link": "/documents"})
    for n in notify.list_for(conn, user, unread_only=True, limit=50):
        if n["kind"] in URGENT_KINDS:
            urgent.append({"title": n["title"], "sub": (n["body"] or "")[:80], "link": n["link"] or "/notifications",
                           "nid": n["id"]})
    if admin:
        for p in rows(conn, "SELECT p.id, p.status, a.title FROM rule_change_proposals p "
                            "LEFT JOIN amendment_items a ON a.id=p.item_id WHERE p.status IN ('draft','blocked') ORDER BY p.id DESC"):
            nxt.append({"title": f"변경안 #{p['id']} {'승인 대기' if p['status'] == 'draft' else '차단됨'}",
                        "sub": p["title"] or "", "link": f"/proposals/{p['id']}"})
        for a in rows(conn, "SELECT id, title, hold_reason FROM amendment_items WHERE hold_reason IS NOT NULL "
                            "AND hold_reason<>'' AND stage<>'closed' ORDER BY updated_at DESC"):
            nxt.append({"title": f"개정 확인 필요: {a['title']}", "sub": a["hold_reason"][:80], "link": f"/amendments/{a['id']}"})
    from app.services import access, settings_service
    today = settings_service.today(conn).isoformat()
    scope, sargs = access.scope_sql(conn, user)
    late = conn.execute("SELECT COUNT(*) FROM requests r JOIN documents d ON d.id=r.document_id WHERE d.deleted_at IS NULL "
                        "AND r.status='sent' AND r.due_date IS NOT NULL AND r.due_date < ?" + scope, (today, *sargs)).fetchone()[0]
    if late:
        urgent.append({"title": f"회신 기한 지난 요청 {late}건", "sub": "다시 연락하거나 요청을 정리하세요",
                       "link": "/issues?tab=overdue"})
    replied = conn.execute("SELECT COUNT(*) FROM issues i JOIN documents d ON d.id=i.document_id WHERE d.deleted_at IS NULL "
                           "AND i.status='replied'" + scope, sargs).fetchone()[0]
    if replied:
        nxt.append({"title": f"회신 반영 필요 {replied}건", "sub": "회신 내용대로 값을 고치면 재검수로 해결이 확인됩니다",
                    "link": "/issues?tab=replied"})
    if admin:
        n = conn.execute("SELECT COUNT(*) FROM issues i JOIN documents d ON d.id=i.document_id WHERE d.deleted_at IS NULL "
                         "AND i.status='admin_review'" + scope, sargs).fetchone()[0]
        if n:
            nxt.append({"title": f"관리자 검토 요청 {n}건", "sub": "예외 승인 또는 반려를 결정하세요", "link": "/issues?tab=admin"})
    for d in rows(conn, "SELECT d.id, d.original_name, d.esrm_request_no, s.open_count, s.stage1, s.stage2 FROM documents d "
                        "LEFT JOIN work_summary s ON s.document_id=d.id WHERE d.deleted_at IS NULL "
                        "AND (s.open_count>0 OR s.document_id IS NULL)" + scope +
                        " ORDER BY COALESCE(s.updated_at, d.uploaded_at) DESC LIMIT 5", sargs):
        sub = (f"남은 {d['open_count']}건(①{d['stage1']} / ②{d['stage2']})" if d["open_count"] is not None
               else "아직 열어 보지 않음")
        nxt.append({"title": f"이어서 검토: {d['original_name']}", "sub": f"{sub} · {d['esrm_request_no']}",
                    "link": f"/work/{d['id']}"})
    return {"urgent": urgent, "next": nxt, "count": len(urgent) + len(nxt)}
