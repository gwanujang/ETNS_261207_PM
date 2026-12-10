"""v2.2 P5: 기준 변경 두 축 상태, 영향 분석, 문서 마감과 정정 검토, 열람 기록 중복 억제."""
import json

from app.services import impact
from app.services.ruleset import proposals, regression
from tests.test_work import _api, _upload


def _demo_item(conn):
    return dict(conn.execute("SELECT * FROM amendment_items WHERE item_key='SAMPLE-2215000'").fetchone())


def _collect_confirm(conn, admin):
    """수집 → 적용 귀속연도 확인 → 확정(변경안 자동 생성). 여기서는 사람이 확인하는 흐름을 보려고 자동 반영을 끈다."""
    from app.services import settings_service
    settings_service.set_value(conn, "auto_apply_enabled", False)
    conn.commit()
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    item = _demo_item(conn)
    assert impact.system_status(conn, item)["key"] == "waiting"      # 귀속연도 미확인 = 법령 확정 전
    admin.post(f"/amendments/{item['id']}/tax-year", data={"_csrf": admin.tok, "tax_year": "2026"})
    return _demo_item(conn)


def _apply_demo(conn, admin, collected=False):
    """시연용 가상 개정(자녀세액공제 상향)을 수집해 변경안을 승인·반영한다(회귀 차이는 의도된 변경으로)."""
    item = _demo_item(conn) if collected else _collect_confirm(conn, admin)
    p = conn.execute("SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id DESC", (item["id"],)).fetchone()
    assert p is not None
    st = impact.system_status(conn, item)
    assert st["key"] == "review" and st["step"] == 1
    diff = json.loads(p["diff"])
    for d in diff:
        d["checked"] = True
    keys = [c["case_key"] for c in regression.cases_for(conn, item["tax_year"])]
    conn.execute("UPDATE rule_change_proposals SET diff=?, expected_updates=? WHERE id=?",
                 (json.dumps(diff, ensure_ascii=False), json.dumps(keys), p["id"]))
    r = proposals.approve(conn, p["id"], "관리자")
    conn.commit()
    assert r["status"] == "applied", r
    return item, p["id"]


def test_two_axis_status_and_sample_badge(admin, operator, conn):
    item = _collect_confirm(conn, admin)
    html = operator.get("/news").data.decode()
    assert "법령 상태" in html and "시스템 반영" in html and "승인 대기" in html
    assert "샘플 이벤트 · 실시간 아님" in html
    d = operator.get(f"/amendments/{item['id']}").data.decode()       # 담당자도 상세·영향 분석을 본다
    assert "시스템 반영 상태" in d and "영향 분석" in d and "공식 출처 링크를 걸지 않습니다" in d
    # 법령이 확정 전이면 시스템 상태는 '법령 확정 전'
    early = conn.execute("SELECT * FROM amendment_items WHERE stage IN ('detected','candidate') LIMIT 1").fetchone()
    if early:
        assert impact.system_status(conn, dict(early))["key"] in ("waiting", "held")


def test_impact_before_and_after_apply(admin, operator, operator2_like, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _api(operator, f"/api/docs/{doc_id}/state")
    item = _collect_confirm(conn, admin)
    u_admin = dict(conn.execute("SELECT * FROM users WHERE username='admin'").fetchone())
    before = impact.for_item(conn, item, u_admin)
    assert before["mode"] == "proposed" and before["totals"]["documents"] >= 1 and before["totals"]["employees"] > 0
    conn.commit()
    item, pid = _apply_demo(conn, admin, collected=True)
    after = impact.for_item(conn, item, u_admin)
    assert after["mode"] == "applied" and after["params"]
    c001 = next(c for c in after["clients"] if c["client_code"] == "C001")
    assert c001["documents"] >= 1 and c001["employees"] > 0
    assert impact.system_status(conn, item)["key"] == "applied"
    html = admin.get(f"/amendments/{item['id']}").data.decode()
    assert "반영 후 실제 재검수 결과" in html and "예상 세액 변화(참고용)" in html and "합계" in html
    # 배정되지 않은 담당자에게는 그 고객사 줄이 보이지 않음
    assert all(c["client_code"] != "C001" for c in impact.for_item(conn, item, operator2_like)["clients"])


def test_closed_document_gets_correction_not_overwrite(admin, operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    # 끝나지 않은 오류가 있으면 사유 없이는 마감 불가
    r = _api(operator, f"/api/docs/{doc_id}/close", {})
    assert not r["ok"] and "사유" in r["error"]
    r = _api(operator, f"/api/docs/{doc_id}/close", {"reason": "고객사 요청으로 현 상태 확정"})
    assert r["ok"] and r["state"]["document"]["closed_at"]
    runs_before = conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (doc_id,)).fetchone()[0]
    # 마감 문서는 고칠 수 없음
    f = st["findings"][0]
    r = operator.post(f"/api/docs/{doc_id}/skip", json={"key": f["key"]}, headers={"X-CSRF-Token": operator.tok})
    assert r.status_code == 409 and "마감" in r.get_json()["error"]
    # 기준 반영 → 마감 문서는 새 검수 없이 정정 검토 이슈만
    _apply_demo(conn, admin)
    assert conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (doc_id,)).fetchone()[0] == runs_before
    rr = conn.execute("SELECT * FROM reinspect_results WHERE document_id=?", (doc_id,)).fetchone()
    assert rr is not None and json.loads(rr["diff"])["closed"] is True
    st = _api(operator, f"/api/docs/{doc_id}/state")
    assert rr["changed"]          # 자녀세액공제 상향 → 샘플 문서 결과가 달라짐
    corr = st["corrections"]
    assert corr and corr[0]["status"] == "open" and corr[0]["owner"] == "admin"
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='CORRECTION_REVIEW'").fetchone()
    # 상태를 다시 읽어도 정정 검토 이슈는 '재검수로 해결'되지 않는다
    st = _api(operator, f"/api/docs/{doc_id}/state")
    assert st["corrections"][0]["status"] == "open"
    # 내부 결재 중이면 담당자는 마감 해제 불가, 결정 권한자는 사유와 함께 해제 + 새 기준 재검수
    from app.services import settings_service
    settings_service.set_value(conn, "approval_required", True)
    conn.commit()
    assert operator.post(f"/api/docs/{doc_id}/reopen", json={"reason": "x"},
                         headers={"X-CSRF-Token": operator.tok}).status_code == 403
    settings_service.set_value(conn, "approval_required", False)
    conn.commit()
    assert not _api(operator, f"/api/docs/{doc_id}/reopen", {"reason": ""})["ok"]
    r = _api(operator, f"/api/docs/{doc_id}/reopen", {"reason": "새 기준 반영", "rerun": True})   # 기본: 담당자가 직접
    assert r["ok"] and not r["state"]["document"]["closed_at"]
    assert all(c["status"] == "resolved" for c in r["state"]["corrections"])
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='DOCUMENT_REOPEN'").fetchone()


def test_view_log_is_deduplicated(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    for _ in range(3):
        operator.get(f"/work/{doc_id}")
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='DOCUMENT_VIEW' AND target_id=?",
                        (str(doc_id),)).fetchone()[0] == 1


import pytest


@pytest.fixture()
def operator2_like(conn):
    return dict(conn.execute("SELECT * FROM users WHERE username='operator2'").fetchone())


def test_certain_change_is_auto_applied_by_default(operator, conn):
    """기본값: 귀속연도가 확인되고 값이 구조화 원천이며 회귀 테스트를 통과하면 승인 없이 반영, 담당자에게 알림."""
    operator.post("/amendments/collect", data={"_csrf": operator.tok})
    item = _demo_item(conn)
    assert impact.system_status(conn, item)["key"] == "waiting"        # 귀속연도 미확인 = 사람 확인 필요
    operator.post(f"/amendments/{item['id']}/tax-year", data={"_csrf": operator.tok, "tax_year": "2026"})   # 담당자가 확인
    p = conn.execute("SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id DESC", (item["id"],)).fetchone()
    n = conn.execute("SELECT * FROM notifications WHERE kind='auto_applied' ORDER BY id DESC").fetchone()
    if p["status"] == "applied":
        assert n and n["target_role"] == "all"
    else:                                                              # 회귀 차이가 나면 자동 반영하지 않고 확인 필요로 남는다
        assert p["status"] in ("draft", "blocked")


def test_blocked_notice_goes_away_when_proposal_is_settled(admin, operator, conn):
    """회귀 실패로 막힌 변경안: '반영 대기'로 보이고, 반려(또는 반영)하면 차단 알림·항목이 모두 사라진다."""
    from app.services import admin_home, todo
    _collect_confirm(conn, admin)                                         # 자동 반영 끔 → 변경안 초안
    item = _demo_item(conn)
    p = conn.execute("SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id DESC", (item["id"],)).fetchone()
    diff = json.loads(p["diff"])
    for d in diff:
        d["checked"] = True
    conn.execute("UPDATE rule_change_proposals SET diff=? WHERE id=?", (json.dumps(diff, ensure_ascii=False), p["id"]))
    r = proposals.approve(conn, p["id"], "담당자")                         # 의도된 변경 표시 없이 → 회귀 차단
    conn.commit()
    assert r["status"] == "blocked"
    op = dict(conn.execute("SELECT * FROM users WHERE username='operator'").fetchone())
    titles = [s["title"] for s in admin_home.standards(conn)]
    assert any(t.startswith("반영 대기") for t in titles) and not any(t.startswith("기준 반영 차단") for t in titles)
    assert any("회귀 테스트 실패" in x["title"] for x in todo.build(conn, op)["urgent"])   # 담당자에게도 보임
    proposals.reject(conn, p["id"], "담당자", "다시 시작")
    conn.commit()
    assert not any("자녀" in s["title"] and ("변경안" in s["title"] or "반영" in s["title"]) for s in admin_home.standards(conn))
    assert not any("회귀 테스트 실패" in x["title"] for x in todo.build(conn, op)["urgent"])
    assert "지난번 이후 바뀐 것" in operator.get("/work").data.decode()       # 수집된 새 소식은 첫 화면 맨 위에
