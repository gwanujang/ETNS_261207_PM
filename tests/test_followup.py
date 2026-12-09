"""v2.2 P2: 처리 주체별 조치 — 보완·확인 요청(묶기·중복 방지·개인정보 차단), 회신, 관리자 판단, 수정 미리보기."""
import re

from tests.test_work import _api, _upload


def _state(c, doc_id):
    return _api(c, f"/api/docs/{doc_id}/state")


def _by_issue(st, iid):
    return next(x for x in st["findings"] if x["issue"]["id"] == iid)


def _employee_issue(st):
    return next(f for f in st["findings"] if f["issue"]["owner"] == "employee" and f["rule_id"] == "YE-02")


def test_employee_request_bundles_and_blocks_duplicates(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    f = _employee_issue(st)
    d = _api(operator, f"/api/docs/{doc_id}/issues/{f['issue']['id']}/request-draft")
    assert d["ok"] and d["target"] == "employee"
    assert f["issue"]["id"] in [x["id"] for x in d["issues"]]
    # 같은 직원의 임직원 처리 항목만 묶인다
    rows = {r["id"]: r for r in conn.execute("SELECT id, emp_hash, owner FROM issues WHERE document_id=?", (doc_id,))}
    me = rows[f["issue"]["id"]]["emp_hash"]
    assert me and all(rows[x["id"]]["emp_hash"] == me and rows[x["id"]]["owner"] == "employee" for x in d["issues"])
    assert "필요 자료" in d["body"] and d["issues"][0]["evidence"]
    assert not re.search(r"\d{6}-\d{7}", d["body"]) and not re.search(r"\bE\d{3,}\b", d["body"])
    r = _api(operator, f"/api/docs/{doc_id}/requests",
             {"issue_ids": [x["id"] for x in d["issues"]], "body": d["body"], "due_date": d["due_date"], "channel": "manual"})
    assert r["ok"], r
    assert re.match(r"^RQ-2026-\d{6}$", r["request_no"])
    g = _by_issue(r["state"], f["issue"]["id"])
    assert g["issue"]["status"] == "waiting" and g["request"]["no"] == r["request_no"]
    assert r["state"]["requests"][0]["status"] == "sent"
    # 중복 요청 방지
    again = _api(operator, f"/api/docs/{doc_id}/requests",
                 {"issue_ids": [f["issue"]["id"]], "body": "다시 요청", "due_date": "", "channel": "manual"})
    assert not again["ok"] and "이미 요청 중" in again["error"]
    assert not _api(operator, f"/api/docs/{doc_id}/issues/{f['issue']['id']}/request-draft")["ok"]
    # ESRM에는 메타데이터만(거부되지 않고 기록됨), 감사 로그
    ev = conn.execute("SELECT status, payload FROM esrm_outbox WHERE event_type='REQUEST_SENT'").fetchone()
    assert ev and ev["status"] == "sent" and r["request_no"] in ev["payload"]
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='REQUEST_SENT'").fetchone()


def test_reply_is_not_resolution_fix_then_recheck_is(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    f = _employee_issue(_state(operator, doc_id))
    iid = f["issue"]["id"]
    r = _api(operator, f"/api/docs/{doc_id}/requests", {"issue_ids": [iid], "body": "부양가족 소득 자료를 보내 주세요.",
                                                        "due_date": "2026-12-20", "channel": "esrm_mock"})
    rid = r["state"]["requests"][0]["id"]
    assert not _api(operator, f"/api/docs/{doc_id}/requests/{rid}/reply", {"text": ""})["ok"]
    r = _api(operator, f"/api/docs/{doc_id}/requests/{rid}/reply", {"text": "부양가족 총급여 0원 확인(퇴사)"})
    assert r["ok"]
    g = _by_issue(r["state"], iid)
    assert g["issue"]["status"] == "replied"          # 회신만으로는 해결 아님
    assert conn.execute("SELECT 1 FROM esrm_outbox WHERE event_type='REQUEST_REPLIED' AND status='sent'").fetchone()
    # 회신대로 값을 고치면 재검수에서 사라짐 → 해결, 요청 종료
    r = _api(operator, f"/api/docs/{doc_id}/edits",
             {"edits": [{"sheet_key": "dependents", "row": f["row"], "col_key": "wage", "value": "0"}]})
    assert r["ok"]
    assert conn.execute("SELECT status FROM issues WHERE id=?", (iid,)).fetchone()[0] == "resolved"
    assert conn.execute("SELECT status FROM requests WHERE id=?", (rid,)).fetchone()[0] == "closed"


def test_cancel_returns_issues_to_open_and_pii_is_blocked(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    f = _employee_issue(_state(operator, doc_id))
    iid = f["issue"]["id"]
    bad = _api(operator, f"/api/docs/{doc_id}/requests",
               {"issue_ids": [iid], "body": "주민번호 900101-1234567 확인 부탁", "channel": "manual"})
    assert not bad["ok"] and "개인정보" in bad["error"]
    bad = _api(operator, f"/api/docs/{doc_id}/requests", {"issue_ids": [iid], "body": "사번 E001 확인", "channel": "manual"})
    assert not bad["ok"]
    r = _api(operator, f"/api/docs/{doc_id}/requests", {"issue_ids": [iid], "body": "확인 부탁드립니다", "channel": "manual"})
    rid = r["state"]["requests"][0]["id"]
    r = _api(operator, f"/api/docs/{doc_id}/requests/{rid}/cancel", {})
    assert r["ok"] and _by_issue(r["state"], iid)["issue"]["status"] == "open"
    assert _by_issue(r["state"], iid)["request"] is None
    assert not _api(operator, f"/api/docs/{doc_id}/requests/{rid}/reply", {"text": "늦은 회신"})["ok"]


def test_client_request_and_mixed_targets_rejected(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    emp = _employee_issue(st)
    calc = next(f for f in st["findings"] if f["issue"]["owner"] == "operator")
    # 담당자 처리 항목은 요청 대상이 아님
    assert not _api(operator, f"/api/docs/{doc_id}/issues/{calc['issue']['id']}/request-draft")["ok"]
    _api(operator, f"/api/docs/{doc_id}/issues/{calc['issue']['id']}/owner", {"owner": "client"})
    d = _api(operator, f"/api/docs/{doc_id}/issues/{calc['issue']['id']}/request-draft")
    assert d["ok"] and d["target"] == "client" and "원천자료" in d["body"]
    mixed = _api(operator, f"/api/docs/{doc_id}/requests",
                 {"issue_ids": [calc["issue"]["id"], emp["issue"]["id"]], "body": "확인", "channel": "manual"})
    assert not mixed["ok"]
    r = _api(operator, f"/api/docs/{doc_id}/requests",
             {"issue_ids": [x["id"] for x in d["issues"]], "body": d["body"], "due_date": d["due_date"], "channel": "manual"})
    assert r["ok"] and _by_issue(r["state"], calc["issue"]["id"])["request"]["target"] == "client"


def test_admin_review_accept_reject(operator, admin, conn, sample_xlsx):
    from app.services import settings_service
    settings_service.set_value(conn, "approval_required", True)      # 내부 결재 사용 시의 흐름
    conn.commit()
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    f = next(x for x in st["findings"] if x["issue"]["owner"] == "operator" and x["stage"] == 2)
    iid, url = f["issue"]["id"], f"/api/docs/{doc_id}/issues/{f['issue']['id']}/status"
    before = st["counts"]["2"]
    assert not _api(operator, url, {"status": "admin_review"})["ok"]            # 이유 필수
    assert _api(operator, url, {"status": "admin_review", "note": "산식 예외 해당 여부 판단 필요"})["ok"]
    no = _api(operator, url, {"status": "accepted", "note": "괜찮음"})
    assert not no["ok"] and "운영 권한자만" in no["error"]
    assert not _api(admin, url, {"status": "accepted"})["ok"]                   # 사유 필수
    r = _api(admin, url, {"status": "accepted", "note": "회사 규정상 예외 적용 확인"})
    assert r["ok"]
    g = _by_issue(r["state"], iid)
    assert g["accepted"] and g["issue"]["status"] == "accepted"
    assert r["state"]["counts"]["2"] == before - 1                              # 남은 항목에서 빠짐
    assert r["state"]["issues"]["by_status"]["accepted"] == 1
    # 다시 열어도 예외 승인 유지
    assert _by_issue(_state(operator, doc_id), iid)["issue"]["status"] == "accepted"
    # 취소 → 미처리, 다시 검토 요청 → 반려
    assert _api(admin, url, {"status": "open", "note": "근거 재확인 필요"})["ok"]
    assert _api(operator, url, {"status": "admin_review", "note": "재검토"})["ok"]
    r = _api(admin, url, {"status": "open", "note": "산식대로 수정하세요"})
    assert r["ok"] and _by_issue(r["state"], iid)["issue"]["status"] == "open"
    kinds = [e["kind"] for e in _api(operator, f"/api/docs/{doc_id}/issues/{iid}/timeline")["events"]]
    assert kinds[1:] == ["admin_request", "accepted", "status", "admin_request", "admin_rejected"]


def test_hold_and_preview_does_not_save(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    f = next(x for x in st["findings"] if x["suggested"] is not None and x["sheet_key"] == "results")
    rev = st["document"]["revision"]
    p = _api(operator, f"/api/docs/{doc_id}/preview-fix", {"key": f["key"]})
    assert p["ok"], p
    pv = p["preview"]
    assert pv["to"] and any(x["location"] == f["location"] for x in pv["resolves"])
    st2 = _state(operator, doc_id)
    assert st2["document"]["revision"] == rev and f["key"] in {x["key"] for x in st2["findings"]}
    assert _api(operator, f"/api/docs/{doc_id}/preview-fix", {"key": "nope"})["ok"] is False
    # 수정 보류 → 검토 중, 풀기
    url = f"/api/docs/{doc_id}/issues/{f['issue']['id']}/status"
    assert _by_issue(_api(operator, url, {"status": "in_review"})["state"], f["issue"]["id"])["issue"]["status"] == "in_review"
    assert _by_issue(_api(operator, url, {"status": "open"})["state"], f["issue"]["id"])["issue"]["status"] == "open"


def test_work_page_has_new_dialogs(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    html = operator.get(f"/work/{doc_id}").data.decode()
    assert 'id="reqSend"' in html and 'id="noteDlg"' in html and "const ROLE" in html
