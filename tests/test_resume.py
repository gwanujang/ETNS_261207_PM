"""첫 화면 '이어서 검수 · 급한 순서': 우선순위·진행률·행 링크 + 고객사·귀속연도 1건 = 문서 1개(요청은 회차)."""
import io
import re

from app.db import dumps, now_str
from app.services import documents, impact, resume
from tests.test_work import _api, _upload


def _state(c, doc_id):
    return _api(c, f"/api/docs/{doc_id}/state")


def _doc(conn, doc_id):
    return dict(conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())


def _upload_to(client, conn, sample_xlsx, name, req, data=None):
    p = sample_xlsx[name]
    return client.post("/work/upload", data={"_csrf": client.tok, "request_no": req,
                                             "file": (io.BytesIO(data or p.read_bytes()), p.name)}, content_type="multipart/form-data")


def _changed(sample_xlsx, name):
    """같은 내용, 다른 파일(고객사가 다시 보낸 파일 흉내)."""
    from openpyxl import load_workbook
    wb = load_workbook(sample_xlsx[name])
    wb.properties.title = "재제출"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _page(client, path):
    return client.get(path).data.decode()


def _req(conn, client, kind="연말정산 검수"):
    return conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code=? AND request_type=? "
                        "AND status NOT IN ('완료','취소') ORDER BY request_no LIMIT 1", (client, kind)).fetchone()[0]


def _rows(html):
    """첫 화면 급한 일 행들 → [(href, 텍스트)] (화면 순서 = 우선순위)."""
    return [(m.group(1), re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2))))
            for m in re.finditer(r'<a class="rs-row[^"]*" href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)]


def _row(html, doc_id):
    for href, text in _rows(html):
        if f"문서 #{doc_id} " in text:
            return href, text
    raise AssertionError(f"문서 {doc_id} 행 없음")


def _close_and_reopen(conn, admin, doc_id):
    impact.close_document(conn, _doc(conn, doc_id), "test")
    conn.commit()
    assert _api(admin, f"/api/docs/{doc_id}/reopen", {"reason": "고객사 재검수 요청"})["ok"]


def test_progress_row_counts_and_updates_after_fix(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)                        # 작업 화면을 열면 오류 추적(issues)이 만들어진다
    total = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (doc_id,)).fetchone()[0]
    link, text = _row(_page(operator, "/work"), doc_id)
    assert link == f"/work/{doc_id}?filter=todo"
    assert text.strip().startswith("1 ") and "미처리 오류" in text and f"0% · 0 / {total}건 처리" in text
    f = next(x for x in st["findings"] if x["auto_ok"])
    assert _api(operator, f"/api/docs/{doc_id}/bulk-fix", {"rule_id": f["rule_id"]})["ok"]
    p = resume.summarize(conn, _doc(conn, doc_id))
    assert p["done"] > 0 and p["done"] + p["todo"] == p["total"] == total
    _link, text = _row(_page(operator, "/work"), doc_id)    # 돌아오면 최신 상태
    assert f"{p['pct']}% · {p['done']} / {total}건 처리" in text and f"남은 오류 {p['todo']}건" in text


def test_urgent_order_overdue_first_then_review(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)                                     # 가나상사
    b = _upload(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx")            # 다라물산
    _state(operator, a)
    _state(operator, b)
    # b: 기한 지난 보완 요청 → 1순위
    conn.execute("INSERT INTO requests(document_id, request_no, target, channel, body, due_date, status, created_by, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", (b, _doc(conn, b)["esrm_request_no"], "employee", "manual", "가상 요청", "2026-01-02",
                                                "sent", "test", now_str()))
    # a: 세법 변경 재검토 2건 → 2순위
    two = [dict(r) for r in conn.execute("SELECT rule_id, cell FROM issues WHERE document_id=? ORDER BY id LIMIT 2", (a,))]
    run = conn.execute("SELECT id, rule_set_version_id FROM inspection_runs WHERE document_id=? ORDER BY id DESC", (a,)).fetchone()
    conn.execute("INSERT INTO reinspect_results(rule_set_version_id, document_id, prev_run_id, new_run_id, changed, diff, notified, created_at) "
                 "VALUES (?,?,?,?,1,?,1,?)", (run[1], a, run[0], run[0], dumps({"added": two, "removed": [], "changed": []}), now_str()))
    conn.commit()
    rows = _rows(_page(operator, "/work"))
    assert rows[0][0] == f"/work/{b}?filter=overdue" and "회신 기한 지남" in rows[0][1] and rows[0][1].strip().startswith("1 ")
    assert rows[1][0] == f"/work/{a}?filter=review" and "세법 변경 재검토" in rows[1][1] and "재검토 2건" in rows[1][1]
    assert sorted(_state(operator, a)["review_ids"]) == sorted(
        r[0] for r in conn.execute("SELECT id FROM issues WHERE document_id=? ORDER BY id LIMIT 2", (a,)))
    html = _page(operator, "/documents")                                       # 할 일 패널도 같은 순서·링크
    assert f'href="/work/{b}?filter=overdue"' in html and "1. 회신 기한 지남" in html


def test_same_client_year_upload_becomes_new_version(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)
    req = _doc(conn, a)["esrm_request_no"]
    _state(operator, a)
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    r = _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026.xlsx", req)     # 똑같은 파일 → 그대로 이어서 열기
    assert r.headers["Location"].endswith(f"/work/{a}") and "같은 내용이라 그대로 이어서 엽니다" in _page(operator, f"/work/{a}")
    runs = conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (a,)).fetchone()[0]
    r = _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026_추가.xlsx", req)  # 다른 파일 → 같은 문서의 새 판 + 다시 검사
    assert r.headers["Location"].endswith(f"/work/{a}")
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == n_docs
    assert conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (a,)).fetchone()[0] == runs + 1
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='FILE_NEW_VERSION' AND target_id=?", (str(a),)).fetchone()
    assert "새 판(v2)" in _page(operator, f"/work/{a}") and _state(operator, a)["document"]["revision"] == 2
    r = operator.post("/work/new", data={"_csrf": operator.tok, "request_no": req})     # 새로 입력하기도 기존 문서
    assert r.headers["Location"].endswith(f"/work/{a}")


def test_reinspect_is_next_round_after_close(operator, admin, conn, sample_xlsx):
    re_req = _req(conn, "C002", "연말정산 재검수")
    # 검수 문서가 없으면 재검수 요청은 목록에 없고, 올려도 받지 않는다
    assert f'value="{re_req}"' not in _page(operator, "/work")
    _upload_to(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx", re_req)
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE client_code='C002'").fetchone()[0] == 0
    a = _upload(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx")
    assert f'value="{re_req}"' in _page(operator, "/work")
    _state(operator, a)
    impact.close_document(conn, _doc(conn, a), "test")
    conn.commit()
    new_file = _changed(sample_xlsx, "연말정산_C002_2026.xlsx")
    # 마감된 문서에 재검수 파일: 기본(내부 결재 끔)은 담당자 업로드로 마감이 풀리고 다음 회차 새 판으로 들어간다
    r = _upload_to(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx", re_req, data=new_file)
    assert r.headers["Location"].endswith(f"/work/{a}") and "연말정산 재검수:" in _page(operator, f"/work/{a}")
    assert _doc(conn, a)["latest_request_no"] == re_req and _doc(conn, a)["closed_at"] is None
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='DOCUMENT_REOPEN' AND target_id=?", (str(a),)).fetchone()
    # 내부 결재를 켜면: 업로드는 운영 권한자에게 마감 해제 요청으로 바뀐다
    from app.services import settings_service
    settings_service.set_value(conn, "approval_required", True)
    impact.close_document(conn, _doc(conn, a), "test", force=True)
    conn.execute("UPDATE documents SET latest_request_no=NULL WHERE id=?", (a,))
    conn.commit()
    _upload_to(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx", re_req, data=_changed(sample_xlsx, "연말정산_C002_2026.xlsx"))
    assert "관리자에게 마감 해제를 요청했습니다" in _page(operator, f"/work/{a}")
    assert _doc(conn, a)["unlock_requested_at"] and _doc(conn, a)["latest_request_no"] is None
    home = _page(admin, "/work")
    assert "결재 대기" in home and "마감 해제 요청" in home and f"/work/{a}" in home
    assert _api(admin, f"/api/docs/{a}/reopen", {"reason": "고객사 재검수 요청"})["ok"]
    assert _doc(conn, a)["unlock_requested_at"] is None
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE client_code='C002' AND deleted_at IS NULL").fetchone()[0] == 1
    assert conn.execute("SELECT 1 FROM esrm_outbox WHERE request_no=? AND event_type='INSPECTION_REQUESTED'", (re_req,)).fetchone()


def test_requests_that_cannot_hold_work_are_refused(admin, conn, sample_xlsx):
    html = _page(admin, "/work")
    reqs = {r["request_no"]: dict(r) for r in conn.execute("SELECT * FROM esrm_mock_requests WHERE request_no<>'SYS-RULE'")}
    for no, r in reqs.items():
        hidden = "문의" in r["request_type"] or r["status"] in ("완료", "취소") or "재검수" in r["request_type"]
        assert (f'value="{no}"' not in html) == hidden, no                       # 문서가 하나도 없을 때: 진행 중인 검수만 보인다
    inquiry = next(n for n, r in reqs.items() if "문의" in r["request_type"])
    done = next(n for n, r in reqs.items() if r["status"] == "완료")
    _upload_to(admin, conn, sample_xlsx, "연말정산_C001_2026.xlsx", inquiry)
    assert "검수 문서를 만들지 않습니다" in _page(admin, "/work")
    _upload_to(admin, conn, sample_xlsx, "연말정산_C001_2026.xlsx", done)
    assert "새 작업을 받지 않습니다" in _page(admin, "/work")
    # 다른 회사 파일은 받지 않는다
    r = _upload_to(admin, conn, sample_xlsx, "연말정산_C001_2026.xlsx", _req(conn, "C003"))
    assert r.headers["Location"].endswith("/work") and "다른 회사 파일이 아닌지" in _page(admin, "/work")
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    # 귀속연도는 요청에서 정해진다(전년 경정 요청 → 2025 귀속, 화면에서 고른 값은 쓰지 않음)
    prior = next(n for n, r in reqs.items() if r["tax_year"] == 2025 and r["status"] not in ("완료", "취소"))
    r = admin.post("/work/new", data={"_csrf": admin.tok, "request_no": prior, "tax_year": "2026"})
    assert _doc(conn, int(re.search(r"/work/(\d+)", r.headers["Location"]).group(1)))["tax_year"] == 2025


def test_dedupe_keeps_the_worked_document(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)
    d = _doc(conn, a)
    st = _state(operator, a)
    f = next(x for x in st["findings"] if x["auto_ok"])
    _api(operator, f"/api/docs/{a}/bulk-fix", {"rule_id": f["rule_id"]})        # a에 작업 기록
    b = documents.save_upload(conn, "연말정산_C001_2026_추가.xlsx", sample_xlsx["연말정산_C001_2026_추가.xlsx"].read_bytes(),
                              d["esrm_request_no"], 2026, "test")["id"]          # 예전 방식으로 생긴 같은 고객사·연도 두 번째 문서
    conn.commit()
    preview = documents.dedupe(conn, apply=False)
    assert preview == [{"client_code": "C001", "tax_year": 2026, "keep": a, "removed": [b]}]
    assert _doc(conn, b)["deleted_at"] is None                                  # 미리 보기는 바꾸지 않음
    documents.dedupe(conn)
    conn.commit()
    assert _doc(conn, b)["deleted_at"] and _doc(conn, a)["deleted_at"] is None
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='DOCUMENT_DEDUPE' AND target_id=?", (str(b),)).fetchone()


def test_before_legacy_and_clean_are_distinguished(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)                 # 열어 보지 않음 → 이슈 기록 없음(옛 문서와 같은 상태)
    p = resume.summarize(conn, _doc(conn, a))
    assert p["kind"] == "legacy" and p["label"].startswith("미처리 ") and p["pct"] is None
    _l, text = _row(_page(operator, "/work"), a)
    assert "열면 진행률이 계산됩니다" in text
    r = operator.post("/work/new", data={"_csrf": operator.tok, "request_no": _req(conn, "C002")})   # 빈 양식 = 검수 전
    blank = int(re.search(r"/work/(\d+)", r.headers["Location"]).group(1))
    assert blank != a and resume.summarize(conn, _doc(conn, blank))["label"] == "검수 전"
    conn.execute("UPDATE inspection_runs SET finding_count=0 WHERE document_id=?", (a,))
    assert resume.summarize(conn, _doc(conn, a))["label"] == "발견된 오류 없음"
    conn.rollback()


def test_nothing_urgent_shows_empty_message(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx")
    _state(operator, a)
    conn.execute("UPDATE issues SET status='resolved' WHERE document_id=?", (a,))
    conn.commit()
    html = _page(operator, "/work")
    assert not _rows(html) and "지금 급한 일이 없습니다" in html


def test_cleanup_hides_document_with_another_clients_file(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)                                   # 가나상사(C001) 파일 → C001 요청: 정상
    wrong = conn.execute("INSERT INTO documents(esrm_request_no, client_code, tax_year, original_name, stored_path, sha256, uploaded_by, "
                         "uploaded_at) SELECT ?, 'C003', tax_year, original_name, stored_path, sha256, 'test', uploaded_at FROM documents "
                         "WHERE id=?", (_req(conn, "C003"), a)).lastrowid        # 예전에 다른 회사 파일이 잘못 들어간 문서
    conn.commit()
    preview = documents.mismatched_client(conn, apply=False)
    assert [p["id"] for p in preview] == [wrong] and preview[0]["file_clients"] == ["C001"]
    documents.mismatched_client(conn)
    conn.commit()
    assert _doc(conn, wrong)["deleted_at"] and _doc(conn, a)["deleted_at"] is None


def test_rows_name_the_request_round(operator, admin, conn, sample_xlsx):
    """제목에 지금 회차의 요청 종류가 보인다: 검수 → (마감·해제 후 재검수 파일) → 재검수와 그 요청 번호."""
    a = _upload(operator, conn, sample_xlsx)
    _state(operator, a)
    _l, text = _row(_page(operator, "/work"), a)
    assert "2026년 연말정산 검수" in text
    b = _upload(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx")
    _state(operator, b)
    _close_and_reopen(conn, admin, b)
    re_req = _req(conn, "C002", "연말정산 재검수")
    _upload_to(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx", re_req, data=_changed(sample_xlsx, "연말정산_C002_2026.xlsx"))
    conn.execute("INSERT INTO issues(document_id, issue_key, rule_id, stage, sheet_key, cell, verdict, owner, status, first_seen_at, last_seen_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (b, "X|1", "YE-01", 1, "employees", "A2", "error", "operator", "open", now_str(), now_str()))
    conn.commit()
    _l, text = _row(_page(operator, "/work"), b)
    assert "2026년 연말정산 재검수" in text and re_req in text
