import hashlib
import io
import json

from openpyxl import Workbook, load_workbook

from config.settings import from_rel


def _upload(client, conn, path, client_code="C001"):
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code=? LIMIT 1", (client_code,)).fetchone()[0]
    r = client.post("/inspections/upload", data={"_csrf": client.tok, "request_no": req, "tax_year": "2026",
                                                 "file": (io.BytesIO(path.read_bytes()), path.name)},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    return conn.execute("SELECT * FROM inspection_runs ORDER BY id DESC").fetchone()


def _sha(rel):
    return hashlib.sha256(from_rel(rel).read_bytes()).hexdigest()


def _same(a, b):
    return a == b or str(a) == str(b) or (a in (None, "") and b in (None, ""))


def test_fix_keeps_original_and_revert(operator, conn, sample_xlsx):
    run = _upload(operator, conn, sample_xlsx["연말정산_C001_2026.xlsx"])
    doc = conn.execute("SELECT * FROM documents WHERE id=?", (run["document_id"],)).fetchone()
    before = _sha(doc["stored_path"])
    assert before == doc["sha256"]
    ids = [r[0] for r in conn.execute("SELECT id FROM findings WHERE run_id=? AND suggested_value IS NOT NULL "
                                      "AND auto_excluded_reasons NOT LIKE '%eligibility%'", (run["id"],))][:3]
    assert ids
    r = operator.post(f"/inspections/{run['run_code']}/decide", data={"_csrf": operator.tok, "action": "bulk", "ids": ids})
    assert r.status_code == 302
    assert _sha(doc["stored_path"]) == before  # 원본 불변
    rev = conn.execute("SELECT * FROM revisions WHERE document_id=? ORDER BY version_no DESC", (doc["id"],)).fetchone()
    wb = load_workbook(from_rel(rev["file_path"]))
    assert "변경 이력" in wb.sheetnames
    ch = conn.execute("SELECT * FROM change_log WHERE document_id=? ORDER BY id", (doc["id"],)).fetchone()
    assert _same(wb[ch["sheet"]][ch["cell"]].value, json.loads(ch["new_value"]))

    # 되돌리기 → 새 버전 파일, 셀은 이전 값
    r = operator.post(f"/inspections/changes/{ch['id']}/revert", data={"_csrf": operator.tok, "next": "/inspections/"})
    assert r.status_code == 302
    rev2 = conn.execute("SELECT * FROM revisions WHERE document_id=? ORDER BY version_no DESC", (doc["id"],)).fetchone()
    assert rev2["version_no"] == rev["version_no"] + 1
    wb2 = load_workbook(from_rel(rev2["file_path"]))
    assert _same(wb2[ch["sheet"]][ch["cell"]].value, json.loads(ch["old_value"]))
    assert conn.execute("SELECT COUNT(*) FROM esrm_outbox WHERE event_type='FIX_APPROVED'").fetchone()[0] >= 1
    # 같은 변경을 두 번 되돌릴 수 없음
    operator.post(f"/inspections/changes/{ch['id']}/revert", data={"_csrf": operator.tok})
    assert conn.execute("SELECT COUNT(*) FROM change_log WHERE reverts_change_id=?", (ch["id"],)).fetchone()[0] == 1


def test_auto_mode_only_fixes_safe_findings(operator, conn, sample_xlsx):
    r = operator.post("/settings/fix-mode", data={"_csrf": operator.tok, "fix_mode": "auto"})
    assert r.status_code == 302
    run = _upload(operator, conn, sample_xlsx["연말정산_C001_2026.xlsx"])
    for f in conn.execute("SELECT * FROM findings WHERE run_id=? AND status='auto_fixed'", (run["id"],)):
        assert f["auto_excluded_reasons"] == "[]"
    elig = conn.execute("SELECT COUNT(*) FROM findings f JOIN rules r ON r.rule_id=f.rule_id "
                        "WHERE f.run_id=? AND r.is_eligibility=1 AND f.status='auto_fixed'", (run["id"],)).fetchone()[0]
    assert elig == 0


def test_bad_template_is_rejected(operator, conn):
    wb = Workbook()
    wb.active.title = "엉뚱한시트"
    buf = io.BytesIO()
    wb.save(buf)
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C001' LIMIT 1").fetchone()[0]
    r = operator.post("/inspections/upload", data={"_csrf": operator.tok, "request_no": req, "tax_year": "2026",
                                                   "file": (io.BytesIO(buf.getvalue()), "bad.xlsx")},
                      content_type="multipart/form-data", follow_redirects=True)
    assert "양식" in r.data.decode()
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
