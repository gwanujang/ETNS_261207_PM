"""v2.2 P3: 현황 지표, 일괄 수정, 미해결·요청 화면, 할 일 서랍(기한 초과), 내 문서 해결 현황."""
from tests.test_work import _api, _upload


def _state(c, doc_id):
    return _api(c, f"/api/docs/{doc_id}/state")


def test_zero_findings_rate_is_not_applicable(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx")
    pg = _state(operator, doc_id)["progress"]
    assert pg["found"] == 0 and pg["resolve_rate"] is None          # 0건을 100%로 보이지 않음
    assert pg["employees"] > 0 and pg["done_rate"] == 100.0


def test_bulk_fix_only_safe_findings(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    f = next(x for x in st["findings"] if x["auto_ok"])
    r = _api(operator, f"/api/docs/{doc_id}/bulk-fix", {"rule_id": f["rule_id"]})
    assert r["ok"] and r["changes"]
    assert conn.execute("SELECT method FROM change_log WHERE id=?", (r["changes"][0],)).fetchone()[0] == "bulk"
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='FIX_BULK'").fetchone()
    assert conn.execute("SELECT 1 FROM esrm_outbox WHERE event_type='FIX_APPROVED' AND status='sent' "
                        "AND payload LIKE '%bulk%'").fetchone()
    # 공제 요건 룰은 일괄 수정 대상이 아님
    bad = _api(operator, f"/api/docs/{doc_id}/bulk-fix", {"rule_id": "YE-02"})
    assert not bad["ok"] and "없습니다" in bad["error"]


def test_old_issues_page_redirects_and_todo_ranks_reasons(operator, admin, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    emp = next(f for f in st["findings"] if f["issue"]["owner"] == "employee")
    r = _api(operator, f"/api/docs/{doc_id}/requests", {"issue_ids": [emp["issue"]["id"]], "body": "자료 확인 부탁드립니다",
                                                        "due_date": "2020-01-31", "channel": "manual"})
    assert r["ok"]
    pg = r["state"]["progress"]
    assert pg["queues"]["employee_wait"] == 1 and pg["queues"]["overdue"] == 1     # 작업 화면 필터는 그대로
    assert operator.get("/issues?tab=overdue").headers["Location"].endswith("/work")
    assert "미해결·요청" not in operator.get("/work").data.decode()
    from app.services import todo
    u = {"role": "operator", "id": 2, "username": "operator", "display_name": "담당자"}
    t = todo.build(conn, u)
    assert any(x["title"].startswith("1. 회신 기한 지남") and x["link"] == f"/work/{doc_id}?filter=overdue" for x in t["next"])
    rid = r["state"]["requests"][0]["id"]
    _api(operator, f"/api/docs/{doc_id}/requests/{rid}/reply", {"text": "자료 받음"})
    assert any(x["title"].startswith("1. 회신 도착") for x in todo.build(conn, u)["next"])
    calc = next(f for f in st["findings"] if f["issue"]["owner"] == "operator")
    _api(operator, f"/api/docs/{doc_id}/issues/{calc['issue']['id']}/status", {"status": "admin_review", "note": "판단 필요"})
    # 관리자 검토는 관리자 첫 화면의 그 문서 행에 이유로 보인다(더 급한 '회신 도착' 다음)
    assert "관리자 검토 요청" in admin.get("/work").data.decode()


def test_documents_list_shows_resolution(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)
    html = operator.get("/documents").data.decode()
    assert "해결 · 회신 대기" in html and "해결 0/" in html


def test_work_page_has_progress_bar(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    html = operator.get(f"/work/{doc_id}?issue=1").data.decode()
    assert 'id="prog"' in html and "FILTERS" in html
