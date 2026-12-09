"""첫 화면 '이어서 검수 · 급한 순서': 우선순위·진행률·행 링크 + 요청 1건 = 문서 1개."""
import io
import re

from app.db import dumps, now_str
from app.services import documents, resume
from tests.test_work import _api, _upload


def _state(c, doc_id):
    return _api(c, f"/api/docs/{doc_id}/state")


def _doc(conn, doc_id):
    return dict(conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())


def _upload_to(client, conn, sample_xlsx, name, req):
    p = sample_xlsx[name]
    return client.post("/work/upload", data={"_csrf": client.tok, "request_no": req, "tax_year": "2026",
                                             "file": (io.BytesIO(p.read_bytes()), p.name)}, content_type="multipart/form-data")


def _reqs(conn, client="C001"):
    return [r[0] for r in conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code=? AND request_no LIKE 'SR-2026-%' "
                                       "ORDER BY request_no", (client,))]


def _rows(html):
    """첫 화면 급한 일 행들 → [(href, 텍스트)] (화면 순서 = 우선순위)."""
    return [(m.group(1), re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2))))
            for m in re.finditer(r'<a class="rs-row[^"]*" href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)]


def _row(html, doc_id):
    for href, text in _rows(html):
        if f"문서 #{doc_id} " in text:
            return href, text
    raise AssertionError(f"문서 {doc_id} 행 없음")


def test_progress_row_counts_and_updates_after_fix(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)                        # 작업 화면을 열면 오류 추적(issues)이 만들어진다
    total = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (doc_id,)).fetchone()[0]
    link, text = _row(operator.get("/work").data.decode(), doc_id)
    assert link == f"/work/{doc_id}?filter=todo"
    assert text.strip().startswith("1 ") and "미처리 오류" in text and f"0% · 0 / {total}건 처리" in text
    f = next(x for x in st["findings"] if x["auto_ok"])
    assert _api(operator, f"/api/docs/{doc_id}/bulk-fix", {"rule_id": f["rule_id"]})["ok"]
    p = resume.summarize(conn, _doc(conn, doc_id))
    assert p["done"] > 0 and p["done"] + p["todo"] == p["total"] == total
    _link, text = _row(operator.get("/work").data.decode(), doc_id)    # 돌아오면 최신 상태
    assert f"{p['pct']}% · {p['done']} / {total}건 처리" in text and f"남은 오류 {p['todo']}건" in text


def test_urgent_order_overdue_first_then_review(operator, conn, sample_xlsx):
    r1, r2 = _reqs(conn)[:2]
    a = int(re.search(r"/work/(\d+)", _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026.xlsx", r1).headers["Location"]).group(1))
    b = int(re.search(r"/work/(\d+)", _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026_추가.xlsx", r2).headers["Location"]).group(1))
    _state(operator, a)
    _state(operator, b)
    # b: 기한 지난 보완 요청 → 1순위
    conn.execute("INSERT INTO requests(document_id, request_no, target, channel, body, due_date, status, created_by, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", (b, r2, "employee", "manual", "가상 요청", "2026-01-02", "sent", "test", now_str()))
    # a: 세법 변경 재검토 2건 → 2순위
    two = [dict(r) for r in conn.execute("SELECT rule_id, cell FROM issues WHERE document_id=? ORDER BY id LIMIT 2", (a,))]
    run = conn.execute("SELECT id, rule_set_version_id FROM inspection_runs WHERE document_id=? ORDER BY id DESC", (a,)).fetchone()
    conn.execute("INSERT INTO reinspect_results(rule_set_version_id, document_id, prev_run_id, new_run_id, changed, diff, notified, created_at) "
                 "VALUES (?,?,?,?,1,?,1,?)", (run[1], a, run[0], run[0], dumps({"added": two, "removed": [], "changed": []}), now_str()))
    conn.commit()
    rows = _rows(operator.get("/work").data.decode())
    assert rows[0][0] == f"/work/{b}?filter=overdue" and "회신 기한 지남" in rows[0][1] and rows[0][1].strip().startswith("1 ")
    assert rows[1][0] == f"/work/{a}?filter=review" and "세법 변경 재검토" in rows[1][1] and "재검토 2건" in rows[1][1]
    assert sorted(_state(operator, a)["review_ids"]) == sorted(
        r[0] for r in conn.execute("SELECT id FROM issues WHERE document_id=? ORDER BY id LIMIT 2", (a,)))
    # 할 일 패널도 같은 순서·링크
    html = operator.get("/documents").data.decode()
    assert f'href="/work/{b}?filter=overdue"' in html and "1. 회신 기한 지남" in html


def test_same_request_upload_becomes_new_version_not_new_document(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)
    req = _doc(conn, a)["esrm_request_no"]
    _state(operator, a)
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    n_issues = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (a,)).fetchone()[0]
    # 똑같은 파일 → 그대로 이어서 열기
    r = _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026.xlsx", req)
    assert r.headers["Location"].endswith(f"/work/{a}")
    assert "같은 내용이라 그대로 이어서 엽니다" in operator.get(f"/work/{a}").data.decode()
    # 내용이 다른 파일 → 같은 문서의 새 판 + 다시 검사, 처리 기록은 이어짐
    runs = conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (a,)).fetchone()[0]
    r = _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026_추가.xlsx", req)
    assert r.headers["Location"].endswith(f"/work/{a}")
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == n_docs
    assert conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (a,)).fetchone()[0] == runs + 1
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='FILE_NEW_VERSION' AND target_id=?", (str(a),)).fetchone()
    assert "새 판(v2)" in operator.get(f"/work/{a}").data.decode()
    st = _state(operator, a)
    assert st["document"]["revision"] == 2
    assert conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (a,)).fetchone()[0] >= n_issues
    # 새로 입력하기도 같은 요청이면 기존 문서
    r = operator.post("/work/new", data={"_csrf": operator.tok, "request_no": req, "tax_year": "2026"})
    assert r.headers["Location"].endswith(f"/work/{a}")
    # 마감된 문서는 새 파일을 받지 않음
    conn.execute("UPDATE documents SET closed_at=?, closed_by='test' WHERE id=?", (now_str(), a))
    conn.commit()
    _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026.xlsx", req)
    assert "마감된 문서라 새 파일을 받을 수 없습니다" in operator.get(f"/work/{a}").data.decode()
    assert st["document"]["revision"] == 2 == conn.execute("SELECT MAX(version_no) FROM revisions WHERE document_id=?", (a,)).fetchone()[0]


def test_dedupe_keeps_the_worked_document(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)
    d = _doc(conn, a)
    st = _state(operator, a)
    f = next(x for x in st["findings"] if x["auto_ok"])
    _api(operator, f"/api/docs/{a}/bulk-fix", {"rule_id": f["rule_id"]})        # a에 작업 기록
    b = documents.save_upload(conn, d["original_name"], sample_xlsx[d["original_name"]].read_bytes(),
                              d["esrm_request_no"], 2026, "test")["id"]          # 예전 방식으로 생긴 중복
    conn.commit()
    preview = documents.dedupe(conn, apply=False)
    assert preview == [{"request_no": d["esrm_request_no"], "tax_year": 2026, "keep": a, "removed": [b]}]
    assert _doc(conn, b)["deleted_at"] is None                                  # 미리 보기는 바꾸지 않음
    documents.dedupe(conn)
    conn.commit()
    assert _doc(conn, b)["deleted_at"] and _doc(conn, a)["deleted_at"] is None
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='DOCUMENT_DEDUPE' AND target_id=?", (str(b),)).fetchone()


def test_before_legacy_and_clean_are_distinguished(operator, conn, sample_xlsx):
    r1, r2 = _reqs(conn)[:2]
    a = _upload(operator, conn, sample_xlsx)                 # 열어 보지 않음 → 이슈 기록 없음(옛 문서와 같은 상태)
    p = resume.summarize(conn, _doc(conn, a))
    assert p["kind"] == "legacy" and p["label"].startswith("미처리 ") and p["pct"] is None
    _l, text = _row(operator.get("/work").data.decode(), a)
    assert "열면 진행률이 계산됩니다" in text
    other = r2 if _doc(conn, a)["esrm_request_no"] == r1 else r1
    r = operator.post("/work/new", data={"_csrf": operator.tok, "request_no": other, "tax_year": "2026"})   # 빈 양식 = 검수 전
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
    html = operator.get("/work").data.decode()
    assert not _rows(html) and "지금 급한 일이 없습니다" in html


def test_cleanup_hides_document_with_another_clients_file(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)                                   # 가나상사(C001) 파일 → C001 요청: 정상
    c3 = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C003' AND request_no LIKE 'SR-2026-%' "
                      "ORDER BY request_no LIMIT 1").fetchone()[0]
    wrong = documents.save_upload(conn, "연말정산_C001_2026.xlsx", sample_xlsx["연말정산_C001_2026.xlsx"].read_bytes(),
                                  c3, 2026, "test")["id"]                       # 가나상사 파일이 마바테크 요청에(예전 시연 데이터)
    conn.commit()
    preview = documents.mismatched_client(conn, apply=False)
    assert [p["id"] for p in preview] == [wrong] and preview[0]["file_clients"] == ["C001"]
    documents.mismatched_client(conn)
    conn.commit()
    assert _doc(conn, wrong)["deleted_at"] and _doc(conn, a)["deleted_at"] is None


def test_rows_name_the_request_type(operator, conn, sample_xlsx):
    """같은 고객사·연도의 요청 두 건(검수/재검수)은 제목에서 바로 구분된다."""
    reqs = {r[0]: r[1] for r in conn.execute("SELECT request_no, request_type FROM esrm_mock_requests WHERE client_code='C001' "
                                             "AND request_no LIKE 'SR-2026-%'")}
    r1, r2 = sorted(reqs)[:2]
    a = int(re.search(r"/work/(\d+)", _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026.xlsx", r1).headers["Location"]).group(1))
    b = int(re.search(r"/work/(\d+)", _upload_to(operator, conn, sample_xlsx, "연말정산_C001_2026_추가.xlsx", r2).headers["Location"]).group(1))
    html = operator.get("/work").data.decode()
    assert reqs[r1] != reqs[r2]
    assert f"2026년 {reqs[r1]}" in _row(html, a)[1] and f"2026년 {reqs[r2]}" in _row(html, b)[1]
