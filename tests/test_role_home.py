"""역할 통합: 모두 연말정산 담당자(같은 첫 화면). 운영 권한은 팀 현황·운영 메뉴만 더한다.
내부 결재(기본 끔)를 켜면 예외 처리·마감 해제를 운영 권한자가 결정하고 결재 대기가 첫 화면에 올라온다."""
from app.services import impact, settings_service
from tests.test_demo_scenario import _api, _state
from tests.test_work import _upload


def _html(c, url):
    return c.get(url).get_data(as_text=True)


def _approval(conn, on):
    settings_service.set_value(conn, "approval_required", on)
    conn.commit()


def test_everyone_gets_the_same_work_home(admin, operator, conn, sample_xlsx):
    _upload(operator, conn, sample_xlsx)
    for c in (operator, admin):
        html = _html(c, "/work")
        assert 'id="now-title"' in html and "새 엑셀 올리기" in html and "지금 할 일 · 급한 순서" in html
        assert "결재 대기" not in html                                 # 내부 결재 끔(기본)
    assert "팀 현황" in _html(admin, "/work") and "/work?view=operator" in _html(admin, "/work")
    assert "팀 현황" not in _html(operator, "/work")
    assert "의 급한 순서" not in _html(operator, "/work?view=operator")   # 다른 담당자 목록은 운영 권한만
    assert "의 급한 순서" in _html(admin, "/work?view=operator")


def test_operator_decides_exception_directly_by_default(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    f = next(x for x in _state(operator, doc_id)["findings"] if x.get("issue"))
    url = f"/api/docs/{doc_id}/issues/{f['issue']['id']}/status"
    assert not _api(operator, url, {"status": "accepted"})["ok"]                      # 사유 필수
    r = _api(operator, url, {"status": "accepted", "note": "회사 규정상 예외 확인"})
    assert r["ok"]
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='ISSUE_STATUS' AND target_id=?", (str(f["issue"]["id"]),)).fetchone()
    _approval(conn, True)
    f2 = next(x for x in _state(operator, doc_id)["findings"] if x.get("issue") and x["issue"]["status"] == "open")
    no = _api(operator, f"/api/docs/{doc_id}/issues/{f2['issue']['id']}/status", {"status": "accepted", "note": "x"})
    assert not no["ok"] and "운영 권한자만" in no["error"]


def test_standards_check_strip_for_uncertain_changes(operator, conn):
    operator.post("/amendments/collect", data={"_csrf": operator.tok})   # 귀속연도 미확인 개정 = 사람 확인 필요
    conn.commit()
    html = _html(operator, "/work")
    assert 'class="std-alert"' in html and "/amendments/" in html
    _approval(conn, True)
    assert 'class="std-alert"' not in _html(operator, "/work")        # 내부 결재 중이면 운영 권한자 몫


def test_approval_mode_unlock_request_and_queue(admin, operator, conn, sample_xlsx):
    _approval(conn, True)
    doc_id = _upload(operator, conn, sample_xlsx)
    f = next(x for x in _state(operator, doc_id)["findings"] if x.get("issue"))
    assert _api(operator, f"/api/docs/{doc_id}/issues/{f['issue']['id']}/status", {"status": "admin_review", "note": "판단 필요"})["ok"]
    impact.close_document(conn, dict(conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()), "test", force=True)
    conn.commit()
    assert not _api(operator, f"/api/docs/{doc_id}/unlock-request", {"reason": ""})["ok"]          # 사유 필수
    r = _api(operator, f"/api/docs/{doc_id}/unlock-request", {"reason": "고객사 재검수 요청"})
    assert r["ok"] and r["state"]["document"]["unlock_requested_at"]
    html = _html(admin, "/work")
    assert "결재 대기" in html and "예외 처리 요청" in html and "고객사 재검수 요청" in html
    assert "결재 대기" not in _html(operator, "/work")
    assert _api(admin, f"/api/docs/{doc_id}/reopen", {"reason": "해제"})["ok"]
    assert "고객사 재검수 요청" not in _html(admin, "/work")                                       # 처리되면 빠짐


def test_start_page_layout_upload_then_now_list(operator, conn, sample_xlsx):
    """머리말 → 기준 확인 필요(강조 배너) → 새 엑셀 올리기·새로 입력하기 → 지금 할 일 · 급한 순서(진행 막대). 1번 행 강조."""
    doc_id = _upload(operator, conn, sample_xlsx)
    operator.post("/amendments/collect", data={"_csrf": operator.tok})
    conn.commit()
    _state(operator, doc_id)
    html = _html(operator, "/work")
    i_std, i_up, i_now = html.index('class="std-alert"'), html.index("새 엑셀 올리기"), html.index("지금 할 일 · 급한 순서")
    assert i_std < i_up < i_now
    assert 'class="rs-row lv-' in html and " first" in html.split('class="rs-row lv-', 1)[1][:30]
    assert 'role="progressbar"' in html and "확인하기 →" in html
    req = next(r["request_no"] for r in conn.execute(
        "SELECT * FROM esrm_mock_requests WHERE client_code<>'C001' AND request_type='연말정산 검수' AND status NOT IN ('완료','취소')"))
    assert "시작 전 요청" in html and f"req={req}" in html                 # 시작 안 한 요청은 업로드 칸 바로 위
    sel = _html(operator, f"/work?req={req}")
    assert f'value="{req}" selected' in sel
