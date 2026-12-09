"""관리 > 시연 샘플 넣기: 급한 순서 단계별 가상 문서, 중복 없음, 기준일 유지."""
from app.services import demo_samples, resume
from tests.test_work import _upload


def _labels(conn, username="admin"):
    u = dict(conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone())
    return [(d["top"]["key"], d.get("client_code"), d["tax_year"]) for d in resume.urgent(conn, u, 8)[0]]


def test_load_samples_from_admin_page(admin, operator, conn, sample_xlsx):
    from app.services import impact
    d2 = _upload(operator, conn, sample_xlsx, "연말정산_C002_2026.xlsx")       # 다라물산 검수 문서(마감) → 재검수 2회차 대상
    impact.close_document(conn, dict(conn.execute("SELECT * FROM documents WHERE id=?", (d2,)).fetchone()), "test", force=True)
    conn.commit()
    clock = conn.execute("SELECT value FROM settings WHERE key='sample_clock'").fetchone()
    assert operator.get("/admin/demo-samples").status_code in (302, 403, 404)   # 관리자만
    html = admin.get("/admin/demo-samples").data.decode()
    assert "자차식품" in html and "사아유통" in html and "카타건설" in html and "다라물산 재검수" in html
    r = admin.post("/admin/demo-samples", data={"_csrf": admin.tok})
    assert r.status_code == 302
    keys = {k for k, _c, _y in _labels(conn)}
    assert {"replied", "todo", "before"} <= keys                                # (정정 검토는 기준 버전이 둘 이상일 때)
    assert conn.execute("SELECT closed_at FROM documents WHERE client_code='C004'").fetchone()[0]
    assert ("todo", "C001", 2025) in _labels(conn)
    d = dict(conn.execute("SELECT * FROM documents WHERE id=?", (d2,)).fetchone())
    assert d["latest_request_no"] == "SR-2026-000104" and d["closed_at"] is None
    assert conn.execute("SELECT value FROM settings WHERE key='sample_clock'").fetchone() == clock      # 기준일 그대로
    n = conn.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NULL").fetchone()[0]
    assert demo_samples.plan(conn) == []                                          # 다시 넣을 것 없음
    admin.post("/admin/demo-samples", data={"_csrf": admin.tok})
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NULL").fetchone()[0] == n
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='DEMO_SAMPLES_LOAD'").fetchone()
