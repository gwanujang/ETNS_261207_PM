"""v2.1 완료 기준(작업 화면 중심 재구성) 검증."""
import io
import re
import time

from openpyxl import load_workbook


def _upload(client, conn, sample_xlsx, name="연말정산_C001_2026.xlsx"):
    p = sample_xlsx[name]
    m = re.search(r"_(C\d{3})_(\d{4})", name)
    cc, year = (m.group(1), int(m.group(2))) if m else ("C001", 2026)
    # 파일의 고객사·귀속연도에 맞는, 진행 중인 검수 요청
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code=? AND tax_year=? AND request_type LIKE '%검수%' "
                       "AND request_type NOT LIKE '%재검수%' AND status NOT IN ('완료','취소') ORDER BY request_no LIMIT 1",
                       (cc, year)).fetchone()[0]
    r = client.post("/work/upload", data={"_csrf": client.tok, "request_no": req, "tax_year": "2026",
                                          "file": (io.BytesIO(p.read_bytes()), p.name)}, content_type="multipart/form-data")
    assert r.status_code == 302, r.data.decode()[:500]
    m = re.search(r"/work/(\d+)$", r.headers["Location"])
    assert m, r.headers["Location"]
    return int(m.group(1))


def _api(client, url, body=None):
    if body is None:
        return client.get(url).get_json()
    return client.post(url, json=body, headers={"X-CSRF-Token": client.tok}).get_json()


def _nav(html):
    nav = re.search(r"<nav>(.*?)</nav>", html, re.S).group(1)
    return re.findall(r">([^<>]+)</a>", nav)


# 1. 담당자 로그인 → 메뉴 3개만
def test_operator_sees_three_menus(operator):
    r = operator.get("/", follow_redirects=True)
    html = r.data.decode()
    assert 'id="now-title"' in html                      # 첫 화면 = 작업 시작(맨 위 지금 할 일)
    assert [t.strip() for t in _nav(html)] == ["작업", "내 문서", "기준 변경 소식"]
    assert "운영 ▾" not in html
    assert "세 단계면 끝납니다" in html                    # 첫 로그인 3단계 안내
    assert _api(operator, "/api/onboarded", {})["ok"]
    assert "세 단계면 끝납니다" not in operator.get("/work").data.decode()   # 한 번만


# 2. 업로드 → 작업 화면 유지, 오류 칸·카드 데이터
def test_upload_stays_on_work_screen(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    page = operator.get(f"/work/{doc_id}").data.decode()
    assert "tabulator.min.js" in page and "수정본 받기" in page and "자동 수정" in page
    st = _api(operator, f"/api/docs/{doc_id}/state")
    assert [s["name"] for s in st["sheets"]] == ["직원정보", "부양가족", "공제내역", "정산결과", "전년결과"]
    assert st["findings"], "샘플에는 오류가 있어야 한다"
    assert {f["severity"] for f in st["findings"]} <= {"error", "check"}
    f = st["findings"][0]
    for k in ("title", "location", "description", "current_text", "rule_id", "rule_version", "key", "cell", "row"):
        assert k in f
    assert st["version"]["is_latest"] is True
    # 참고용 표시: 샘플값 기준 오류
    assert any(x["reference_only"] for x in st["findings"])


# 3. 부양가족 소득 칸 수정 → 관련 카드가 1초 안에 사라짐
def test_dependent_income_edit_clears_card_fast(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    target = next(f for f in st["findings"] if f["rule_id"] == "YE-02" and f["sheet_key"] == "dependents")
    row = next(r for r in next(s for s in st["sheets"] if s["key"] == "dependents")["rows"] if r["_row"] == target["row"])
    values = {k: v for k, v in row.items() if k != "_row"}
    values["wage"] = 0          # 근로소득총급여(소득 칸)를 한도 안으로
    t0 = time.perf_counter()
    vr = _api(operator, "/api/validate-row", {"document_id": doc_id, "sheet": "dependents", "row": target["row"], "values": values})
    elapsed = time.perf_counter() - t0
    assert vr["ok"] and elapsed < 1.0, elapsed
    assert not any(f["rule_id"] == "YE-02" for f in vr["findings"])
    # 저장 후 전체 상태에서도 사라짐, 원본은 보존
    r = _api(operator, f"/api/docs/{doc_id}/edits", {"edits": [{"sheet_key": "dependents", "row": target["row"], "col_key": "wage", "value": "0"}]})
    assert r["ok"] and r["changes"]
    assert target["key"] not in {f["key"] for f in r["state"]["findings"]}
    assert r["state"]["document"]["revision"] >= 1
    assert conn.execute("SELECT action FROM audit_logs WHERE action='CELL_EDIT'").fetchone()
    # 문서 없이 행만 검사(신규 입력용)
    vr2 = _api(operator, "/api/validate-row", {"tax_year": 2026, "sheet": "dependents", "values": values})
    assert vr2["ok"] and isinstance(vr2["findings"], list)


# 4. [수정할까요?] → 칸 변경, 수정본에 변경 이력 시트
def test_fix_and_download_has_changelog(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    f = next(x for x in st["findings"] if x["suggested"] is not None and x["sheet_key"] == "results")
    r = _api(operator, f"/api/docs/{doc_id}/fix", {"key": f["key"]})
    assert r["ok"], r
    assert f["key"] not in {x["key"] for x in r["state"]["findings"]}
    rows = next(s for s in r["state"]["sheets"] if s["key"] == f["sheet_key"])["rows"]
    assert next(x for x in rows if x["_row"] == f["row"])[f["column_key"]] == f["suggested"]
    assert conn.execute("SELECT 1 FROM esrm_outbox WHERE event_type='FIX_APPROVED'").fetchone()
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='FIX_APPROVE'").fetchone()
    resp = operator.get(f"/work/{doc_id}/download")
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.data))
    assert "변경 이력" in wb.sheetnames
    assert wb["변경 이력"].max_row >= 2
    # 원본 파일은 그대로
    orig = conn.execute("SELECT stored_path FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
    assert orig
    # 건너뛰기/되살리기
    g = next(x for x in r["state"]["findings"] if not x["skipped"])
    r = _api(operator, f"/api/docs/{doc_id}/skip", {"key": g["key"]})
    assert next(x for x in r["state"]["findings"] if x["key"] == g["key"])["skipped"]
    r = _api(operator, f"/api/docs/{doc_id}/skip", {"key": g["key"], "undo": True})
    assert not next(x for x in r["state"]["findings"] if x["key"] == g["key"])["skipped"]


# 4-2. 자동 수정: 공제 요건 오류는 자동 수정하지 않음, 되돌리기 가능
def test_auto_fix_excludes_eligibility_and_reverts(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    r = _api(operator, f"/api/docs/{doc_id}/fix-mode", {"mode": "auto"})
    assert r["ok"] and r["auto_changes"]
    st = r["state"]
    assert len(st["auto_fixed"]) == len(r["auto_changes"])
    elig_rules = {"YE-02", "YE-03", "YE-04", "YE-05", "YE-06", "YE-07"}
    assert not any(a["rule_id"] in elig_rules for a in st["auto_fixed"])
    first = st["auto_fixed"][0]
    r = _api(operator, f"/api/docs/{doc_id}/revert", {"change_id": first["id"]})
    assert r["ok"] and first["id"] not in {a["id"] for a in r["state"]["auto_fixed"]}
    assert conn.execute("SELECT 1 FROM esrm_outbox WHERE event_type='AUTO_FIXED'").fetchone()
    _api(operator, f"/api/docs/{doc_id}/fix-mode", {"mode": "confirm"})


# 5. ① / ② 단계별 분리
def test_stage_split(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    s1 = [f for f in st["findings"] if f["stage"] == 1]
    s2 = [f for f in st["findings"] if f["stage"] == 2]
    assert s1 and s2
    assert st["counts"]["1"] == len(s1) and st["counts"]["2"] == len(s2)
    assert {f["sheet_key"] for f in s1} <= {"employees", "dependents", "deductions"}
    assert {f["sheet_key"] for f in s2} <= {"results", "prior", "deductions"}   # 공제 계산·전년 기준값 잔존은 ②
    assert not any(f["eligibility"] for f in s2)
    # 확인 요청 초안: 공제 요건 항목에만
    req = [f for f in s1 if f["can_request"]]
    assert req and "확인 요청" in req[0]["request_draft"]
    assert not re.search(r"\d{6}-\d{7}", req[0]["request_draft"])


# 6. 관리자: 관리 메뉴 + 기존 변경안·기준 DB 동작
def test_admin_menu_and_existing_features(admin, operator):
    html = admin.get("/work").data.decode()
    assert "운영 ▾" in html
    for label in ("변경안", "기준 DB", "설정", "감사 로그"):
        assert label in html
    assert admin.get("/proposals/").status_code == 200
    rules = admin.get("/rules").data.decode()
    assert "샘플값" in rules
    assert admin.get("/rulesets/2026").status_code == 200
    assert admin.get("/news").status_code == 200 and admin.get("/documents").status_code == 200
    # 옛 주소는 새 화면으로
    for old, new in (("/", "/work"), ("/guide", "/work"), ("/amendments/", "/news"), ("/esrm/", "/documents"), ("/inspections/", "/documents")):
        r = admin.get(old)
        assert r.status_code == 302 and r.headers["Location"].endswith(new), (old, r.headers.get("Location"))
    assert operator.get("/rules").status_code == 403


# 직접 입력: 빈 양식 → 입력 → 검사
def test_new_blank_document(operator, conn):
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C002' LIMIT 1").fetchone()[0]
    r = operator.post("/work/new", data={"_csrf": operator.tok, "request_no": req, "tax_year": "2026"})
    assert r.status_code == 302
    doc_id = int(r.headers["Location"].rsplit("/", 1)[1])
    st = _api(operator, f"/api/docs/{doc_id}/state")
    assert all(not s["rows"] for s in st["sheets"])
    r = _api(operator, f"/api/docs/{doc_id}/edits", {"edits": [
        {"sheet_key": "employees", "row": 2, "col_key": "emp_no", "value": "E900"},
        {"sheet_key": "employees", "row": 2, "col_key": "name", "value": "홍길동"}]})
    assert r["ok"] and len(r["changes"]) == 2
    assert next(s for s in r["state"]["sheets"] if s["key"] == "employees")["rows"]


# 기준 변경 알림: 문서가 고정한 버전 뒤에 새 버전이 활성화되면 한 줄 알림 → [다시 검사]로 해소
def test_rule_change_notice_and_recheck(operator, conn, sample_xlsx):
    from app.db import set_clock, now_dt
    from datetime import timedelta
    from app.services.ruleset import versions
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    assert st["notice"] == 0 and st["version"]["is_latest"]
    base = versions.active_version(conn, 2026)
    set_clock(now_dt() + timedelta(minutes=5))
    try:
        new_id = versions.create_version(conn, 2026, "manual", base["id"], [], note="test")
        new_id = new_id[0] if isinstance(new_id, tuple) else new_id
        versions.activate(conn, new_id, "test")
        conn.commit()
        st = _api(operator, f"/api/docs/{doc_id}/state")
        assert st["notice"] == 1 and not st["version"]["is_latest"]
        r = _api(operator, f"/api/docs/{doc_id}/recheck", {})
        assert r["ok"] and r["state"]["notice"] == 0 and r["state"]["version"]["id"] == new_id
    finally:
        set_clock(None)
