"""첫 화면 위·아래 칸: 기준 확인 필요(결정 권한자), 결재 대기(내부 결재 중 운영 권한자), 팀 현황(운영 권한자)."""
from app.db import one, rows
from app.services import issues, resume
from app.services.ruleset import versions


def _client_names(conn):
    return {r["client_code"]: r["client_name"] for r in rows(conn, "SELECT DISTINCT client_code, client_name FROM esrm_mock_requests")}


def decisions(conn):
    """→ {"admin_review": [...], "unlock": [...], "correction": [...]} 항목: {title, sub, link, when}"""
    names = _client_names(conn)
    name = lambda d: f"{names.get(d['client_code'], d['client_code'])} {d['tax_year']}"
    out = {"admin_review": [], "unlock": [], "correction": []}
    for r in rows(conn, "SELECT d.id, d.client_code, d.tax_year, COUNT(*) n, MIN(i.last_seen_at) first_at FROM issues i "
                        "JOIN documents d ON d.id=i.document_id WHERE d.deleted_at IS NULL AND i.status='admin_review' "
                        "AND i.rule_id<>? GROUP BY d.id, d.client_code, d.tax_year ORDER BY first_at", (issues.CORRECTION_RULE,)):
        ev = one(conn, "SELECT e.actor, e.detail FROM issue_events e JOIN issues i ON i.id=e.issue_id WHERE i.document_id=? "
                       "AND e.to_status='admin_review' ORDER BY e.id DESC LIMIT 1", (r["id"],))
        who = ev["actor"] if ev else ""
        out["admin_review"].append({"title": f"{name(r)} · 예외 승인 요청 {r['n']}건", "sub": f"요청: {who}" if who else "",
                                    "link": f"/work/{r['id']}?filter=admin", "n": r["n"]})
    for d in rows(conn, "SELECT * FROM documents WHERE deleted_at IS NULL AND closed_at IS NOT NULL AND unlock_requested_at IS NOT NULL "
                        "ORDER BY unlock_requested_at"):
        out["unlock"].append({"title": f"{name(d)} · 마감 해제 요청", "sub": f"{d['unlock_requested_by']} · {d['unlock_reason']}",
                              "link": f"/work/{d['id']}", "when": d["unlock_requested_at"][:16], "n": 1})
    for r in rows(conn, "SELECT d.id, d.client_code, d.tax_year, COUNT(*) n FROM issues i JOIN documents d ON d.id=i.document_id "
                        "WHERE d.deleted_at IS NULL AND i.rule_id=? AND i.status IN ('open','in_review','admin_review') "
                        "GROUP BY d.id, d.client_code, d.tax_year ORDER BY d.id", (issues.CORRECTION_RULE,)):
        out["correction"].append({"title": f"{name(r)} · 정정 검토 {r['n']}건", "sub": "마감 후 세법 기준이 바뀌어 결과가 달라짐",
                                  "link": f"/work/{r['id']}?filter=review", "n": r["n"]})
    return out


def standards(conn):
    """승인 대기 변경안·확인이 필요한 개정·반영 차단 기준."""
    out = []
    for p in rows(conn, "SELECT p.id, p.status, a.title FROM rule_change_proposals p LEFT JOIN amendment_items a ON a.id=p.item_id "
                        "WHERE p.status IN ('draft','blocked') ORDER BY p.id DESC"):
        if p["status"] == "blocked":
            out.append({"title": f"반영 대기: {p['title'] or '변경안 #' + str(p['id'])}",
                        "sub": "회귀 테스트에서 결과가 바뀐 케이스가 있습니다. 이번 개정 때문인지 확인하고 승인하세요.",
                        "link": f"/proposals/{p['id']}"})
        else:
            out.append({"title": f"변경안 확인: {p['title'] or '변경안 #' + str(p['id'])}", "sub": "제안 값을 확인하고 승인하세요.",
                        "link": f"/proposals/{p['id']}"})
    for a in rows(conn, "SELECT id, title, hold_reason FROM amendment_items WHERE hold_reason IS NOT NULL AND hold_reason<>'' "
                        "AND stage<>'closed' ORDER BY updated_at DESC"):
        out.append({"title": f"개정 확인 필요: {a['title']}", "sub": a["hold_reason"][:80], "link": f"/amendments/{a['id']}"})
    for v in versions.open_blocked(conn):
        out.append({"title": f"기준 반영 차단: {v['label']}", "sub": "회귀 테스트 실패로 반영되지 않았습니다",
                    "link": f"/rulesets/{v['tax_year']}"})
    return out


def _summary(items):
    pcts = [d["p"]["pct"] for d in items if d["p"].get("pct") is not None]
    keys = lambda k: sum(1 for d in items if any(r["key"] == k for r in d["reasons"]))
    return {"docs": len(items), "pct": round(sum(pcts) / len(pcts)) if pcts else None, "overdue": keys("overdue"),
            "replied": keys("replied"), "before": keys("before"),
            "todo": sum(d["p"].get("todo") or 0 for d in items), "top": items[0] if items else None}


def team(conn):
    """담당자별: 배정 고객사 수, 급한 일이 있는 문서 수, 평균 진행률, 기한 지남·회신 도착·검수 전 문서 수."""
    out = []
    assigned = set()
    for u in rows(conn, "SELECT * FROM users WHERE role='operator' AND disabled_at IS NULL ORDER BY id"):
        clients = [r["client_code"] for r in rows(conn, "SELECT client_code FROM user_clients WHERE user_id=? ORDER BY client_code",
                                                   (u["id"],))]
        assigned |= set(clients)
        items, _n = resume.urgent(conn, u, limit=10000)
        out.append({"user": u, "clients": clients, **_summary(items)})
    names = _client_names(conn)
    loose = [r["client_code"] for r in rows(conn, "SELECT DISTINCT client_code FROM documents WHERE deleted_at IS NULL")
             if r["client_code"] not in assigned]
    return out, [{"code": c, "name": names.get(c, c)} for c in loose]


def build(conn, user):
    from app.services import access
    admin = access.is_admin(user)
    dec = decisions(conn) if admin and access.approval_required(conn) else None
    members, unassigned = team(conn) if admin else (None, [])
    return {"decisions": dec, "decision_total": sum(len(v) for v in dec.values()) if dec else 0,
            "standards": standards(conn) if access.can_decide(conn, user) else [],
            "team": members, "unassigned": unassigned}
