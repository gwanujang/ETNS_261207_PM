"""할 일 서랍(헤더 [할 일 N]): 긴급 건과 이어서 할 일을 한곳에 모은다. 판정 없이 DB 상태만 읽는다."""
import re

from app.db import rows
from app.services import notify
from app.services.ruleset import versions

URGENT_KINDS = ("auto_applied", "reinspect_diff", "regression_failed")


def _still_blocked(conn, n):
    m = re.match(r"/proposals/(\d+)", n["link"] or "")
    if not m:
        return False
    p = conn.execute("SELECT status FROM rule_change_proposals WHERE id=?", (int(m.group(1)),)).fetchone()
    return bool(p) and p["status"] == "blocked"


def build(conn, user):
    """→ {"urgent": [...], "next": [...], "count": n}. 항목: {title, sub, link, nid?}"""
    if not user:
        return {"urgent": [], "next": [], "count": 0}
    admin = user["role"] == "admin"
    urgent, nxt = [], []
    if admin:
        for v in versions.open_blocked(conn):
            if True:
                urgent.append({"title": f"기준 반영 차단: {v['label']}", "sub": "회귀 테스트 실패로 반영되지 않았습니다",
                               "link": f"/rulesets/{v['tax_year']}"})
        failed = conn.execute("SELECT COUNT(*) FROM esrm_outbox WHERE status='failed'").fetchone()[0]
        if failed:
            urgent.append({"title": f"ESRM 전송 실패 {failed}건", "sub": "내 문서에서 재전송", "link": "/documents"})
    for n in notify.list_for(conn, user, unread_only=True, limit=50):
        if n["kind"] == "regression_failed" and not _still_blocked(conn, n):
            continue                                          # 변경안이 반영·반려로 끝났으면 더 볼 필요 없음
        if n["kind"] in URGENT_KINDS:
            urgent.append({"title": n["title"], "sub": (n["body"] or "")[:80], "link": n["link"] or "/notifications",
                           "nid": n["id"]})
    from app.services import access, admin_home
    if admin and access.approval_required(conn):          # 내부 결재 사용 중: 결재 대기
        for items in admin_home.decisions(conn).values():
            for it in items:
                nxt.append({"title": it["title"], "sub": it.get("sub") or "", "link": it["link"]})
    if access.can_decide(conn, user):                     # 기준 확인 필요(법률안·귀속연도 미확인·추정 값)
        for p in rows(conn, "SELECT p.id, p.status, a.title FROM rule_change_proposals p "
                            "LEFT JOIN amendment_items a ON a.id=p.item_id WHERE p.status IN ('draft','blocked') ORDER BY p.id DESC"):
            nxt.append({"title": f"변경안 #{p['id']} {'승인 대기' if p['status'] == 'draft' else '차단됨'}",
                        "sub": p["title"] or "", "link": f"/proposals/{p['id']}"})
        for a in rows(conn, "SELECT id, title, hold_reason FROM amendment_items WHERE hold_reason IS NOT NULL "
                            "AND hold_reason<>'' AND stage<>'closed' ORDER BY updated_at DESC"):
            nxt.append({"title": f"개정 확인 필요: {a['title']}", "sub": a["hold_reason"][:80], "link": f"/amendments/{a['id']}"})
    # 기한 지난 요청·회신 반영·관리자 검토는 아래 문서별 순위 목록(첫 화면과 같음)에 이유로 나온다
    from app.services import resume       # 첫 화면 '이어서 검수'와 같은 계산·링크
    top, _total = resume.urgent(conn, user, limit=5)
    for d in top:
        p, t = d["p"], d["top"]
        prog = f"{p['pct']}% 진행" if p.get("pct") is not None else p["label"]
        nxt.append({"title": f"{d['rank']}. {t['label']}: {d.get('client_name') or d['client_code']} {(d.get('request_type') or '').replace('연말정산 ', '')}".rstrip(),
                    "sub": f"{t['detail']} · {prog} · 문서 #{d['id']} · {d['esrm_request_no']}", "link": d["link"]})
    return {"urgent": urgent, "next": nxt, "count": len(urgent) + len(nxt)}
