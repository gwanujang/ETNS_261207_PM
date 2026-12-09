"""첫 화면 '이어서 검수': 문서별 진행률, 변경 기준 재검토, 행 링크."""
import re

from app.db import dumps, now_str
from app.services import resume
from tests.test_work import _api, _upload


def _state(c, doc_id):
    return _api(c, f"/api/docs/{doc_id}/state")


def _doc(conn, doc_id):
    return dict(conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())


def _row(html, doc_id):
    """첫 화면에서 해당 문서 행(<a class="rs-row" ...>...</a>)."""
    for m in re.finditer(r'<a class="rs-row" href="([^"]+)"(.*?)</a>', html, re.S):
        if f"문서 #{doc_id} " in m.group(2):
            return m.group(1), re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2)))
    raise AssertionError(f"문서 {doc_id} 행 없음")


def test_progress_row_counts_and_updates_after_fix(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)                        # 작업 화면을 열면 오류 추적(issues)이 만들어진다
    total = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (doc_id,)).fetchone()[0]
    assert total > 0
    link, text = _row(operator.get("/work").data.decode(), doc_id)
    assert link == f"/work/{doc_id}?filter=todo"
    assert f"0% · 0 / {total}건 처리" in text and f"미처리 {total}건" in text and "이어서 검수" in operator.get("/work").data.decode()
    # 오류를 처리하고 돌아오면 최신 상태
    f = next(x for x in st["findings"] if x["auto_ok"])
    assert _api(operator, f"/api/docs/{doc_id}/bulk-fix", {"rule_id": f["rule_id"]})["ok"]
    p = resume.summarize(conn, _doc(conn, doc_id))
    assert p["done"] > 0 and p["done"] + p["todo"] == p["total"] == total
    assert p["pct"] == round(100 * p["done"] / total)
    _link, text = _row(operator.get("/work").data.decode(), doc_id)
    assert f"{p['pct']}% · {p['done']} / {total}건 처리" in text and f"미처리 {p['todo']}건" in text


def test_review_after_rule_change_opens_review_filter(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)
    # 기존 검수를 모두 처리한 상태 + 최근 기준 변경 재검수에서 오류 2건이 새로 생김
    ids = [r[0] for r in conn.execute("SELECT id FROM issues WHERE document_id=? ORDER BY id", (doc_id,))]
    conn.execute(f"UPDATE issues SET status='resolved' WHERE id IN ({','.join(map(str, ids[2:]))})")
    conn.execute("UPDATE issues SET status='resolved' WHERE id IN (?, ?)", (ids[0], ids[1]))
    new = [dict(r) for r in conn.execute("SELECT * FROM issues WHERE id IN (?, ?)", (ids[0], ids[1]))]
    conn.execute("UPDATE issues SET status='open' WHERE id IN (?, ?)", (ids[0], ids[1]))
    run = conn.execute("SELECT id, rule_set_version_id FROM inspection_runs WHERE document_id=? ORDER BY id DESC", (doc_id,)).fetchone()
    conn.execute("INSERT INTO reinspect_results(rule_set_version_id, document_id, prev_run_id, new_run_id, changed, diff, notified, created_at) "
                 "VALUES (?,?,?,?,1,?,1,?)", (run[1], doc_id, run[0], run[0],
                 dumps({"added": [{"rule_id": n["rule_id"], "cell": n["cell"]} for n in new], "removed": [], "changed": []}), now_str()))
    conn.commit()
    p = resume.summarize(conn, _doc(conn, doc_id))
    assert p["review"] == 2 and p["link"] == f"/work/{doc_id}?filter=review"
    link, text = _row(operator.get("/work").data.decode(), doc_id)
    assert link.endswith("?filter=review") and "변경 기준 재검토 2건" in text
    # 재검토 대상만 남으면 '기존 검수 완료 · 변경 기준 재검토'
    conn.execute("UPDATE issues SET status='resolved' WHERE document_id=? AND id NOT IN (?, ?)", (doc_id, ids[0], ids[1]))
    # 재검토 2건은 미처리로 함께 세지지만 '기존 검수'는 재검토 외 항목 기준이 아니라 전체 기준이다 → 재검토만 남은 경우
    conn.commit()
    st = _state(operator, doc_id)
    assert sorted(st["review_ids"]) == sorted(ids[:2])       # 작업 화면도 같은 대상으로 '변경 기준 재검토' 필터를 연다


def test_review_with_everything_else_done_says_existing_review_complete(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)
    conn.execute("UPDATE issues SET status='resolved' WHERE document_id=?", (doc_id,))
    conn.execute("INSERT INTO issues(document_id, issue_key, rule_id, stage, sheet_key, cell, verdict, owner, status, first_seen_at, last_seen_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (doc_id, "CORRECTION|v9", "CORRECTION", 2, "results", "", "suspected", "admin", "open",
                                                    now_str(), now_str()))
    conn.commit()
    p = resume.summarize(conn, _doc(conn, doc_id))
    assert p["todo"] == 0 and p["review"] == 1 and p["label"] == "기존 검수 완료"
    _link, text = _row(operator.get("/work").data.decode(), doc_id)
    assert "기존 검수 완료" in text and "변경 기준 재검토 1건" in text


def test_same_file_reupload_reopens_existing_document(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    again = _upload(operator, conn, sample_xlsx)            # 같은 요청·귀속연도에 똑같은 파일
    assert again == a                                         # 새 작업본 없이 기존 문서로
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == n_docs
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='FILE_UPLOAD_SAME' AND target_id=?", (str(a),)).fetchone()
    assert "이어서 엽니다" in operator.get(f"/work/{a}").data.decode()


def test_changed_file_or_existing_duplicates_keep_their_own_rows(operator, conn, sample_xlsx):
    from app.services import documents
    a = _upload(operator, conn, sample_xlsx)
    d = _doc(conn, a)
    # 이미 있던 중복 작업본(같은 파일명·요청번호)은 각자 자기 문서로 열린다
    b = documents.save_upload(conn, d["original_name"], sample_xlsx[d["original_name"]].read_bytes(),
                              d["esrm_request_no"], 2026, "test")["id"]
    conn.commit()
    html = operator.get("/work").data.decode()
    la, _ = _row(html, a)
    lb, _ = _row(html, b)
    assert la.split("?")[0] == f"/work/{a}" and lb.split("?")[0] == f"/work/{b}"
    assert operator.get(lb).status_code == 200
    # 내용이 다른 파일은 새 작업본
    other = _upload(operator, conn, sample_xlsx, name="연말정산_C001_2026_추가.xlsx")
    assert other not in (a, b)


def test_before_legacy_and_clean_are_distinguished(operator, conn, sample_xlsx):
    a = _upload(operator, conn, sample_xlsx)                 # 열어 보지 않음 → 이슈 기록 없음(옛 문서와 같은 상태)
    p = resume.summarize(conn, _doc(conn, a))
    assert p["kind"] == "legacy" and p["label"].startswith("미처리 ") and p["pct"] is None
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C001' LIMIT 1").fetchone()[0]
    r = operator.post("/work/new", data={"_csrf": operator.tok, "request_no": req, "tax_year": "2026"})   # 빈 양식 = 검수 전
    blank = int(re.search(r"/work/(\d+)", r.headers["Location"]).group(1))
    assert resume.summarize(conn, _doc(conn, blank))["label"] == "검수 전"
    b = _upload(operator, conn, sample_xlsx)
    conn.execute("UPDATE inspection_runs SET finding_count=0 WHERE document_id=?", (b,))
    assert resume.summarize(conn, _doc(conn, b))["label"] == "발견된 오류 없음"
    conn.rollback()
    html = operator.get("/work").data.decode()
    _l, text = _row(html, a)
    assert "진행률 계산 불가" in text


def test_todo_panel_uses_same_link(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)
    html = operator.get("/documents").data.decode()
    assert f'href="/work/{doc_id}?filter=todo"' in html and "이어서 검수:" in html
